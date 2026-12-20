"""Exercise lexical evidence, snapshot transitions and the cross-client outcome policy."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from app.agents.scenario_checks import valid_expectation
from app.agents.scenario_decorators import CALL_UNKNOWN
from app.core.config import get_settings
from app.models import Scenario
from test_final_index_contract import create, overwrite, run_task
from test_issue12_review import generate, project_for, rows, save

cases = Path(__file__).resolve().parents[2] / "docs/Issue12_联调第四次返修复验/expectation-cases.json"


@pytest.mark.parametrize("sample", json.loads(cases.read_text("utf8")))
def test_outcome(sample):
    assert valid_expectation(sample["value"]) is sample["valid"]


@pytest.mark.parametrize("mode", ["rules", "assisted", "ai"])
def test_external_invocation(client, auth_header, monkeypatch, mode):
    code = "from helper import wrap as alias\n@alias\n@wrap_with(3)\ndef submit(): return 'OK'"
    url, (fn,) = project_for(client, auth_header, code)
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-test")
    empty = "我已根据业务规则核对该场景"
    raw = ("1|" + empty if mode == "assisted" else json.dumps({"scenarios": [
        dict(path=0, title="返回 OK", condition="直接进入函数", inputs="{}", suggestion=empty, boundary="")
    ]}, ensure_ascii=False))
    with patch("app.agents.scenario_generator.LLMProvider") as model:
        model.return_value.chat.return_value.content = raw
        generate(client, auth_header, url, fn, mode).raise_for_status()
    row, = rows(client, auth_header, url, fn)
    assert row["fields"]["title"] == row["source"]["behavior"] == CALL_UNKNOWN
    assert row["source"]["decorators"] == dict(start=2, end=3, text="@alias\n@wrap_with(3)")
    assert row["fields"]["expected"] == "" and row["fields"]["condition"] == "调用装饰后的对象"
    if mode != "rules":
        assert row["source"]["raw_reply"] == raw and row["source"]["suggestion_status"] == "unavailable"
    assert save(client, auth_header, url, row, inputs="{}", expected="禁止受理").status_code == 400
    assert rows(client, auth_header, url, fn) == [row]


def test_legacy_invocation(client, auth_header, test_database):
    url, (fn,) = project_for(client, auth_header, "@replace\ndef f(): return 'OPEN'")
    generate(client, auth_header, url, fn).raise_for_status()
    item, = rows(client, auth_header, url, fn)
    with test_database["session_factory"]() as db:
        old = db.get(Scenario, item["id"])
        old.source = {k:v for k,v in old.source.items() if k not in
                      {"decorators", "decorator_proved", "decorator_warning", "call_behavior"}}
        old.source = dict(old.source, binding="function", behavior="return 'OPEN'", line=2, end_line=2, unknown="")
        old.fields = dict(old.fields, expected="允许提交", title="返回 OPEN", start=2, end=2)
        old.confirmed = True
        db.commit()
    old, = rows(client, auth_header, url, fn)
    assert old["previously_confirmed"] and not old["confirmed"] and old["defect_blocked"]
    assert old["source"]["behavior"] == old["fields"]["title"] == CALL_UNKNOWN
    assert old["source"]["body_record"]["fields"]["title"] == "返回 OPEN"
    assert save(client, auth_header, url, old, expected="暂停提交").status_code == 400
    assert rows(client, auth_header, url, fn) == [old]
    assert save(client, auth_header, url, old, confirm=False, expected="暂停提交").status_code == 200
    revised, = rows(client, auth_header, url, fn)
    assert revised["source"]["previous_review"]["fields"]["title"] == "返回 OPEN"
    assert revised["source"]["body_record"]["fields"]["start"] == 2


@pytest.mark.parametrize("shadow", ["from adapter import staticmethod\n",
                                    "class A:\n    staticmethod = replacement\n"])
def test_descriptor_binding_change(client, auth_header, test_database, shadow):
    method = "    @staticmethod\n    def f(): return 'OK'"
    code = "class A:\n" + method
    pid, upload = create(client, auth_header, {"module.py": code})
    url = f"/api/projects/{pid}/scenarios"
    def index():
        assert run_task(client, auth_header, pid)["status"] == "success"
        fn, = client.get(f"/api/projects/{pid}/functions", headers=auth_header).json()["data"]
        return fn
    first = index()
    generate(client, auth_header, url, first).raise_for_status()
    row, = rows(client, auth_header, url, first)
    assert row["source"]["decorator_proved"]
    save(client, auth_header, url, row, expected="允许提交").raise_for_status()
    overwrite(test_database, upload, {"module.py": shadow + (method if shadow.startswith("class") else code)})
    current = index()
    assert first["hash"] == current["hash"]
    generate(client, auth_header, url, current).raise_for_status()
    original, draft = rows(client, auth_header, url, current)
    assert original["stale"] and original["defect_blocked"]
    assert not draft["confirmed"] and draft["source"]["behavior"] == CALL_UNKNOWN
    assert save(client, auth_header, url, draft, expected="按需处理").status_code == 400
