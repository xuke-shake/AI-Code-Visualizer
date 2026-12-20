"""第三轮强化断言。通过真实 API 或有限 AST 求值检查独立给定的答案。"""
import ast
import json
from unittest.mock import patch

import pytest

from app.agents.scenario_checks import boundary, predicate, witness
from app.agents.scenario_generator import function_paths
from app.core.config import get_settings
from app.models import Scenario
from test_issue12_review import generate, initial, project_for, rows, save


def test_note_round_trip_and_explicit_clear(client, auth_header, test_database):
    url, fn, (case,) = initial(client, auth_header, 'def f(): return "OK"')
    note = "  缺少业务规则，请人工补充。  "
    assert save(client, auth_header, url, case, confirm=False, expected=note).status_code == 200
    draft, = rows(client, auth_header, url, fn)
    assert draft["fields"]["expected"] == note and not draft["confirmed"]
    fields = {**draft["fields"], "title": "待补规则"}
    del fields["expected"]
    assert client.patch(f"{url}/{draft['id']}", headers=auth_header, json={
        "revision": draft["revision"], "fields": fields, "confirm": False}).status_code == 200
    after, = rows(client, auth_header, url, fn)
    with test_database["session_factory"]() as db:
        assert db.get(Scenario, case["id"]).fields["expected"] == after["fields"]["expected"] == note
    assert save(client, auth_header, url, after, confirm=False, expected="").status_code == 200
    cleared, = rows(client, auth_header, url, fn)
    assert cleared["fields"]["expected"] == "" and "previous_expected" not in cleared["source"]


def test_formatted_model_and_old_confirmations(client, auth_header, monkeypatch, test_database):
    url, (fn,) = project_for(client, auth_header, 'def f(): return "OK"')
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-replay")
    raw = "1|【**待\u200b确认**】"
    with patch("app.agents.scenario_generator.LLMProvider") as provider:
        provider.return_value.chat.return_value.content = raw
        assert generate(client, auth_header, url, fn, "assisted").status_code == 200
    draft, = rows(client, auth_header, url, fn)
    assert draft["source"]["suggestion_status"] == "unavailable"
    assert draft["source"]["raw_reply"] == raw and draft["fields"]["expected"] == ""
    with test_database["session_factory"]() as db:
        legacy = db.get(Scenario, draft["id"])
        legacy.fields = {**legacy.fields, "expected": raw[2:]}
        legacy.confirmed = True
        db.commit()
    old, = rows(client, auth_header, url, fn)
    assert not old["confirmed"] and old["fields"]["expected"] == ""
    assert old["source"]["previous_expected"] == raw[2:]
    assert client.post(f"{url}/{old['id']}/defect", headers=auth_header, json={
        "revision": old["revision"], "action": "report", "result": "差异"}).status_code == 400
    assert save(client, auth_header, url, old, expected=raw[2:]).status_code == 400
    assert save(client, auth_header, url, old, expected="拒绝登录").status_code == 200
    fixed, = rows(client, auth_header, url, fn)
    assert fixed["confirmed"] and fixed["source"]["suggestion_status"] == "unavailable"
    assert save(client, auth_header, url, fixed, confirm=False, title="新标题").status_code == 200
    renamed, = rows(client, auth_header, url, fn)
    assert renamed["confirmed"] and renamed["fields"]["expected"] == "拒绝登录"
    assert save(client, auth_header, url, renamed, confirm=False, expected="无库存时不允许下单").status_code == 200
    assert not rows(client, auth_header, url, fn)[0]["confirmed"]


@pytest.mark.parametrize("order", [(10, 12, 20), (20, 12, 10)])
def test_integer_pair_batch(client, auth_header, monkeypatch, order):
    code = 'def allocate(n: int, capacity: int):\n    if capacity < n: return "FULL"\n    return "OK"'
    url, (fn,) = project_for(client, auth_header, code)
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-replay")
    def replay(numbers):
        batch = [dict(path=int(n <= 20), title="边界检查", condition="模型草案",
                      inputs=json.dumps({"n": n, "capacity": 20}), suggestion="应按约定处理",
                      boundary="模型任意标签") for n in numbers]
        with patch("app.agents.scenario_generator.LLMProvider") as provider:
            provider.return_value.chat.return_value.content = json.dumps({"scenarios": batch})
            res = generate(client, auth_header, url, fn, "ai")
        assert res.status_code == 200, res.text
        return res.json()["data"]
    assert replay(order) == {"added": 2, "duplicates": 1}
    assert replay(order[::-1]) == {"added": 0, "duplicates": 3}
    assert replay([21, 23, 24]) == {"added": 2, "duplicates": 1}
    saved = rows(client, auth_header, url, fn)
    points = {json.loads(r["fields"]["inputs"])["n"]: r for r in saved}
    assert set(points) == {next(n for n in order if n < 20), 20, 21, 23}
    assert points[20]["source"]["behavior"] == "return 'OK'" and points[21]["source"]["behavior"] == "return 'FULL'"


@pytest.mark.parametrize("expr", ["age < 18", "18 > age", "age < 18 or age > 60",
                                   "not (18 <= age and 60 >= age)"])
def test_integer_witness_and_transitions(expr):
    code = f"def enter(age: int):\n    if {expr}: return False\n    return True"
    paths = function_paths(code, 1)
    assert len(paths) == 2
    for path in paths:
        value = json.loads(witness(code, path))["age"]
        assert type(value) is int
        allowed = value >= 18 and ("60" not in expr or value <= 60)
        assert path["behavior"] == f"return {allowed}"
        if "60" not in expr:
            assert value == (18 if allowed else 17)
    for age in (17, 18, 60, 61):
        expected = age < 18 or ("60" in expr and age > 60)
        assert predicate(ast.parse(expr, mode="eval").body, {"age": age}) is expected
        if age < 20 or "60" in expr:
            path = next(p for p in paths if p["steps"][0]["taken"] is expected)
            assert boundary({**path, "code": code}, json.dumps({"age": age}))


def test_infeasible_and_short_circuited_paths():
    code = "def f(n: int):\n    if 8 < n and n < 0: return 1\n    return 2"
    assert witness(code, function_paths(code, 1)[0]) is None
    for expr, value in [("n >= -4 or remote()", -4), ("n < -4 and remote()", -4)]:
        node = ast.parse(expr, mode="eval").body
        assert predicate(node, {"n": value}) is (expr.startswith("n >"))
        with pytest.raises(ValueError):
            predicate(node, {"n": -5})


@pytest.mark.parametrize("code,kind", [
    ('def events(empty: bool):\n    if empty: return "EMPTY"\n    yield 1', "生成器"),
    ('def events(empty: bool):\n    if empty: return "EMPTY"\n    yield from source()', "生成器"),
    ('async def events(empty: bool):\n    if empty: return\n    yield 1', "异步生成器"),
])
def test_generator_drafts_and_old_confirmations(client, auth_header, test_database, code, kind):
    url, fn, cases = initial(client, auth_header, code)
    expected = "return" if kind == "异步生成器" else "return 'EMPTY'"
    early, = [r for r in cases if r["source"]["behavior"] == expected]
    assert early["fields"]["start"] == 1 and early["fields"]["end"] == len(code.splitlines())
    assert len(cases) == 2 and all(r["source"]["generator_kind"] == kind for r in cases)
    assert all(not r["confirmed"] and "生成器语义暂不支持" in r["warning"] for r in cases)
    assert save(client, auth_header, url, early, inputs='{"empty":true}', expected="应返回空列表").status_code == 400
    with test_database["session_factory"]() as db:
        row = db.get(Scenario, early["id"])
        row.source = {k: v for k,v in row.source.items() if k not in ("unknown", "generator_kind")}
        row.fields = {**row.fields, "inputs": '{"empty":true}', "expected": "应返回空列表"}
        row.confirmed = True
        db.commit()
    again = next(r for r in rows(client, auth_header, url, fn) if r["id"] == early["id"])
    assert not again["confirmed"] and again["source"]["call_behavior"].startswith("调用得到"+kind)
    assert save(client, auth_header, url, again).status_code == 400


def test_model_cannot_confirm_generator_return(client, auth_header, monkeypatch):
    code = 'def stream(empty: bool):\n    if empty: return "EMPTY"\n    yield from items()'
    url, (fn,) = project_for(client, auth_header, code)
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-replay")
    raw = json.dumps({"scenarios": [dict(path=0, title="模型猜测", condition="空列表",
                     inputs='{"empty":true}', suggestion="应返回空列表", boundary="")]})
    with patch("app.agents.scenario_generator.LLMProvider") as provider:
        provider.return_value.chat.return_value.content = raw
        assert generate(client, auth_header, url, fn, "ai").status_code == 200
    row, = rows(client, auth_header, url, fn)
    assert row["source"]["behavior"] == "return 'EMPTY'" and row["source"]["raw_reply"] == raw
    assert "生成器" in row["warning"] and not row["confirmed"]
    assert save(client, auth_header, url, row).status_code == 400


def test_ordinary_scope_and_nested_generator():
    shadowed = "def outer(x: bool):\n    def x(): yield 1\n    if x: return 1\n    return 0"
    assert all("局部名称" in p["unknown"] and "generator_kind" not in p for p in function_paths(shadowed, 1))
    code = 'def outer():\n    def inner():\n        yield 1\n    return "yield"'
    path, = function_paths(code, 1)
    assert path["behavior"] == "return 'yield'" and not path["unknown"] and "generator_kind" not in path
    ordinary, = function_paths("def ordinary():\n    # yield from abc\n    pass", 1)
    assert ordinary["implicit"] and "generator_kind" not in ordinary
    for nested in ["x = lambda: (yield 1)", "class C:\n        def m(self): yield 1"]:
        assert all("generator_kind" not in p for p in function_paths("def outer():\n    " + nested, 1))
