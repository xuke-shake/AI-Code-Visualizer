"""One business action can point to several excerpts in the same source revision."""
import json

import pytest

from app.models.diagram import Diagram, DiagramVersion
from app.models.project import Project
from app.models.source_file import SourceFile
from app.models.source_snapshot import SourceSnapshot
from app.services.export_service import ExportService
from app.services.source_service import _archived_evidence
from app.tools.diagram_evidence import pack_locations, source_locations
from test_final_index_contract import create, run_task


GRAPH = 'flowchart TD\nA["保存订单"]'


def save_diagram(client, headers, db, files, excerpts, scope=None):
    project, _ = create(client, headers, files)
    task = run_task(client, headers, project)
    assert task["status"] == "success"
    revision = task["result_json"]["code_version"]
    sources = {s.relative_path: s for s in db.query(SourceFile).filter_by(project_id=project)}
    locations = [
        dict(node_id="A", object_label="保存订单", diagram_type="flowchart", object_type="file",
             file_id=sources[path].id, file_hash=sources[path].file_hash, file_path=path,
             code_version=revision, start_line=n, end_line=n, reference_line=n, code=code, unresolved=False)
        for path, n, code in excerpts
    ]
    fields = dict(version=1, title="多位置", mermaid_code=GRAPH, node_mapping_json={"A": pack_locations(locations)})
    diagram = Diagram(project_id=project, creator_id=db.get(Project, project).owner_id, diagram_type="flowchart", **fields)
    db.add(diagram)
    db.flush()
    db.add(DiagramVersion(diagram_id=diagram.id, code_version=revision,
                          generation_json=dict(generation_mode="business", analysis_scope=scope), **fields))
    db.commit()
    return diagram, revision, locations


@pytest.fixture
def saved(client, auth_header, db_session):
    files = {"store.ts": "saveOrder()\r\n", "api.py": "def save():\n    write_record()\n"}
    return save_diagram(client, auth_header, db_session, files,
                        [("store.ts", 1, "saveOrder()"), ("api.py", 2, "    write_record()")])


def test_history_rename_export_and_archived_secondary_evidence(client, auth_header, db_session, saved):
    diagram, revision, locations = saved
    url = f"/api/diagrams/{diagram.id}"
    response = client.patch(url, headers=auth_header, json={"base_version": 1, "title": "改名"})
    assert response.status_code == 200, response.text
    assert source_locations(response.json()["data"]["node_mapping_json"]["A"]) == locations
    exporter = ExportService(db_session)
    exported = exporter.export_diagram(diagram, "markdown", version=1)
    text = (exporter.settings.storage_path / exported["object_key"]).read_text(encoding="utf8")
    proof = json.loads(text.split("```json\n")[1].split("\n```")[0])
    assert proof["locations"] == [["A", "store.ts", 1, 1], ["A", "api.py", 2, 2]]
    assert proof["revision"] == revision and proof["version"] == 1
    db_session.query(SourceSnapshot).filter_by(project_id=diagram.project_id).delete()
    db_session.commit()
    assert _archived_evidence(db_session, diagram.project_id, revision, "api.py", 2, 2) == ["    write_record()"]
    assert source_locations(client.get(url, headers=auth_header).json()["data"]["node_mapping_json"]["A"]) == locations


@pytest.mark.parametrize("changed", [0, 1])
def test_preview_and_save_drop_only_outdated_file(client, auth_header, db_session, saved, changed):
    diagram, revision, locations = saved
    url = f"/api/diagrams/{diagram.id}"
    db_session.get(SourceFile, locations[changed]["file_id"]).file_hash = "changed"
    db_session.commit()
    payload = {"base_version": 1, "mermaid_code": GRAPH + '\nB["新操作"]\nA --> B'}
    preview = client.post(url + "/preview-mapping", headers=auth_header, json=payload)
    assert preview.status_code == 200, preview.text
    current = preview.json()["data"]
    assert current == {"A": locations[1 - changed]}
    saved_response = client.patch(url, headers=auth_header, json=payload).json()["data"]
    assert saved_response["node_mapping_json"] == current and saved_response["code_version"] == revision
    history = client.get(f"/api/projects/{diagram.project_id}/diagrams/{diagram.id}/versions/1", headers=auth_header)
    assert source_locations(history.json()["data"]["node_mapping_json"]["A"]) == locations


@pytest.mark.parametrize("wrong", [dict(code_version="other"), dict(file_hash="wrong"), dict(code="wrong()")])
def test_unverified_second_location_is_not_returned(client, auth_header, db_session, saved, wrong):
    diagram, _, locations = saved
    version = db_session.get(DiagramVersion, (diagram.id, 1))
    version.node_mapping_json = {"A": pack_locations([locations[0], dict(locations[1], **wrong)])}
    db_session.commit()
    data = client.get(f"/api/diagrams/{diagram.id}", headers=auth_header).json()["data"]
    assert data["node_mapping_json"] == {"A": locations[0]}


@pytest.mark.parametrize("with_lines", [True, False])
def test_script_function_clipped_columns_are_not_archived_as_whole_lines(
    client, auth_header, db_session, with_lines,
):
    path = "orders.ts"
    files = {path: "const before = 1; function send() { open()\n    saveOrder()\n    close() } const after = 2;\n"}
    fn = dict(path=path, name="send", qualified_name="send")
    if with_lines:
        fn.update(start_line=1, end_line=3)
    diagram, revision, locations = save_diagram(
        client, auth_header, db_session, files,
        [(path, 1, "function send() { open()"), (path, 3, "    close() }")],
        dict(kind="function", paths=[path], function=fn),
    )
    data = client.get(f"/api/diagrams/{diagram.id}", headers=auth_header).json()["data"]
    assert source_locations(data["node_mapping_json"]["A"]) == locations
    db_session.query(SourceSnapshot).filter_by(project_id=diagram.project_id).delete()
    db_session.commit()
    assert _archived_evidence(db_session, diagram.project_id, revision, path, 1, 1) is None
    assert _archived_evidence(db_session, diagram.project_id, revision, path, 3, 3) is None


@pytest.mark.parametrize("wrong", [
    dict(file_hash="bad"), dict(reference_line=2), dict(reference_line=None), dict(code="void()"),
    dict(file_path="outside.ts"), dict(start_line=0), dict(end_line=2),
])
def test_single_site_checked_just_like_a_secondary_site(client, auth_header, db_session, saved, wrong):
    diagram, _, locations = saved
    version = db_session.get(DiagramVersion, (diagram.id, 1))
    version.generation_json = dict(version.generation_json, analysis_scope={"paths": ["store.ts"]})
    version.node_mapping_json = {"A": dict(locations[0], **wrong)}
    db_session.commit()
    data = client.get(f"/api/diagrams/{diagram.id}", headers=auth_header).json()["data"]
    assert not source_locations((data["node_mapping_json"] or {}).get("A"))


def test_editing_preserves_context_limits_without_provider_text(client, auth_header, db_session, saved):
    diagram, _, _ = saved
    snap = db_session.get(DiagramVersion, (diagram.id, 1))
    snap.generation_json = dict(snap.generation_json, reason="Provider内部信息 已省略部分源码。目标代码证据不足")
    db_session.commit()
    for version in (1, 2):
        data = client.patch(f"/api/diagrams/{diagram.id}", headers=auth_header,
                            json={"base_version": version, "mermaid_code": GRAPH + f"\n%% edit {version}"}).json()["data"]
        assert data["generation_mode"] == "edited" and "手工编辑" in data["generation_reason"]
        assert "省略部分源码" in data["generation_reason"] and "目标代码证据不足" in data["generation_reason"]
        assert "Provider" not in data["generation_reason"]
        db_session.expire_all()
        service = ExportService(db_session)
        ref = service.export_diagram(diagram, "markdown")
        text = (service.settings.storage_path / ref["object_key"]).read_text(encoding="utf8")
        assert "目标代码证据不足" in text and "省略部分源码" in text and "Provider" not in text
