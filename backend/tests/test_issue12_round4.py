"""将此文件放入 backend/tests，复用当前项目测试库和固定模型回复。"""
import json
from unittest.mock import patch
import pytest
from app.core.config import get_settings
from test_issue12_review import project_for, generate, rows


def batch(client, auth_header, monkeypatch, code, examples):
    url, (fn,) = project_for(client, auth_header, code)
    monkeypatch.setattr(get_settings(), 'llm_enabled', 'model')
    monkeypatch.setattr(get_settings(), 'llm_api_key', 'local-test')
    cases = [dict(path=0,title=title,condition='触发拒绝分支',inputs=json.dumps(inputs),
                  suggestion='应拒绝申请',boundary='') for title, inputs in examples]
    with patch('app.agents.scenario_generator.LLMProvider') as provider:
        provider.return_value.chat.return_value.content = json.dumps({'scenarios':cases}, ensure_ascii=False)
        r = generate(client, auth_header, url, fn, 'ai')
        r.raise_for_status()
        again = generate(client, auth_header, url, fn, 'ai')
        again.raise_for_status()
    assert again.json()['data']['added']==0
    stored=rows(client,auth_header,url,fn)
    assert all(not item['warning'] for item in stored)
    return r.json()['data'], [json.loads(item['fields']['inputs']) for item in stored]


@pytest.mark.parametrize('ages', [(10,12,70),(70,12,10)])
def test_different_reasons_for_same_branch(client, auth_header, monkeypatch, ages):
    code='def allow(age: int):\n    if age < 18 or age > 60: return False\n    return True'
    data,items=batch(client,auth_header,monkeypatch,code,
                      [('低于下限' if n<18 else '超过上限',{'age':n}) for n in ages])
    assert len(items)==2 and any(i['age']<18 for i in items) and any(i['age']>60 for i in items), (data,items)


def test_two_missing_fields(client, auth_header, monkeypatch):
    code='def login(user: str, password: str):\n    if not user or not password: return "MISSING"\n    return "OK"'
    examples=[('用户名为空',{'user':'','password':'abc'}),('密码为空',{'user':'alice','password':''})]
    data,items=batch(client,auth_header,monkeypatch,code,examples)
    assert len(items)==2 and all(i in items for _,i in examples), (data,items)


def test_same_range_still_combines(client,auth_header,monkeypatch):
    code='def allow(age: int):\n    if age < 18 or age > 60: return False\n    return True'
    data,items=batch(client,auth_header,monkeypatch,code,[('低于下限',{'age':n}) for n in (10,12)])
    assert data=={'added':1,'duplicates':1} and len(items)==1
