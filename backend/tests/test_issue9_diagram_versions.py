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
