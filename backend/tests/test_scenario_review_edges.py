import ast
import json

import pytest

from app.agents.scenario_checks import predicate, witness
from app.agents.scenario_generator import function_paths


@pytest.mark.parametrize(("expr", "answer"), [
    ('("" or "guest") == "guest"', True),
    ('0 and remote()', 0),
    ('"" and remote()', ""),
    ('"alice" or remote()', "alice"),
    ('(1 and 12) == (0 or 12)', True),
    ('(0 or "") and remote()', ""),
])
def test_operand_oracle(expr, answer):
    value = predicate(ast.parse(expr, mode="eval").body, {})
    assert type(value) is type(answer)
    assert value == answer


def test_needed_call_remains_unknown_but_search_can_short_circuit():
    code = "def f(flag: bool):\n    if flag or remote(): return 1\n    return 0"
    yes, no = function_paths(code, 10)
    assert json.loads(witness(code, yes)) == {"flag": True}
    assert witness(code, no) is None
    with pytest.raises(ValueError):
        predicate(ast.parse("flag or remote()", mode="eval").body, {"flag": False})


def test_invalid_expectations_and_legacy_confirmation(client, auth_header, test_database):
    from app.models import Scenario
    from test_issue12_review import initial, rows, save

    url, fn, (item,) = initial(client, auth_header, "def f(): return False")
    for value in ("  ", "缺乏业务预期建议", "暂无建议。", "待人工核对的业务预期建议", "{{expected}}"):
        assert save(client, auth_header, url, item, expected=value).status_code == 400
    for value in ("拒绝登录", "无库存时不允许下单"):
        assert save(client, auth_header, url, item, expected=value).status_code == 200
        item, = rows(client, auth_header, url, fn)
        assert item["confirmed"]
    with test_database["session_factory"]() as db:
        row = db.get(Scenario, item["id"])
        row.fields = {**row.fields, "expected": "暂无建议"}
        db.commit()
    legacy, = rows(client, auth_header, url, fn)
    assert not legacy["confirmed"] and legacy["source"]["previous_expected"] == "暂无建议"
    assert legacy["fields"]["expected"] == "" and "补写" in legacy["warning"]
    defect = client.post(f"{url}/{item['id']}/defect", headers=auth_header,
                         json=dict(revision=legacy["revision"], action="report", result="待核"))
    assert defect.status_code == 400


def test_multiline_condition_and_exit(client, auth_header):
    from test_issue12_review import initial, rows, save

    code = '\n\ndef test(x: int):\n    if (\n        x < 3\n    ):\n        return (\n            "LOW"\n        )\n    raise ValueError(\n        "other"\n    )'
    url, fn, items = initial(client, auth_header, code)
    assert [(r["fields"]["start"], r["fields"]["end"]) for r in items] == [(4, 9), (4, 12)]
    for item in items:
        assert item["source"]["steps"][0]["end_line"] == 6
        for change in ({"start": 5}, {"end": item["fields"]["end"] - 1}):
            assert save(client, auth_header, url, item, expected="按约定返回", **change).status_code == 400
        assert save(client, auth_header, url, item, expected="按约定返回").status_code == 200
    assert all(i["confirmed"] for i in rows(client, auth_header, url, fn))


@pytest.mark.parametrize(("code", "guards", "first", "last"), [
    ("def check():\n    pass\n    pass", [], 10, 11),
    ("def check(x: bool, y: bool):\n    if x:\n        if y:\n            return False",
     [(10, True), (11, False)], 10, 12),
])
def test_natural_end_has_a_boundary_not_an_executed_return(code, guards, first, last):
    path = next(p for p in function_paths(code, 9) if p.get("implicit")
                and [(s["line"], s["taken"]) for s in p["steps"]] == guards)
    assert path["end_line"] == last and path["behavior"] == "隐式返回 None"
    assert (path["steps"][0]["line"] if guards else path["line"]) == first


def test_concurrent_merge_edit_collision_and_old_fingerprint(client, auth_header, test_database):
    from concurrent.futures import ThreadPoolExecutor
    from app.models import Scenario
    from test_issue12_review import project_for, generate, rows, save

    url, (fn,) = project_for(client, auth_header, "def f(age: int):\n    if age < 18: return False\n    return True")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: generate(client, auth_header, url, fn), range(2)))
    assert sorted(r.json()["data"]["added"] for r in results) == [0, 2]
    original, other = rows(client, auth_header, url, fn)
    assert save(client, auth_header, url, original, expected="未成年限制", inputs='{"age":10}').status_code == 200
    with test_database["session_factory"]() as db:
        row = db.get(Scenario, original["id"])
        row.fingerprint = "old-generated-key"
        db.commit()
    assert generate(client, auth_header, url, fn).json()["data"]["added"] == 1
    human, unchanged, new = rows(client, auth_header, url, fn)
    assert human["confirmed"] and human["source"]["generated_inputs"] == '{"age": 17}'
    assert unchanged["id"] == other["id"] and unchanged["revision"] == other["revision"]
    assert not new["confirmed"]
    assert save(client, auth_header, url, new, inputs='{"age":12}', expected="另一条人工内容").status_code == 409
    assert rows(client, auth_header, url, fn) == [human, unchanged, new]
    assert generate(client, auth_header, url, fn).json()["data"]["added"] == 0


def test_accessor_lifecycle_and_reindex(client, auth_header, test_database):
    from test_final_index_contract import create, overwrite, run_task
    from test_issue12_review import generate, rows, save

    code = 'class A:\n    @property\n    def status(self): return "ACTIVE"\n    @status.setter\n    def status(self, v: str): return None\n'
    pid, upload = create(client, auth_header, {"account.py": code})
    url = f"/api/projects/{pid}/scenarios"

    def index():
        assert run_task(client, auth_header, pid)["status"] == "success"
        fns = client.get(f"/api/projects/{pid}/functions", headers=auth_header).json()["data"]
        assert [fn["accessor"] for fn in fns] == ["getter", "setter"]
        return fns

    getter, setter = index()
    ids = []
    for fn in (getter, setter):
        assert generate(client, auth_header, url, fn).json()["data"]["added"] == 1
        item, = rows(client, auth_header, url, fn)
        ids.append(item["id"])
        assert save(client, auth_header, url, item, expected="遵循属性约定").status_code == 200
    for revised in ("\n\n" + code, "\n\n" + code.replace('"ACTIVE"', '"OFF"')):
        overwrite(test_database, upload, {"account.py": revised})
        getter, setter = index()
        for i, fn in enumerate((getter, setter)):
            item, = rows(client, auth_header, url, fn)
            assert item["id"] == ids[i]
            stale = i == 0 and "OFF" in revised
            assert item["stale"] == stale
            if not stale:
                assert generate(client, auth_header, url, fn).json()["data"]["added"] == 0
            assert save(client, auth_header, url, item, title="已复查").status_code == (409 if stale else 200)
    assert generate(client, auth_header, url, getter).json()["data"]["added"] == 1
    for fn in (setter, getter):
        for item in rows(client, auth_header, url, fn):
            assert client.delete(f"{url}/{item['id']}", headers=auth_header,
                                 params={"revision": item["revision"]}).status_code == 200
        assert rows(client, auth_header, url, fn) == []


def test_historical_reviews_use_the_snapshot_and_retain_defects(client, auth_header, test_database):
    from app.models import Scenario
    from test_issue12_review import initial, rows, save

    url, fn, items = initial(client, auth_header,
                             'def check(age: int):\n    if age < 18:\n        return False\n')
    for r in items:
        assert save(client, auth_header, url, r, expected="按年龄处理").status_code == 200
    with test_database["session_factory"]() as db:
        for row in db.query(Scenario).all():
            source = dict(row.source)
            for key in ("symbol_id", "accessor", "generated_inputs", "generated_condition"):
                source.pop(key, None)
            if source.get("implicit"):
                source["line"] = source["end_line"] = 2
                row.fields = {**row.fields, "end": 2}
                row.defect = {"original": row.fields, "description": "历史说明",
                              "status": "待修复", "retests": []}
            row.source = source
        db.commit()
    explicit, old = rows(client, auth_header, url, fn)
    assert explicit["confirmed"] and not explicit["warning"]
    assert not old["confirmed"] and "第 2–3 行" in old["warning"]
    assert old["fields"]["expected"] == "按年龄处理" and old["defect"]["description"] == "历史说明"
    assert save(client, auth_header, url, old, end=3).status_code == 200
    from test_issue12_review import generate
    assert generate(client, auth_header, url, fn).json()["data"]["added"] == 0
