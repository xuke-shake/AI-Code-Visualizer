from io import BytesIO
from pathlib import Path
import re
from zipfile import ZipFile

import pytest

from app.agents.orchestrator import AgentOrchestrator
from app.core.config import get_settings
from app.models.analysis_task import AnalysisTask
from app.models.diagram import Diagram, DiagramVersion
from app.models.source_file import SourceFile


def generate(client, headers, kind):
    example = Path(__file__).resolve().parents[2] / "examples" / "semester-acceptance"
    upload_zip = BytesIO()
    with ZipFile(upload_zip, "w") as archive:
        for name in ("main.py", "auth.py"):
            archive.write(example / name, name)
        archive.writestr("peer.py", "class Peer:\n    def run(self):\n        return 'peer'\n")
    upload = client.post("/api/uploads", headers=headers, files={
        "file": ("issue9.zip", upload_zip.getvalue(), "application/zip"),
    }).json()["data"]["upload_id"]
    project = client.post("/api/projects", headers=headers, json={
        "name": "Issue 9 follow-up", "source_type": "zip", "upload_id": upload,
    }).json()["data"]["project"]
    url = f"/api/projects/{project['id']}"
    assert client.post(f"{url}/parse", headers=headers, json={"mode": "sync"}).status_code == 200
    response = client.post(f"{url}/analysis", headers=headers, json={
        "diagram_type": kind, "prompt": "Issue 9 follow-up",
    })
    assert response.status_code == 200, response.text
    diagram_id = response.json()["data"]["diagram_id"]
    diagram = client.get(f"/api/diagrams/{diagram_id}", headers=headers).json()["data"]
    return url, diagram


def object_id(code, label):
    return re.search(r'(\w+)\["' + re.escape(label) + r'"\]', code)[1]


def related_classes(baseline):
    outer = object_id(baseline, "Outer (main.py)")
    peer = object_id(baseline, "Peer (peer.py)")
    return outer, peer, baseline + f"\n    {outer} --> {peer}"


def test_class_relation_preserves_sources_in_preview_save_and_history(client, auth_header):
    url, original = generate(client, auth_header, "architecture")
    diagram_url = f"/api/diagrams/{original['id']}"
    outer, peer, edited = related_classes(original["mermaid_code"])
    previous = original["node_mapping_json"]
    assert (previous[f"{outer}+outer"]["start_line"], previous[f"{outer}+outer"]["end_line"]) == (17, 18)

    payload = {"base_version": 1, "mermaid_code": edited}
    preview = client.post(diagram_url + "/preview-mapping", headers=auth_header, json=payload)
    assert preview.status_code == 200
    assert preview.json()["data"] == previous
    for item in preview.json()["data"].values():
        assert "structure_from" not in item
    response = client.patch(diagram_url, headers=auth_header, json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["node_mapping_json"] == previous
    history_url = f"{url}/diagrams/{original['id']}/versions"
    catalog = original.pop("versions")
    assert any(item["id"] == original["id"] and item["version"] == 1 for item in catalog)
    assert client.get(history_url + "/1", headers=auth_header).json()["data"] == original
    assert client.get(history_url + "/2", headers=auth_header).json()["data"]["mermaid_code"] == edited

    replaced = edited.replace(outer, "ReplacedClass")
    changed = client.post(diagram_url + "/preview-mapping", headers=auth_header, json={
        "base_version": 2, "mermaid_code": replaced,
    }).json()["data"]
    assert f"{outer}+outer" not in changed and "ReplacedClass+outer" not in changed
    assert changed[f"{peer}+run"] == previous[f"{peer}+run"]


@pytest.mark.parametrize("rename", [False, True])
def test_fixed_model_class_relation_preserves_only_same_objects(client, auth_header, monkeypatch, rename):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_enabled", "model")
    monkeypatch.setattr(settings, "llm_api_key", "fixed-test")

    def fixed_response(self, *, baseline_mermaid, **kwargs):
        _, _, code = related_classes(baseline_mermaid)
        if rename:
            code = code.replace("Outer (main.py)", "Invoice approval")
        return code, None

    monkeypatch.setattr(AgentOrchestrator, "_try_llm_mermaid", fixed_response)
    _, diagram = generate(client, auth_header, "architecture")
    assert diagram["generation_mode"] == "business"
    outer = object_id(diagram["mermaid_code"], "Invoice approval" if rename else "Outer (main.py)")
    peer = object_id(diagram["mermaid_code"], "Peer (peer.py)")
    mapping = diagram["node_mapping_json"]
    assert mapping[f"{peer}+run"]["file_path"] == "peer.py"
    outer_method = mapping[f"{outer}+outer"]
    assert outer_method["file_path"] == (None if rename else "main.py")
    assert outer_method["start_line"] == (None if rename else 17)
    assert all("structure_from" not in item for item in mapping.values())


def install_legacy_row(db, generated, *, mode="structural_fallback", change=None):
    diagram = db.get(Diagram, generated["id"])
    version = db.get(DiagramVersion, (diagram.id, 1))
    mapping = {
        key: {name: value for name, value in item.items() if name not in ("object_label", "structure_from")}
        for key, item in generated["node_mapping_json"].items()
    }
    code = diagram.mermaid_code
    if change:
        code = change(code, mapping)
    diagram.node_mapping_json = version.node_mapping_json = mapping
    diagram.mermaid_code = version.mermaid_code = code
    task = db.query(AnalysisTask).filter_by(project_id=diagram.project_id, task_type="diagram").one()
    task.result_json = {**task.result_json, "generation_mode": mode}
    db.commit()
    return code, mapping


def test_legacy_rule_recovers_original_source_after_reindex_and_rejects_same_label_spoof(client, auth_header, db_session):
    url, generated = generate(client, auth_header, "flowchart")
    validate = object_id(generated["mermaid_code"], "function: validate")
    expected = generated["node_mapping_json"][validate]

    def add_same_label(code, mapping):
        mapping["Extra"] = {**mapping[validate], "node_id": "Extra"}
        return code + '\n    Extra["function: validate"]'

    code, raw = install_legacy_row(db_session, generated, change=add_same_label)
    indexed = db_session.get(SourceFile, expected["file_id"])
    indexed.file_hash = "f" * 64
    db_session.commit()
    saved_url = f"{url}/diagrams/{generated['id']}/versions/1"
    for path in (saved_url, f"/api/diagrams/{generated['id']}"):
        response = client.get(path, headers=auth_header)
        assert response.status_code == 200, response.text
        diagram = response.json()["data"]
        assert diagram["mermaid_code"] == code and diagram["version"] == 1
        evidence = diagram["node_mapping_json"]
        assert evidence[validate]["object_label"] == "function: validate"
        for key in ("file_path", "file_hash", "code_version", "start_line", "end_line", "code"):
            assert evidence[validate][key] == expected[key]
        assert "object_label" not in evidence["Extra"]
    db_session.expire_all()
    assert db_session.get(DiagramVersion, (generated["id"], 1)).node_mapping_json == raw


def test_legacy_model_does_not_recover_reused_or_unchanged_rule_ids(client, auth_header, db_session):
    _, generated = generate(client, auth_header, "flowchart")
    validate = object_id(generated["mermaid_code"], "function: validate")
    target = object_id(generated["mermaid_code"], "function: target")

    def change_meaning(code, _mapping):
        return code.replace("function: validate", "Approve unrelated invoice")

    _, raw = install_legacy_row(db_session, generated, mode="business", change=change_meaning)
    response = client.get(f"/api/diagrams/{generated['id']}", headers=auth_header)
    assert response.status_code == 200
    mapping = response.json()["data"]["node_mapping_json"]
    assert "object_label" not in mapping[validate]
    assert "object_label" not in mapping[target]
    assert mapping == raw


@pytest.mark.parametrize("key,value", [
    ("file_hash", "f" * 64), ("file_path", "other/auth.py"), ("code_version", "unknown"),
    ("end_line", 3), ("code", "def validate():\n    return False"),
])
def test_invalid_legacy_source_evidence_is_not_upgraded(client, auth_header, db_session, key, value):
    _, generated = generate(client, auth_header, "flowchart")
    validate = object_id(generated["mermaid_code"], "function: validate")

    def spoil(code, mapping):
        mapping[validate][key] = value
        return code

    _, raw = install_legacy_row(db_session, generated, change=spoil)
    response = client.get(f"/api/diagrams/{generated['id']}", headers=auth_header)
    assert response.status_code == 200
    assert response.json()["data"]["node_mapping_json"][validate] == raw[validate]

