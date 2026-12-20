import pytest

from test_code_qa import model, reply  # noqa: F401
from test_final_index_contract import create, overwrite, run_task


FILES = {
    "auth.py": "# Authentication\n\ndef issue6_same_name():\n    return 'auth_role'\n",
    "admin.py": "# Administration\n\ndef issue6_same_name():\n    return 'admin_role'\n",
}


@pytest.fixture
def indexed_pair(client, auth_header):
    project_id, upload_id = create(client, auth_header, FILES)
    first = run_task(client, auth_header, project_id)
    assert first["status"] == "success"
    return project_id, upload_id, first["result_json"]["code_version"]


def functions(client, headers, project_id):
    response = client.get(f"/api/projects/{project_id}/functions", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_indexed_functions_scope_analysis_and_independent_version_catalog(client, auth_header, indexed_pair):
    project_id, _, revision = indexed_pair
    rows = functions(client, auth_header, project_id)
    assert [(item["name"], item["file_path"], item["start_line"], item["end_line"], item["source_revision"]) for item in rows] == [
        ("issue6_same_name", "admin.py", 3, 4, revision),
        ("issue6_same_name", "auth.py", 3, 4, revision),
    ]
    admin, auth = rows
    assert admin["id"] != auth["id"]
    for function in (auth, admin):
        response = client.post(f"/api/projects/{project_id}/analysis", headers=auth_header, json={
            "prompt": function["file_path"], "function_id": function["id"], "source_revision": revision,
        })
        assert response.status_code == 200, response.text
        start = response.json()["data"]
        task = client.get(f"/api/tasks/{start['task_id']}", headers=auth_header).json()["data"]
        scope = task["result_json"]["analysis_scope"]
        assert task["result_json"]["code_version"] == revision
        assert task["result_json"]["diagram_version"] == 1
        assert scope["paths"] == [function["file_path"]]
        assert scope["function"] == {
            "id": function["id"], "path": function["file_path"], "name": function["name"],
            "qualified_name": function["name"], "start_line": 3, "end_line": 4,
        }
        diagram_id = start["diagram_id"]
        diagram = client.get(f"/api/projects/{project_id}/diagrams/{diagram_id}/versions/1", headers=auth_header)
        assert diagram.status_code == 200, diagram.text
        data = diagram.json()["data"]
        assert data["code_version"] == revision
        assert {item["file_path"] for item in data["node_mapping_json"].values() if item.get("file_path")} == {
            function["file_path"],
        }

    catalog = client.get(f"/api/projects/{project_id}/diagram-versions", headers=auth_header)
    assert catalog.status_code == 200, catalog.text
    assert [(item["title"], item["version"]) for item in catalog.json()["data"]] == [("admin.py", 1), ("auth.py", 1)]
    assert all(item["saved_at"] for item in catalog.json()["data"])


@pytest.mark.parametrize("endpoint, text_key", [("analysis", "prompt"), ("questions", "question")])
def test_function_scope_requires_current_revision_and_project(
    client, auth_header, indexed_pair, test_database, endpoint, text_key,
):
    project_id, upload_id, revision = indexed_pair
    function_id = functions(client, auth_header, project_id)[0]["id"]
    url = f"/api/projects/{project_id}/{endpoint}"
    payload = {text_key: "issue6_same_name", "function_id": function_id}
    assert client.post(url, headers=auth_header, json=payload).status_code == 422
    foreign_project, _ = create(client, auth_header, {"other.py": "def another():\n    return 9\n"})
    foreign_revision = run_task(client, auth_header, foreign_project)["result_json"]["code_version"]
    response = client.post(
        f"/api/projects/{foreign_project}/{endpoint}", headers=auth_header,
        json={**payload, "source_revision": foreign_revision},
    )
    assert response.status_code == 404, response.text

    overwrite(test_database, upload_id, {**FILES, "admin.py": "\n" + FILES["admin.py"]})
    second = run_task(client, auth_header, project_id)
    assert second["result_json"]["code_version"] != revision
    response = client.post(url, headers=auth_header, json={**payload, "source_revision": revision})
    assert response.status_code == 409, response.text


def test_function_qa_retrieval_refusals_and_history(client, auth_header, indexed_pair, model):  # noqa: F811
    project_id, _, revision = indexed_pair
    admin, auth = functions(client, auth_header, project_id)

    def ask(question, function):
        response = client.post(f"/api/projects/{project_id}/questions", headers=auth_header, json={
            "question": question, "function_id": function["id"], "source_revision": revision,
        })
        assert response.status_code == 200, response.text
        return response.json()["data"]

    for question in ("qvxkquufldmnbx", "auth_role"):
        record = ask(question, admin)
        assert (record["status"], record["evidence"]) == ("insufficient_evidence", [])
    model.assert_not_called()

    model.return_value.content = reply("返回 admin_role [1]。", citations=[{"id": 1, "quote": "return 'admin_role'"}])
    record = ask("issue6_same_name 返回什么", admin)
    assert record["status"] == "answered", record
    evidence, = record["evidence"]
    assert (evidence["file"], evidence["start_line"], evidence["end_line"], evidence["revision"]) == (
        "admin.py", 3, 4, revision,
    )
    assert "auth.py" not in model.call_args.args[1]
    saved = client.get(f"/api/questions/{record['id']}", headers=auth_header)
    assert saved.json()["data"] == record

    for response in (
        reply("当前源码没有给出这部分行为。", sufficient=False),
        "INSUFFICIENT_EVIDENCE\nNo additional implementation is shown.",
        "无法根据当前代码证据回答这个问题。",
        "There is insufficient code evidence to answer the question.",
    ):
        model.return_value.content = response
        record = ask("issue6_same_name 返回什么", auth)
        assert (record["status"], record["evidence"]) == ("insufficient_evidence", []), record

    model.side_effect = RuntimeError("example internal error")
    record = ask("issue6_same_name 返回什么", auth)
    assert (record["status"], record["evidence"]) == ("failed", [])
    assert "example internal error" not in record["reason"]

