"""人工核对流程测试。这里只使用测试需求和本地冻结回复。"""
import json
from unittest.mock import patch
import pytest
from app.core.config import get_settings
from app.models import Scenario
from test_issue12_review import project_for, generate, rows, save

@pytest.fixture(params=["assisted","ai"])
def draft(client, auth_header, monkeypatch, request):
    url, (fn,) = project_for(client, auth_header, "def apply(): return True")
    original = "应接受申请"
    raw = ("1. 业务预期建议："+original if request.param=="assisted" else json.dumps({"scenarios":[
        dict(path=0,title="申请",condition="无前置条件",inputs="{}",suggestion=original,boundary="")]}))
    monkeypatch.setattr(get_settings(),"llm_enabled","model")
    monkeypatch.setattr(get_settings(),"llm_api_key","local-test")
    with patch("app.agents.scenario_generator.LLMProvider") as model:
        model.return_value.chat.return_value.content = raw
        generate(client, auth_header, url, fn, request.param).raise_for_status()
    return url, lambda: rows(client,auth_header,url,fn)[0]

def test_final_fields_and_revision(client, auth_header, draft):
    url, read = draft
    original = read()
    suggestion = original["source"]["suggestion"]
    for expected, rule in [(suggestion, ""), ("【 "+suggestion+" 】","待确认"),
                           (suggestion+"\u200b","业务规则："+suggestion), (suggestion+"。","***"), ("---"+suggestion+"---","已人工核对")]:
        assert save(client,auth_header,url,original,expected=expected,rule=rule,title="不应写入").status_code==400
        assert read()==original
    save(client,auth_header,url,original,expected="测试需求要求拒绝此申请").raise_for_status()
    assert read()["confirmed"] and read()["source"]["suggestion"]==suggestion
    save(client,auth_header,url,read(),confirm=False,expected=suggestion).raise_for_status()
    restored=read()
    fields=dict(restored["fields"])
    del fields["expected"],fields["rule"]
    body=dict(fields=fields,revision=restored["revision"],confirm=True,reviewed=True)
    endpoint=url+"/"+str(restored["id"])
    assert client.patch(endpoint,headers=auth_header,json=body).status_code==400
    save(client,auth_header,url,restored,confirm=False,rule="TEST-REQ-42").raise_for_status()
    assert client.patch(endpoint,headers=auth_header,json=body).status_code==409
    body["revision"]=read()["revision"]
    client.patch(endpoint,headers=auth_header,json=body).raise_for_status()
    assert read()["confirmed"]
    save(client,auth_header,url,read(),confirm=False,title="新名称").raise_for_status()
    assert read()["confirmed"]
    save(client,auth_header,url,read(),confirm=False,rule="").raise_for_status()
    assert not read()["confirmed"]

def test_historical_confirmation_read_only(client,auth_header,draft,db_session):
    url,read=draft
    record=db_session.get(Scenario,read()["id"])
    record.confirmed=True
    db_session.commit()
    old_revision=record.revision
    historical=read()
    assert historical["previously_confirmed"] and not historical["confirmed"] and historical["review_warning"]
    body=dict(action="report",revision=old_revision,result="模拟缺陷")
    assert client.post(url+"/"+str(record.id)+"/defect",headers=auth_header,json=body).status_code==400
    db_session.refresh(record)
    assert record.confirmed and record.revision==old_revision and record.defect is None
    save(client,auth_header,url,historical,expected="测试规则要求拒绝").raise_for_status()
    corrected=read()
    assert corrected["confirmed"] and corrected["source"]["previous_review"]=={
        "fields":historical["fields"],"confirmed":True,"revision":old_revision}
