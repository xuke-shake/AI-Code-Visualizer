import re

from app.agents.orchestrator import AgentOrchestrator, CodeChunkContext, SourceFileContext, SymbolContext
from app.core.config import get_settings
from app.models.source_file import SourceFile
from sqlalchemy import select


def create_flow(client, headers, demo_zip):
    upload = client.post("/api/uploads", headers=headers, files={
        "file": ("demo.zip", demo_zip["path"].read_bytes(), "application/zip"),
    }).json()["data"]["upload_id"]
    project = client.post("/api/projects", headers=headers, json={
        "name": "Issue 9", "source_type": "zip", "upload_id": upload,
    }).json()["data"]["project"]
    project_url = f"/api/projects/{project['id']}"
    assert client.post(f"{project_url}/parse", headers=headers, json={"mode": "sync"}).status_code == 200
    result = client.post(f"{project_url}/analysis", headers=headers, json={
        "prompt": "生成流程图", "diagram_type": "flowchart",
    })
    assert result.status_code == 200, result.text
    diagram_url = f"/api/diagrams/{result.json()['data']['diagram_id']}"
    return project_url, diagram_url, client.get(diagram_url, headers=headers).json()["data"]


def test_rename_preserves_generation_metadata_and_history(client, auth_header, demo_zip, monkeypatch):
    project, url, fallback = create_flow(client, auth_header, demo_zip)
    assert fallback["generation_mode"] == "structural_fallback"
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_enabled", "model")
    monkeypatch.setattr(settings, "llm_api_key", "fixed-response-test")
    monkeypatch.setattr(AgentOrchestrator, "_try_llm_mermaid",
                        lambda self, *, baseline_mermaid, **kwargs: (baseline_mermaid, None))
    model_project, model_url, business = create_flow(client, auth_header, demo_zip)
    assert business["generation_mode"] == "business" and business["quality_status"] == "unverified"
    for base, endpoint, diagram in [(project, url, fallback), (model_project, model_url, business)]:
        versions = f"{base}/diagrams/{diagram['id']}/versions"
        rename = {"title": "新标题", "base_version": 1}
        saved = client.patch(endpoint, headers=auth_header, json=rename).json()["data"]
        assert saved["title"] == "新标题" and saved["version"] == 2
        assert client.patch(endpoint, headers=auth_header, json=rename).status_code == 409
        assert client.get(versions + "/1", headers=auth_header).json()["data"]["title"] == diagram["title"]
        historical = client.get(versions + "/2", headers=auth_header).json()["data"]
        for key in ("generation_mode", "quality_status", "generation_reason", "analysis_scope",
                    "original_generation_mode", "code_version", "node_mapping_json", "mermaid_code"):
            assert historical[key] == saved[key] == diagram[key]
        edited = client.patch(endpoint, headers=auth_header, json={
            "base_version": 2, "title": "修改内容", "mermaid_code": "flowchart TD\nA-->B",
        }).json()["data"]
        assert edited["generation_mode"] == "edited"
        renamed = client.patch(endpoint, headers=auth_header, json={
            "base_version": 3, "title": "再次改名",
        }).json()["data"]
        assert renamed["generation_mode"] == "edited"


def test_preview_save_and_history_use_same_object_and_edge_evidence(client, auth_header, demo_zip):
    project_url, diagram_url, v1 = create_flow(client, auth_header, demo_zip)
    main_id = re.search(r'(Sym_\w+)\["function: main"\]', v1["mermaid_code"])[1]
    greet_id = re.search(r'(Sym_\w+)\["function: greet"\]', v1["mermaid_code"])[1]
    edited = v1["mermaid_code"].replace(main_id, "NewMain") + f"\n    NewMain -->|unverified link| {greet_id}"
    data = {"base_version": 1, "mermaid_code": edited}
    preview = client.post(f"{diagram_url}/preview-mapping", headers=auth_header, json=data)
    assert preview.status_code == 200, preview.text
    mapping = preview.json()["data"]
    assert not mapping.get(main_id) and not mapping.get("NewMain")
    assert mapping[greet_id]["file_path"] == "helpers.py"
    assert mapping[greet_id]["structure_from"] and "NewMain" not in mapping[greet_id]["structure_from"]
    assert client.get(diagram_url, headers=auth_header).json()["data"] == v1

    saved = client.patch(diagram_url, headers=auth_header, json=data)
    assert saved.status_code == 200, saved.text
    v2 = saved.json()["data"]
    assert v2["version"] == 2 and v2["node_mapping_json"] == mapping
    assert client.patch(diagram_url, headers=auth_header, json={
        "base_version": 1, "mermaid_code": v1["mermaid_code"],
    }).status_code == 409
    latest = client.get(f"{project_url}/diagram", headers=auth_header).json()["data"]
    assert latest["version"] == 2 and latest["mermaid_code"] == edited
    assert [item["version"] for item in latest["versions"]] == [2, 1]
    history_url = f"{project_url}/diagrams/{v1['id']}/versions"
    historical = client.get(f"{history_url}/1", headers=auth_header)
    assert historical.status_code == 200
    assert historical.json()["data"]["mermaid_code"] == v1["mermaid_code"]
    assert historical.json()["data"]["node_mapping_json"] == v1["node_mapping_json"]
    assert client.get(f"{history_url}/3", headers=auth_header).status_code == 404
    stranger = client.post("/api/auth/register", json={
        "email": "other@example.com", "password": "password456", "nickname": "Other",
    }).json()["data"]["access_token"]
    assert client.get(f"{history_url}/1", headers={"Authorization": f"Bearer {stranger}"}).status_code == 403


def test_model_reusing_id_with_new_meaning_cannot_inherit_source(client, auth_header, demo_zip, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_enabled", "model")
    monkeypatch.setattr(settings, "llm_api_key", "fixed-response-test")

    def fixed_response(self, *, baseline_mermaid, **kwargs):
        return baseline_mermaid.replace("function: main", "Approve an unrelated invoice"), None

    monkeypatch.setattr(AgentOrchestrator, "_try_llm_mermaid", fixed_response)
    _, _, diagram = create_flow(client, auth_header, demo_zip)
    assert diagram["generation_mode"] == "business"
    code = diagram["mermaid_code"]
    changed = re.search(r'(Sym_\w+)\["Approve an unrelated invoice"\]', code)[1]
    unchanged = re.search(r'(Sym_\w+)\["function: greet"\]', code)[1]
    mapping = diagram["node_mapping_json"]
    assert mapping[changed]["unresolved"] is True
    assert mapping[changed]["file_path"] is None and mapping[changed]["code"] == ""
    assert mapping[unchanged]["file_path"] == "helpers.py"




def test_business_node_uses_only_the_selected_indexed_vue_excerpt(client, auth_header, demo_zip, monkeypatch):
    from zipfile import ZipFile
    from app.agents.llm_provider import LLMProvider

    vue = """<template><button>提交</button></template>
<script setup lang="ts">
async function submitOrder() {
  await createOrder()
  trackSuccess()
  trackSuccess()
}
</script>"""
    with ZipFile(demo_zip["path"], "a") as archive:
        archive.writestr("src/Checkout.vue", vue)
    project, _, _ = create_flow(client, auth_header, demo_zip)
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-only")
    prompts = []

    def reply(self, system_prompt, user_prompt):
        prompts.append(user_prompt)
        ref = re.search(r"\[(S\d+)\] --- 文件路径: src/Checkout.vue .*符号: submitOrder", user_prompt)[1]
        return f"""flowchart TD
A["提交订单"]
B{{"提交成功？"}}
C["提交订单"]
D["引用不唯一"]
E["重复标注"]
A --> B
B -->|是| C
%% source A {ref} | await createOrder()
%% source B S99999 | await createOrder()
%% source C {ref} | return greet(name)
%% source D {ref} | trackSuccess()
%% source E {ref} | await createOrder()
%% source E {ref} | await createOrder()"""

    monkeypatch.setattr(LLMProvider, "chat", reply)
    result = client.post(project + "/analysis", headers=auth_header, json={
        "prompt": "画 submitOrder 的中文业务流程图，要求源码定位",
        "parameters": {"selectedPaths": ["src/Checkout.vue"]},
    }).json()["data"]
    assert "return greet(name)" not in prompts[0]
    url = f"/api/diagrams/{result['diagram_id']}"
    diagram = client.get(url, headers=auth_header).json()["data"]
    assert diagram["generation_mode"] == "business" and diagram["quality_status"] == "unverified"
    assert "%% source" not in diagram["mermaid_code"]
    mapping = diagram["node_mapping_json"]
    node = mapping["A"]
    assert node["object_label"] == "提交订单" and node["node_id"] == "A"
    assert node["symbol_id"] and node["file_path"] == "src/Checkout.vue"
    assert node["code_version"] == diagram["code_version"]
    assert node["start_line"] <= node["reference_line"] == 4 <= node["end_line"]
    assert node["code"] == "\n".join(vue.splitlines()[node["start_line"] - 1:node["end_line"]])
    assert "calls_from" not in node and "structure_from" not in node
    for key in "BCDE":
        assert mapping[key]["unresolved"] and not mapping[key]["file_path"]
    edited = diagram["mermaid_code"].replace("提交订单", "退款", 1) + "\n%% source A S1 | await createOrder()"
    current = client.post(url + "/preview-mapping", headers=auth_header,
                          json={"mermaid_code": edited, "base_version": 1}).json()["data"]
    assert not (current or {}).get("A")
    history = client.get(f"{project}/diagrams/{diagram['id']}/versions/1", headers=auth_header)
    assert history.json()["data"]["node_mapping_json"]["A"] == node

def test_source_ranges_preserve_blanks_gaps_and_slice_containing_chunk():
    orchestrator = AgentOrchestrator()
    source_file = SourceFileContext(1, "main.py", "python", 9, "hash")
    first = CodeChunkContext(1, 1, "module", None, 1, 4, "\n\n# comment\nclass Outer:")
    second = CodeChunkContext(2, 1, "class", "Outer", 6, 9, "    def run(self):\n        return 1\n\n    a = 2")
    symbol = SymbolContext(5, 1, "run", "method", "Outer.run", 6, 7, None)
    file_info = orchestrator._file_source_info(source_file, [second, first])
    assert file_info["code"] == "\n\n# comment\nclass Outer:\n    def run(self):\n        return 1\n\n    a = 2"
    assert file_info["line_ranges"] == [[1, 4], [6, 9]]
    method = orchestrator._symbol_source_info(source_file, symbol, [second])
    assert (method["start_line"], method["end_line"], method["code"]) == (
        6, 7, "    def run(self):\n        return 1",
    )


def test_changed_source_cannot_be_revalidated_but_saved_snapshot_retains_its_excerpt(client, auth_header, demo_zip, db_session):
    project_url, diagram_url, v1 = create_flow(client, auth_header, demo_zip)
    main_id = re.search(r'(Sym_\w+)\["function: main"\]', v1["mermaid_code"])[1]
    greet_id = re.search(r'(Sym_\w+)\["function: greet"\]', v1["mermaid_code"])[1]
    source_file = db_session.scalars(select(SourceFile).where(SourceFile.relative_path == "demo.py")).one()
    source_file.file_hash = "changed"
    db_session.commit()
    edited = v1["mermaid_code"] + f"\n    {main_id} -- unverified link --> {greet_id}"
    preview = client.post(f"{diagram_url}/preview-mapping", headers=auth_header, json={
        "base_version": 1, "mermaid_code": edited,
    })
    assert preview.status_code == 200
    evidence = preview.json()["data"]
    assert main_id not in evidence
    assert evidence[greet_id]["file_path"] == "helpers.py"
    historical = client.get(f"{project_url}/diagrams/{v1['id']}/versions/1", headers=auth_header)
    assert historical.json()["data"]["node_mapping_json"][main_id] == v1["node_mapping_json"][main_id]
