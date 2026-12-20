"""从 backend 目录用 pytest 运行，临时上传仅作静态分析。"""
import pytest
from test_issue12_review import project_for,generate,rows,save

@pytest.mark.parametrize("expected,want", [("业务预期：",400),("业务预期：待确认",400),("业务预期：允许提交",200),("待确认",400),("暂无业务规则",400),("我已根据业务规则核对该场景",400)])
def test_expected_field(client,auth_header,expected,want):
    url,(fn,)=project_for(client,auth_header,'def submit(): return "OK"')
    assert generate(client,auth_header,url,fn).status_code==200
    item,=rows(client,auth_header,url,fn)
    res=save(client,auth_header,url,item,expected=expected)
    stored,=rows(client,auth_header,url,fn)
    print(expected,res.status_code,stored["confirmed"],repr(stored["warning"]))
    assert (res.status_code,stored["confirmed"])==(want,want==200)
    if want==400: assert stored==item

CODE="""def maintenance(fn):
    def closed():
        return "CLOSED"
    return closed

@maintenance
def submit():
    return "OK"
"""
@pytest.mark.parametrize("decorated",[False,True])
def test_decorator(client,auth_header,decorated):
    code=CODE if decorated else CODE.replace("@maintenance\n","")
    url,fns=project_for(client,auth_header,code)
    fn=next(f for f in fns if f["name"]=="submit")
    res=generate(client,auth_header,url,fn)
    if decorated and res.status_code==400:return
    assert res.status_code==200
    item,=rows(client,auth_header,url,fn)
    res=save(client,auth_header,url,item,expected="维护期间应暂停提交" if decorated else "允许提交",rule="TEST-MAINT-01")
    stored,=rows(client,auth_header,url,fn)
    print(decorated,repr(stored["source"]["code"]),stored["source"]["behavior"],res.status_code,stored["confirmed"],repr(stored["warning"]))
    if decorated:
        assert not (stored["confirmed"] and stored["source"]["behavior"]=="return 'OK'")
    else:
        assert stored["confirmed"]

import json
from unittest.mock import patch
import pytest
from app.core.config import get_settings
from test_issue12_review import project_for, generate, rows, save

AI = "账号可用，允许登录。"
NO_COMMA = AI.replace("，", "")

@pytest.mark.parametrize("mode", ["assisted", "ai"])
@pytest.mark.parametrize("case,expected,rule,want",[
    ("missing", "暂无业务规则", "", 400),
    ("declaration", "我已根据业务规则核对该场景", "", 400),



    ("quoted-empty", AI, "“暂无业务规则”", 400),
    ("requirement", AI, "TEST-AUTH-03", 200),
    ("manual", "该测试需求规定还须验证动态口令才允许登录。", "", 200),
],ids=lambda value: str(value) if str(value).isascii() else "text")
def test_review_evidence(client,auth_header,monkeypatch,mode,case,expected,rule,want):
    url,(fn,)=project_for(client,auth_header,'def login(): return "OK"')
    monkeypatch.setattr(get_settings(),"llm_enabled","model")
    monkeypatch.setattr(get_settings(),"llm_api_key","local-test")
    direct={"scenarios":[dict(path=0,title="登录",condition="直接进入",inputs="{}",suggestion=AI,boundary="")]}
    raw=("1|"+AI) if mode=="assisted" else json.dumps(direct,ensure_ascii=False)
    with patch("app.agents.scenario_generator.LLMProvider") as model:
        model.return_value.chat.return_value.content=raw
        generate(client,auth_header,url,fn,mode).raise_for_status()
    item,=rows(client,auth_header,url,fn)
    assert item["source"]["suggestion"]==AI and item["fields"]["expected"]==AI
    response=save(client,auth_header,url,item,expected=expected,rule=rule)
    stored,=rows(client,auth_header,url,fn)
    print(mode,case,"HTTP",response.status_code,"confirmed",stored["confirmed"],"expected HTTP",want)
    assert response.status_code==want and stored["confirmed"]==(want==200)
    if want==400:
        assert stored==item
