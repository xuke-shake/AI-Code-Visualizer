from unittest.mock import patch

from app.models.code_chunk import CodeChunk
from app.models.project import Project
from app.models.source_file import SourceFile
from app.services.semantic_search import build_semantic_index, search_code, search_semantic


def _indexed_project(db_session, auth_header):
    # Resolve the registered user without depending on token internals.
    from app.models.user import User
    user = db_session.query(User).filter_by(email="u@example.com").one()
    project = Project(owner_id=user.id, name="qa-demo", source_type="git", status="ready",
                      last_index_version="git:v3:test-revision")
    db_session.add(project)
    db_session.flush()
    source = SourceFile(project_id=project.id, relative_path="auth.py", language="python",
                        file_hash="abc", size_bytes=100, line_count=4, parse_status="success")
    db_session.add(source)
    db_session.flush()
    db_session.add(CodeChunk(project_id=project.id, file_id=source.id, chunk_type="function",
                             symbol_name="authenticate_user", start_line=1, end_line=4,
                             content="def authenticate_user(email, password):\n    user = find_user(email)\n    verify_password(password)\n    return user", content_hash="hash"))
    db_session.commit()
    return project, user


def test_semantic_search_builds_revision_scoped_vectors_and_merges_sources(db_session, client, auth_header):
    project, _ = _indexed_project(db_session, auth_header)
    assert build_semantic_index(db_session, project) == 1
    hits = search_semantic(db_session, project, "用户登录时如何验证身份")
    assert hits and hits[0]["file"] == "auth.py"
    assert hits[0]["revision"] == project.last_index_version
    merged = search_code(db_session, project, "authenticate_user")
    assert len(merged) == 1
    assert merged[0]["sources"] == ["keyword", "semantic"]


def test_qa_success_and_history_restore_evidence(db_session, client, auth_header):
    project, _ = _indexed_project(db_session, auth_header)
    with patch("app.api.qa.LLMProvider") as provider:
        provider.return_value.chat.return_value.content = "用户凭据会经过校验。[1]"
        response = client.post(f"/api/projects/{project.id}/questions", headers=auth_header,
                               json={"question": "用户如何验证身份"})
    assert response.status_code == 200, response.text
    record = response.json()["data"]
    assert record["status"] == "answered"
    assert record["evidence"][0]["file"] == "auth.py"
    assert record["source_revision"] == project.last_index_version
    restored = client.get(f"/api/questions/{record['id']}", headers=auth_header)
    assert restored.status_code == 200
    assert restored.json()["data"]["evidence"] == record["evidence"]


def test_qa_reports_insufficient_evidence_and_model_failure(client, auth_header, db_session):
    project, _ = _indexed_project(db_session, auth_header)
    with patch("app.api.qa.build_semantic_index", return_value=1), \
         patch("app.api.qa.search_code", return_value=[]):
        response = client.post(f"/api/projects/{project.id}/questions", headers=auth_header,
                               json={"question": "未实现的业务规则是什么"})
    assert response.status_code == 200
    assert response.json()["data"]["status"] == "insufficient_evidence"

    with patch("app.api.qa.LLMProvider") as provider, \
         patch("app.api.qa.build_semantic_index", return_value=1), \
         patch("app.api.qa.search_code", return_value=[{"file": "auth.py", "start_line": 1,
             "end_line": 4, "symbol": "authenticate_user", "content": "verify_password()",
             "revision": project.last_index_version, "score": 0.9, "sources": ["semantic"]}]):
        provider.return_value.chat.side_effect = RuntimeError("model unavailable")
        failed = client.post(f"/api/projects/{project.id}/questions", headers=auth_header,
                             json={"question": "用户如何验证身份"})
    assert failed.status_code == 200
    assert failed.json()["data"]["status"] == "failed"
    assert "model unavailable" in failed.json()["data"]["reason"]
