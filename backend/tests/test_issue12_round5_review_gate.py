"""验收条件用例。确认来源是未改动的模型建议时，需另有独立业务依据。
仅在隔离测试库执行，不代表真实人工签认。
"""
import json
from pathlib import Path
from unittest.mock import patch
from app.core.config import get_settings
from test_issue12_review import project_for,generate,rows,save

def test_login_unedited_contradiction(client,auth_header,monkeypatch):
    base=Path(__file__).resolve().parents[2]/"examples/scenario-evaluation"
    code=(base/"source/business.py").read_text(encoding="utf8")
    runs=json.loads((base/"results/module.raw.json").read_text(encoding="utf8"))["runs"]
    raw=next(x["raw"] for x in runs if x["function"]=="login")
    url,functions=project_for(client,auth_header,code,"business.py")
    fn=next(x for x in functions if x["name"]=="login")
    monkeypatch.setattr(get_settings(),"llm_enabled","model")
    monkeypatch.setattr(get_settings(),"llm_api_key","local-test")
    with patch("app.agents.scenario_generator.LLMProvider") as provider:
        provider.return_value.chat.return_value.content=raw
        generate(client,auth_header,url,fn,"assisted").raise_for_status()
    def success():
        return next(x for x in rows(client,auth_header,url,fn) if x["source"]["behavior"]=="return 'OK'")
    item=success()
    print("BEFORE",item["fields"],item["confirmed"],item["warning"])
    assert not item["confirmed"] and not item["fields"]["rule"]
    assert item["fields"]["expected"]==item["source"]["suggestion"] and "未找到账户" in item["fields"]["expected"]
    result=save(client,auth_header,url,item,confirm=True)
    now=success()
    print("AFTER",result.status_code,now["fields"],now["confirmed"],now["warning"])
    assert not now["confirmed"], "Unchanged conflicting suggestion was confirmed without independent rule evidence"
