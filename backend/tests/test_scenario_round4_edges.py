"""复合条件的执行原因、边界、历史快照和写入冲突。业务源码仅参与静态分析。"""
import ast
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from app.agents.scenario_checks import predicate
from app.core.config import get_settings
from app.models import Scenario
from test_final_index_contract import create, overwrite, run_task
from test_issue12_review import generate, project_for, rows, save

AGE = "def allow(age: int):\n    if age < 18 or age > 60: return False\n    return True"


def reply(inputs, paths=None):
    return json.dumps({"scenarios": [
        dict(path=paths[i] if paths else 0, title="同一模型标题", condition="同一模型条件",
             inputs=json.dumps(value), boundary="同一标签", suggestion="应按业务规则处理")
        for i, value in enumerate(inputs)
    ]})


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-only")
    with patch("app.agents.scenario_generator.LLMProvider") as provider:
        yield provider.return_value.chat.return_value


def test_nested_trace_distinguishes_repeated_syntax_and_skips_calls():
    node = ast.parse("(a and b) or (b and not c) or remote()", mode="eval").body
    left, right = [], []
    assert predicate(node, {"a": "yes", "b": "value", "c": False}, trace=left) == "value"
    assert predicate(node, {"a": "", "b": "value", "c": False}, trace=right) is True
    assert left == [((0, 0), True, False), ((0, 1), True, False), ((0,), True, True)]
    assert right == [((0, 0), False, True), ((0,), False, False),
                     ((1, 0), True, False), ((1, 1, 0), False, False),
                     ((1, 1), True, False), ((1,), True, True)]
    with pytest.raises(ValueError):
        predicate(node, {"a": "", "b": "", "c": True})
    assert predicate(ast.parse("a and remote()", mode="eval").body, {"a": 0}) == 0


def test_nested_candidates_and_uncertain_branch(client, auth_header, replay):
    code = 'def apply(a: str, b: str, c: bool):\n    if (a and b) or (b and not c) or remote(): return 1\n    return 0'
    url, (fn,) = project_for(client, auth_header, code)
    values = [{"a":"u","b":"v","c":True}, {"a":"w","b":"v","c":False},
              {"a":"","b":"v","c":False}, {"a":"","b":"","c":True}]
    replay.content = reply(values)
    assert generate(client, auth_header, url, fn, "ai").json()["data"] == {"added":3,"duplicates":1}
    saved = rows(client, auth_header, url, fn)
    assert [json.loads(r["fields"]["inputs"]) for r in saved] == [values[i] for i in (0,2,3)]
    assert all(not r["warning"] for r in saved[:2]) and saved[2]["warning"]
    assert save(client, auth_header, url, saved[2]).status_code == 400


def test_both_range_edges_and_normal_regions(client, auth_header, replay):
    url, (fn,) = project_for(client, auth_header, AGE)
    ages = [10,12,17,18,25,26,60,61,70,75]
    replay.content = reply([{"age": n} for n in ages], [int(18 <= n <= 60) for n in ages])
    assert generate(client, auth_header, url, fn, "ai").json()["data"] == {"added":7,"duplicates":3}
    saved = rows(client, auth_header, url, fn)
    assert [json.loads(r["fields"]["inputs"])["age"] for r in saved] == [10,17,18,25,60,61,70]
    assert all(not r["warning"] for r in saved)
    assert generate(client, auth_header, url, fn, "ai").json()["data"]["added"] == 0


def test_edit_legacy_reindex_and_concurrent_merge(client, auth_header, test_database, replay):
    project, upload = create(client, auth_header, {"business.py":AGE})
    url = f"/api/projects/{project}/scenarios"
    def parse():
        assert run_task(client, auth_header, project)["status"] == "success"
        return client.get(f"/api/projects/{project}/functions", headers=auth_header).json()["data"][0]
    fn = parse()
    replay.content = reply([{"age":10}, {"age":12}])
    assert generate(client, auth_header, url, fn, "ai").json()["data"] == {"added":1,"duplicates":1}
    original, = rows(client, auth_header, url, fn)
    assert save(client, auth_header, url, original, inputs='{"age":70}', expected="上限规则已核对").status_code == 200
    edited, = rows(client, auth_header, url, fn)
    assert all(edited["source"][key] == value for key, value in original["source"].items())
    with test_database["session_factory"]() as db:
        db.get(Scenario,original["id"]).fingerprint = "previous-round-fingerprint"
        db.commit()
    overwrite(test_database, upload, {"business.py":AGE.replace("    if", "    # 注释\n\n    if")})
    updated = parse()
    assert updated["version"] != fn["version"] and updated["hash"] == fn["hash"]
    replay.content = reply([{"age":10}, {"age":12}, {"age":70}])
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: generate(client, auth_header, url, updated, "ai"), range(2)))
    assert all(res.status_code == 200 for res in responses)
    assert sorted(res.json()["data"]["added"] for res in responses) == [0,1]
    human, low = rows(client, auth_header, url, updated)
    assert human["confirmed"] and human["fields"]["expected"] == "上限规则已核对"
    assert human["id"] == original["id"] and human["source"] == edited["source"]
    assert [json.loads(r["fields"]["inputs"]) for r in (human,low)] == [{"age":70},{"age":10}]
    assert not low["confirmed"] and low["source"]["version"] == updated["version"]
    assert save(client, auth_header, url, low, inputs='{"age":75}', expected="不能覆盖原核对").status_code == 409
    assert rows(client, auth_header, url, updated) == [human,low]
