"""复制到联调包 backend/tests，在临时库运行。校验整行原建议、带引号占位语及正反对照。"""
import json
from unittest.mock import patch
import pytest
from app.core.config import get_settings
from test_issue12_review import project_for, generate, rows, save

AI = "账号可用，允许登录。"
NO_COMMA = AI.replace("，", "")

@pytest.mark.parametrize("mode", ["assisted", "ai"])
@pytest.mark.parametrize("case,expected,rule,want",[
    ("body", AI, AI, 400),
    ("quote", "“"+AI+"”", "", 400),
    ("label-in-rule", AI, "AI 原建议："+AI, 400),
    ("label-in-expected", "AI 原建议："+AI, "", 400),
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
