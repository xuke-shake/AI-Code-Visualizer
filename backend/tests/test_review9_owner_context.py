"""Class evidence, historical confirmation, source version and receiver identity."""
import json
from unittest.mock import patch

import pytest

from app.agents.scenario_decorators import CALL_UNKNOWN, decorator_review
from app.core.config import get_settings
from app.models import Scenario
from test_final_index_contract import create, overwrite, run_task
from test_issue12_review import generate, project_for, rows, save

METHODS = """class Ledger:
    def submit(self): return 'OK'
    @classmethod
    def load(cls): return 'OK'
    @property
    def active(self): return True
    @active.setter
    def active(self, value: bool): return None
"""


@pytest.mark.parametrize("prefix", ["", "from tools import wrap as alias\n@alias\n", "@factory(flag=True)\n@audit\n"])
def test_descriptor_and_owner_are_independent(client, auth_header, prefix):
    url, methods = project_for(client, auth_header, prefix + METHODS)
    assert [f["accessor"] for f in methods] == [None, None, "getter", "setter"]
    for method in methods:
        generate(client, auth_header, url, method).raise_for_status()
        item, = rows(client, auth_header, url, method)
        source = item["source"]
        assert source["accessor"] == method["accessor"]
        assert source["binding"] == ("class" if method["name"] == "load" else "instance")
        if prefix:
            assert source["behavior"] == CALL_UNKNOWN and "类装饰器" in item["warning"]
            evidence = source["owner_decorators"]
            assert evidence["file"] == "sample.py" and evidence["end"] < source["start"]
            assert evidence["text"] == prefix[prefix.index("@"):].strip()
            assert save(client, auth_header, url, item, expected="允许处理", inputs="{}").status_code == 400
            assert rows(client, auth_header, url, method) == [item]
        else:
            assert save(client, auth_header, url, item, expected="允许处理").status_code == 200
            assert rows(client, auth_header, url, method)[0]["confirmed"]


@pytest.mark.parametrize("mode", ["assisted","ai"])
def test_model_cannot_override_owner(client, auth_header, monkeypatch, mode):
    url, (fn,) = project_for(client, auth_header, "@freeze\nclass X:\n    def go(self): return 'OK'")
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-test")
    raw = "1|允许提交" if mode=="assisted" else json.dumps({"scenarios":[dict(
        path=0, title="返回 OK", inputs="{}", suggestion="允许提交", boundary="", condition="直接进入")]})
    with patch("app.agents.scenario_generator.LLMProvider") as provider:
        provider.return_value.chat.return_value.content = raw
        generate(client,auth_header,url,fn,mode).raise_for_status()
    row, = rows(client,auth_header,url,fn)
    assert row["source"]["raw_reply"] == raw and row["fields"]["title"] == CALL_UNKNOWN
    assert row["source"]["behavior"] == CALL_UNKNOWN and row["source"]["owner_decorators"]["text"] == "@freeze"
    assert save(client,auth_header,url,row,expected="允许提交",rule="TEST-FIXTURE").status_code == 400
    assert rows(client,auth_header,url,fn) == [row]


def test_reindex_owner_versions_and_history(client, auth_header, test_database):
    body = "class Ledger:\n    @staticmethod\n    def send(): return 'OK'"
    project, upload = create(client, auth_header, {"a.py": body, "b.py": "@block\n"+body})
    url = f"/api/projects/{project}/scenarios"

    def index(text=None):
        if text is not None:
            overwrite(test_database, upload, {"a.py":text, "b.py":"@block\n"+body})
        assert run_task(client,auth_header,project)["status"] == "success"
        functions = client.get(f"/api/projects/{project}/functions",headers=auth_header).json()["data"]
        return next(f for f in functions if f["file_path"] == "a.py")

    fn = index()
    generate(client,auth_header,url,fn).raise_for_status()
    original, = rows(client,auth_header,url,fn)
    save(client,auth_header,url,original,expected="应暂停受理").raise_for_status()
    original, = rows(client,auth_header,url,fn)
    endpoint = f"{url}/{original['id']}/defect"
    client.post(endpoint,headers=auth_header,json=dict(revision=original["revision"],action="report",
                                                      result="测试不一致")).raise_for_status()
    original, = rows(client,auth_header,url,fn)
    fn = index("class Other: pass\n\n"+body)
    assert rows(client,auth_header,url,fn) == [original]
    assert generate(client,auth_header,url,fn).json()["data"]["duplicates"] == 1
    previous = original
    for prefix in ("@wrap(1)\n@log\n", "@log\n@wrap(1)\n", "@log\n@wrap(2)\n",
                   "from a import wrap\n@wrap\n","from b import wrap\n@wrap\n",""):
        current = index(prefix + body)
        saved = rows(client,auth_header,url,current)
        assert all(i["stale"] and not i["confirmed"] for i in saved)
        assert saved[0]["defect"] == original["defect"] and saved[0]["previously_confirmed"]
        assert saved[0]["fields"]["expected"] == "应暂停受理"
        assert save(client,auth_header,url,previous,expected="修改历史").status_code == 409
        assert client.post(endpoint,headers=auth_header,json=dict(revision=saved[0]["revision"],
                          action="fixed")).status_code == 400
        assert rows(client,auth_header,url,current) == saved
        assert generate(client,auth_header,url,current).json()["data"]["added"] == 1
        previous = rows(client,auth_header,url,current)[-1]
        assert not previous["stale"] and not previous["confirmed"]
        assert generate(client,auth_header,url,current).json()["data"]["duplicates"] == 1
        if prefix:
            assert save(client,auth_header,url,previous,expected="允许受理").status_code == 400
        else:
            save(client,auth_header,url,previous,expected="允许受理").raise_for_status()
            assert [i["confirmed"] for i in rows(client,auth_header,url,current)] == [False]*len(saved)+[True]


def test_legacy_same_version_preserves_original(client, auth_header, test_database):
    url,(fn,) = project_for(client, auth_header, "@guard\nclass A:\n    def f(self): return 'OK'")
    generate(client,auth_header,url,fn).raise_for_status()
    item, = rows(client,auth_header,url,fn)
    with test_database["session_factory"]() as db:
        old = db.get(Scenario,item["id"])
        old.source = {k:v for k,v in old.source.items() if not k.startswith(("owner_", "descriptor_", "decorator_", "call_"))}
        old.source = dict(old.source,behavior="return 'OK'",unknown="",binding="instance")
        old.fields = dict(old.fields,title="历史 OK",expected="允许受理",inputs="{}")
        old.confirmed = True
        db.commit()
    history, = rows(client,auth_header,url,fn)
    assert not history["confirmed"] and history["previously_confirmed"]
    assert history["source"]["owner_decorators"]["start"]==1 and history["source"]["behavior"]==CALL_UNKNOWN
    assert history["source"]["body_record"]["fields"]["title"]=="历史 OK"
    assert save(client,auth_header,url,history,expected="允许受理").status_code==400
    assert rows(client,auth_header,url,fn)==[history]


def test_matching_name_is_not_sufficient():
    code = "    def go(self): return 1"
    module = "class X:\n"+code+"\n@guard\nclass X:\n"+code
    assert decorator_review(code,2,True,module,"X.go","a.py")["decorator_proved"]
    assert decorator_review(code,5,True,module,"X.go","a.py")["owner_decorators"]["start"] == 3
    for missing in (None, module.replace("class X", "class Y")):
        assert not decorator_review(code,2,True,missing,"X.go","a.py")["decorator_proved"]
