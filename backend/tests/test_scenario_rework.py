"""第二轮审查的 API 回归。测试源码只交给项目的静态解析接口。"""
import json
from unittest.mock import patch

import pytest

from app.core.config import get_settings
from app.models import Scenario
from test_final_index_contract import create, overwrite, run_task
from test_issue12_review import generate, initial, project_for, rows, save


def functions(client, headers, project):
    return client.get(f"/api/projects/{project}/functions", headers=headers).json()["data"]


def test_list_rejects_reused_id_from_an_old_index(client, auth_header, test_database):
    first = "def login(): return 1\ndef register(): return 2\ndef pay(): return 3"
    project, upload = create(client, auth_header, {"business.py": first})
    assert run_task(client, auth_header, project)["status"] == "success"
    old = functions(client, auth_header, project)[1]
    revised = 'def login(): return "OK"\ndef pay(): return "PAY"\ndef register(): return "REGISTER"'
    overwrite(test_database, upload, {"business.py": revised})
    assert run_task(client, auth_header, project)["status"] == "success"
    url = f"/api/projects/{project}/scenarios"
    res = client.get(url, headers=auth_header, params={"function_id": old["id"], "version": old["version"]})
    assert res.status_code == 409, res.text
    target = functions(client, auth_header, project)[2]
    assert generate(client, auth_header, url, target).status_code == 200
    item, = rows(client, auth_header, url, target)
    assert item["source"]["name"] == "register" and item["source"]["behavior"] == "return 'REGISTER'"


@pytest.mark.parametrize("value", ["暂无有效业务预期建议，请人工补充。", "待确认", "无法提供业务预期建议",
                                   "无法提供该场景的业务预期建议，因为缺少订购规则文档。"])
def test_empty_expectation_phrases(client, auth_header, value, test_database):
    url, fn, (item,) = initial(client, auth_header, "def f(): return 1")
    assert save(client, auth_header, url, item, expected=value).status_code == 400
    with test_database["session_factory"]() as db:
        old = db.get(Scenario, item["id"])
        old.fields = {**old.fields, "expected": value}
        old.confirmed = True
        db.commit()
    old, = rows(client, auth_header, url, fn)
    assert not old["confirmed"] and old["warning"]
    assert save(client, auth_header, url, old, expected="无库存时不允许下单").status_code == 200


def test_model_refusal_keeps_raw_and_leaves_expected_empty(client, auth_header, monkeypatch):
    url, (fn,) = project_for(client, auth_header, "def f(): return 1")
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "replay")
    raw = "1. 暂无有效业务预期建议，请人工补充。"
    with patch("app.agents.scenario_generator.LLMProvider") as provider:
        provider.return_value.chat.return_value.content = raw
        assert generate(client, auth_header, url, fn, "assisted").status_code == 200
    item, = rows(client, auth_header, url, fn)
    assert item["fields"]["expected"] == "" and item["source"]["raw_reply"] == raw
    assert item["source"]["suggestion_status"] == "unavailable"
    assert save(client, auth_header, url, item).status_code == 400


@pytest.mark.parametrize(("code", "allowed"), [
    ("def reject(): raise make_error()", False),
    ("def reject(): raise ValueError('bad') from remote_error()", False),
    ("ValueError = make_error\ndef reject(): raise ValueError('bad')", False),
    ("def reject(ValueError: str): raise ValueError('bad')", False),
    ("def reject(): raise ValueError(detail())", False),
    ("def reject(): raise", False),
    ("def reject(): raise 42", False),
    ("def reject(): raise ValueError('bad') from None", True),
    ("def reject(): raise RuntimeError('bad') from ValueError('reason')", True),
])
def test_exception_evidence(client, auth_header, code, allowed, test_database):
    url, fn, (item,) = initial(client, auth_header, code)
    inputs = '{"ValueError":"x"}' if "reject(ValueError" in code else "{}"
    response = save(client, auth_header, url, item, expected="应拒绝申请", inputs=inputs)
    assert response.status_code == (200 if allowed else 400), response.text
    if not allowed:
        with test_database["session_factory"]() as db:
            old = db.get(Scenario, item["id"])
            old.source = {k: v for k, v in old.source.items() if k != "exception_bindings"}
            old.source = {**old.source, "unknown": ""}
            old.fields = {**old.fields, "expected": "应拒绝申请", "inputs": inputs}
            old.confirmed = True
            db.commit()
    stored, = rows(client, auth_header, url, fn)
    assert stored["confirmed"] == allowed
    if allowed:
        with test_database["session_factory"]() as db:
            old = db.get(Scenario, item["id"])
            old.source = {k: v for k, v in old.source.items() if k != "exception_bindings"}
            db.commit()
        old, = rows(client, auth_header, url, fn)
        assert old["confirmed"]
        assert save(client, auth_header, url, old, confirm=False, title="历史已核对").status_code == 200
        edited, = rows(client, auth_header, url, fn)
        assert edited["confirmed"] and edited["fields"]["title"] == "历史已核对"


def test_cosmetic_edits_reuse_confirmed_path_and_snapshot(client, auth_header, test_database):
    code = "def allow(age: int):\n    if age < 18:\n        return False\n    return True"
    project, upload = create(client, auth_header, {"age.py": code})
    assert run_task(client, auth_header, project)["status"] == "success"
    url = f"/api/projects/{project}/scenarios"
    old, = functions(client, auth_header, project)
    assert generate(client, auth_header, url, old).json()["data"]["added"] == 2
    row, _ = rows(client, auth_header, url, old)
    assert save(client, auth_header, url, row, expected="未成年拒绝").status_code == 200
    before = rows(client, auth_header, url, old)
    revised = code.replace("    if", "    # 注释\n\n    if")
    overwrite(test_database, upload, {"age.py": revised})
    assert run_task(client, auth_header, project)["status"] == "success"
    new, = functions(client, auth_header, project)
    assert old["hash"] == new["hash"] and old["version"] != new["version"]
    for _ in range(2):
        assert generate(client, auth_header, url, new).json()["data"] == {"added": 0, "duplicates": 2}
    assert rows(client, auth_header, url, new) == before


def test_bound_receivers_and_business_arguments(client, auth_header):
    code = """class Account:
    @property
    def status(self): return "OK"
    @status.setter
    def status(self, value: str): return None
    @classmethod
    def create(klass, count: int): return 1
    @staticmethod
    def static(self: bool): return True
    def active(receiver):
        if receiver.active: return 1
        return 0
def ordinary(self: bool): return True
"""
    url, fns = project_for(client, auth_header, code)
    for fn, keys in zip(fns, [set(), {"value"}, {"count"}, {"self"}, None, {"self"}], strict=True):
        assert generate(client, auth_header, url, fn).status_code == 200
        items = rows(client, auth_header, url, fn)
        if keys is None:
            assert all(i["warning"] and not i["confirmed"] for i in items)
            continue
        item, = items
        assert set(json.loads(item["fields"]["inputs"])) == keys
        if fn["accessor"] == "getter":
            assert save(client, auth_header, url, item, inputs='{"self":false}', expected="显示状态").status_code == 400
        assert save(client, auth_header, url, item, expected="按业务约定处理").status_code == 200


def test_rebinding_builtin_invalidates_old_exception_path(client, auth_header, test_database):
    first = "def reject(): raise ValueError('bad')"
    project, upload = create(client, auth_header, {"biz.py": first})
    assert run_task(client, auth_header, project)["status"] == "success"
    url = f"/api/projects/{project}/scenarios"
    old, = functions(client, auth_header, project)
    assert generate(client, auth_header, url, old).status_code == 200
    row, = rows(client, auth_header, url, old)
    assert save(client, auth_header, url, row, expected="应拒绝申请").status_code == 200
    overwrite(test_database, upload, {"biz.py": "from helpers import ValueError\n" + first})
    assert run_task(client, auth_header, project)["status"] == "success"
    current, = functions(client, auth_header, project)
    assert old["hash"] == current["hash"]
    assert generate(client, auth_header, url, current).json()["data"]["added"] == 1
    history, fresh = rows(client, auth_header, url, current)
    assert history["stale"] and history["source"]["version"] == old["version"]
    assert not fresh["confirmed"] and fresh["warning"]
    assert save(client, auth_header, url, fresh, expected="应拒绝申请").status_code == 400


def test_legacy_receiver_confirmation_needs_review(client, auth_header, test_database):
    code = 'class A:\n    @property\n    def status(self): return "OK"'
    url, fn, (item,) = initial(client, auth_header, code)
    with test_database["session_factory"]() as db:
        row = db.get(Scenario, item["id"])
        row.source = {k:v for k,v in row.source.items() if k != "binding"}
        row.fields = {**row.fields, "inputs": '{"self":false}', "expected": "显示状态"}
        row.confirmed = True
        db.commit()
    old, = rows(client, auth_header, url, fn)
    assert not old["confirmed"] and old["warning"]
    assert save(client, auth_header, url, old, inputs="{}").status_code == 200
