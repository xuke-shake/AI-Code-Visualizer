"""Regression for dropped source anchors and arguments misread as outputs."""
import pytest
from app.agents.qa_relations import outcome
from app.agents.orchestrator import AgentOrchestrator
from app.core.config import get_settings
from test_issue9_diagram_versions import create_flow


def test_loss_of_all_anchors(client, auth_header, demo_zip, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_enabled", "model")
    monkeypatch.setattr(settings, "llm_api_key", "test-only")
    monkeypatch.setattr(AgentOrchestrator, "_try_llm_mermaid",
                        lambda *a, **kw: ("flowchart TD\n X[Other] --> Y[Unrelated]", None))
    project, _, generic = create_flow(client, auth_header, demo_zip)
    assert generic["generation_mode"]=="business"
    assert all(not n.get("file_path") for n in generic["node_mapping_json"].values())
    result=client.post(project+"/analysis",headers=auth_header,json={"prompt":"Show a call graph","diagram_type":"flowchart"})
    did=result.json()["data"]["diagram_id"]
    diagram=client.get(f"/api/diagrams/{did}",headers=auth_header).json()["data"]
    assert diagram["generation_mode"]=="structural_fallback"
    assert any(n.get("code") and n.get("file_path") for n in diagram["node_mapping_json"].values())


@pytest.mark.parametrize("text",["4 大于 2，因此返回 'Alert'", "10 > 2, returns 'Alert'",
                                 "返回 'Alert'，不会再判断 enabled", "enabled 为真时先返回 'Alert'"])
def test_context(text):
    assert outcome(text,"Alert",{"Alert","ENABLED"}).state=="unverified"


@pytest.mark.parametrize("text",["返回 4","返回 'enabled'","returns 'alert'", "4 大于 2，因此返回 'alert'"])
def test_opposite(text):
    assert outcome(text,"Alert",{"Alert","ENABLED"}).state=="contradicted"


@pytest.mark.parametrize("phrase,conflict", [
    ("不会继续判断 valid 或返回状态字符串",False),
    ("不再检查 enabled 或者返回字符串",False),
    ("还会返回状态字符串",True),
    ("不会检查 flag，但是会返回字符串",True),
    ("will not check validity or return a string",False),
])
def test_coordinated_negative(phrase,conflict):
    from app.agents.qa_facts import action_conflict
    message="抛出 ValueError('RANGE')，"+phrase
    assert bool(action_conflict(message,["raise ValueError('RANGE')"])) is conflict

def test_file_alone_cannot_replace_function_navigation(client, auth_header, demo_zip, monkeypatch):
    import re
    settings=get_settings()
    monkeypatch.setattr(settings,"llm_enabled","model")
    monkeypatch.setattr(settings,"llm_api_key","test-only")
    def file_only(self,*,baseline_mermaid,**kw):
        changed=re.sub(r'(Sym_\w+\[")[^"]+',r'\1Different label',baseline_mermaid)
        assert changed!=baseline_mermaid
        return changed,None
    monkeypatch.setattr(AgentOrchestrator,"_try_llm_mermaid",file_only)
    project,_,generic=create_flow(client,auth_header,demo_zip)
    assert any(n.get("file_path") for n in generic["node_mapping_json"].values())
    assert not any(n.get("symbol_id") for n in generic["node_mapping_json"].values())
    response=client.post(project+"/analysis",headers=auth_header,json={"prompt":"Generate a call graph","diagram_type":"flowchart"})
    did=response.json()["data"]["diagram_id"]
    diagram=client.get(f"/api/diagrams/{did}",headers=auth_header).json()["data"]
    assert any(n.get("symbol_id") and n.get("code") for n in diagram["node_mapping_json"].values())
