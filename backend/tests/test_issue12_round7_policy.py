import json
from pathlib import Path

import pytest
from app.agents.scenario_checks import review_requirement
from app.models import Scenario
from test_scenario_round5_evidence import draft
from test_issue12_review import save

CASES = json.loads((Path(__file__).resolve().parents[2] / "docs/Issue12_联调第三次返修复验/review-cases.json").read_text("utf8"))


@pytest.mark.parametrize("suggestion,expected,rule,decision", CASES)
def test_presentation_preserves_content(suggestion, expected, rule, decision):
    source = {"suggestion":suggestion, "mode":"ai", "behavior":"return 'OK'"}
    assert bool(review_requirement(source, {"expected":expected, "rule":rule})) == (decision == "blocked")


def test_pasted_history_and_failed_edits(client,auth_header,draft,db_session):
    url, read = draft
    row = db_session.get(Scenario,read()["id"])
    orig = row.source["suggestion"]
    row.fields = {**row.fields,"rule":"AI 原建议："+orig}
    row.confirmed = True
    row.defect = {"description":"验收历史夹具","status":"待修复","original":dict(row.fields),"retests":[]}
    db_session.commit()
    historical = read()
    assert historical["previously_confirmed"] and not historical["confirmed"] and historical["defect"] == row.defect
    assert save(client,auth_header,url,historical,title="不应部分写入",rule="“暂无业务规则”").status_code == 400
    assert read() == historical
    save(client,auth_header,url,historical,expected="需求夹具要求拒绝申请",rule="").raise_for_status()
    assert read()["confirmed"] and read()["source"]["previous_review"]["fields"] == historical["fields"]
    save(client,auth_header,url,read(),confirm=False,expected="AI 原建议："+orig,rule="").raise_for_status()
    saved = read()
    assert not saved["confirmed"] and saved["source"]["suggestion"]==orig and saved["defect"]==historical["defect"]
    payload = dict(fields={k:v for k,v in saved["fields"].items() if k not in ("expected","rule")},
                   confirm=True,reviewed=True,revision=saved["revision"])
    endpoint = url+"/"+str(saved["id"])
    assert client.patch(endpoint,headers=auth_header,json=payload).status_code==400 and read()==saved
    payload["fields"]["rule"] = "TEST-REVIEW-04"
    client.patch(endpoint,headers=auth_header,json=payload).raise_for_status()
    assert read()["confirmed"]
    payload["fields"]["rule"] = ""
    assert client.patch(endpoint,headers=auth_header,json=payload).status_code==409
    valid=read()
    payload["revision"] = valid["revision"]
    assert client.patch(endpoint,headers=auth_header,json=payload).status_code==400 and read()==valid
