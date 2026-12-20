"""Issue #11 second review: scope, real SQLite lock timing and parse progress."""
from io import BytesIO
import json
import sqlite3
from threading import Event
from time import monotonic, sleep
from zipfile import ZipFile

import pytest
from sqlalchemy import event, inspect, select

from app.agents.orchestrator import AgentOrchestrator
from app.core.config import get_settings
from app.models.agent_run import AgentRun
from app.models.code_chunk import CodeChunk
from app.models.dependency import Dependency
from app.models.diagram import Diagram
from app.models.project import Project
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from app.parsing import file_scanner
from app.services import diagram_service, index_service
from test_issue11_tasks import analysis, background, data, make_project, task, until, upload


def project_with_two_files(client, headers, *, ambiguous=False):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        demo = "from src.other import helper\n\nclass Pipeline:\n    def run(self):\n        return helper()\n"
        if ambiguous:
            demo += "\ndef helper():\n    return 9\n"
        archive.writestr("src/demo.py", demo)
        archive.writestr("src/other.py", "def helper():\n    return 1\n")
    uploaded = data(client.post("/api/uploads", headers=headers, files={"file": ("two.zip", buffer.getvalue())}))
    project = data(client.post("/api/projects", headers=headers, json={
        "name": "两文件范围复验", "source_type": "zip", "upload_id": uploaded["upload_id"],
    }))["project"]["id"]
    parsed = data(client.post(f"/api/projects/{project}/parse", headers=headers, json={"mode": "sync"}))
    assert parsed["status"] == "success"
    return project


@pytest.mark.parametrize("selected", [None, "src/demo.py::Pipeline.run"], ids=["both-files", "qualified-method"])
def test_scope_follows_selection_in_context_and_node_mapping(client, auth_header, monkeypatch, selected):
    project_id = project_with_two_files(client, auth_header)
    paths = ["src/demo.py", "src/other.py"]
    expected_paths = set(paths if selected is None else paths[:1])
    observed = {}
    run = AgentOrchestrator.run_analysis

    def observe(self, project_name, prompt, diagram_type, **kwargs):
        observed.update(kwargs)
        assert "helper()" in prompt
        return run(self, project_name, prompt, diagram_type, **kwargs)

    monkeypatch.setattr(AgentOrchestrator, "run_analysis", observe)
    params = {"selectedPaths": paths}
    if selected is not None:
        params["selectedFunction"] = selected
    result = analysis(client, auth_header, project_id, mode="sync",
                      prompt="为两个文件生成整体结构图，略过 helper() 的实现细节。", parameters=params)
    result_data = task(client, auth_header, result["task_id"])["result_json"]
    scope = result_data["analysis_scope"]
    assert scope["kind"] == ("files" if selected is None else "function")
    assert set(scope["paths"]) == expected_paths
    snapshot = observed["snapshot"]
    assert {item.relative_path for item in snapshot.source_files} == expected_paths
    if selected:
        assert scope["function"]["qualified_name"] == "Pipeline.run"
        assert {item.qualified_name for item in snapshot.symbols} == {"Pipeline.run"}
        assert all(chunk.symbol_name == "Pipeline.run" for chunk in snapshot.chunks)
    else:
        assert {snapshot.source_files[0].id, snapshot.source_files[1].id} <= {chunk.file_id for chunk in snapshot.chunks}
    assert snapshot.code_version == result_data["code_version"]
    diagram = data(client.get(f"/api/diagrams/{result['diagram_id']}", headers=auth_header))
    resolved = [item for item in diagram["node_mapping_json"].values() if item.get("file_path")]
    assert {item["file_path"] for item in resolved} == expected_paths
    assert {item["code_version"] for item in resolved} == {snapshot.code_version}


@pytest.mark.parametrize(("selected_paths", "target"), [
    (["src/demo.py", "src/other.py"], "helper"),
    (["src/demo.py"], "src/other.py::helper"),
])
def test_explicit_function_ambiguity_or_outside_scope_is_rejected(client, auth_header, selected_paths, target):
    project_id = project_with_two_files(client, auth_header, ambiguous=True)
    response = client.post(f"/api/projects/{project_id}/analysis", headers=auth_header, json={
        "prompt": "画函数结构", "mode": "sync",
        "parameters": {"selectedPaths": selected_paths, "selectedFunction": target},
    })
    assert response.status_code == 400
    failure = response.json()
    assert "函数" in failure["message"] and "文件路径" in failure["message"]
    record = task(client, auth_header, failure["data"]["task_id"])
    assert (record["status"], record["stage"], record["diagram_id"]) == ("failed", "failed", None)


def business_rows(db, project_id):
    data_by_table = {}
    for model in (Diagram, SourceFile, Symbol, CodeChunk, Dependency):
        rows = db.scalars(select(model).where(model.project_id == project_id).order_by(model.id))
        data_by_table[model.__tablename__] = [
            tuple(getattr(row, column.key) for column in inspect(model).columns) for row in rows
        ]
    return data_by_table


@pytest.mark.parametrize("operation", ["diagram", "parse"])
def test_publication_commit_cannot_wait_for_reader_past_deadline(
    operation, background, client, auth_header, test_database, monkeypatch,
):
    pool, factory = background
    project_id = make_project(client, auth_header)
    existing = analysis(client, auth_header, project_id, mode="sync")["diagram_id"]
    if operation == "parse":
        replacement = upload(client, auth_header, "replacement")
        data(client.patch(f"/api/projects/{project_id}", headers=auth_header, json={"upload_id": replacement}))
    with factory() as db:
        before = business_rows(db, project_id)
        original_version = db.get(Project, project_id).last_index_version
        original_agents = list(db.scalars(select(AgentRun.id).order_by(AgentRun.id)))
    prepared, allow_commit, commit_entered = Event(), Event(), Event()
    trace = {}
    engine = test_database["engine"]
    module = diagram_service if operation == "diagram" else index_service
    real_finish = module.finish_success
    monkeypatch.setattr(get_settings(), "task_timeout_seconds", 1)

    def finish(db, task_id, message, result, *, deadline=None):
        real_finish(db, task_id, message, result, deadline=deadline)
        assert deadline is not None
        trace["deadline"] = deadline
        trace["driver"] = db.connection().connection.driver_connection
        if operation == "parse":
            names = set(db.scalars(select(Symbol.name).where(Symbol.project_id == project_id)))
            assert "replacement" in names
        prepared.set()
        assert allow_commit.wait(8)

    def on_commit(conn):
        if conn.connection.driver_connection is trace.get("driver") and not commit_entered.is_set():
            trace["commit"] = monotonic()
            commit_entered.set()

    def on_checkin(driver, _record):
        if driver is trace.get("driver") and "restored_timeout" not in trace:
            trace["restored_timeout"] = driver.execute("PRAGMA busy_timeout").fetchone()[0]
            trace["returned_to_pool"] = monotonic()

    monkeypatch.setattr(module, "finish_success", finish)
    event.listen(engine, "commit", on_commit)
    event.listen(engine, "checkin", on_checkin)
    reader = sqlite3.connect(test_database["database_path"])
    try:
        started = (analysis(client, auth_header, project_id) if operation == "diagram" else
                   data(client.post(f"/api/projects/{project_id}/parse", headers=auth_header, json={"mode": "async"})))
        assert prepared.wait(8)
        reader.execute("BEGIN")
        reader.execute("SELECT status FROM analysis_tasks WHERE id = ?", (started["task_id"],)).fetchone()
        assert reader.in_transaction
        allow_commit.set()
        assert commit_entered.wait(5)
        assert trace["commit"] < trace["deadline"], "测试应在超时前进入真正的提交"
        sleep(max(0, trace["deadline"] + .65 - monotonic()))
        released = monotonic()
        reader.rollback()
        pool.submit(lambda: None).result(timeout=8)
    finally:
        reader.close()
        allow_commit.set()
        pool.submit(lambda: None).result(timeout=8)
        event.remove(engine, "commit", on_commit)
        event.remove(engine, "checkin", on_checkin)

    final = until(client, auth_header, started["task_id"], lambda row: row["status"] in ("success", "failed"))
    print(f"{operation}: commit intent {trace['commit']-trace['deadline']:+.3f}s, "
          f"read-lock release {released-trace['deadline']:+.3f}s, task #{final['id']} {final['status']}/{final['stage']}")
    assert (final["status"], final["stage"], final["diagram_id"]) == ("failed", "timeout", None)
    if operation == "parse":
        assert not (final["result_json"] or {}).get("code_version")
    assert trace["restored_timeout"] == 5000
    assert trace["returned_to_pool"] < released, "发布事务应在外部读锁释放前回滚并归还连接"
    print(f"{operation}: publication connection restored at {trace['returned_to_pool']-trace['deadline']:+.3f}s")
    with factory() as db:
        after = business_rows(db, project_id)
        assert after == before
        assert db.get(Diagram, existing) is not None
        assert list(db.scalars(select(AgentRun.id).order_by(AgentRun.id))) == original_agents
        project = db.get(Project, project_id)
        assert project.last_index_version == original_version
        assert project.active_parse_task_id is None
        assert project.status == ("failed" if operation == "parse" else "ready")


def test_scan_stays_parsing_and_timeout_is_visible_before_terminal_can_be_written(
    background, client, auth_header, test_database, monkeypatch,
):
    pool, factory = background
    project_id = make_project(client, auth_header)
    analysis(client, auth_header, project_id, mode="sync")
    with factory() as db:
        before = business_rows(db, project_id)
        revision = db.get(Project, project_id).last_index_version
    entered, release, syntax_reached = Event(), Event(), Event()
    original = file_scanner.scan_zip_inventory
    import app.parsing as parsing
    original_parse_source = parsing.parse_source

    def pause_scan(*args, **kwargs):
        entered.set()
        assert release.wait(8)
        return original(*args, **kwargs)

    def observe_syntax(*args, **kwargs):
        syntax_reached.set()
        return original_parse_source(*args, **kwargs)

    monkeypatch.setattr(file_scanner, "scan_zip_inventory", pause_scan)
    monkeypatch.setattr(parsing, "parse_source", observe_syntax)
    monkeypatch.setattr(get_settings(), "task_timeout_seconds", 1)
    writer = sqlite3.connect(test_database["database_path"], timeout=.3)
    try:
        started = data(client.post(f"/api/projects/{project_id}/parse", headers=auth_header, json={"mode": "async"}))
        task_id = started["task_id"]
        assert entered.wait(8)
        phase = task(client, auth_header, task_id)
        assert (phase["status"], phase["stage"]) == ("running", "parsing")
        writer.execute("BEGIN IMMEDIATE")  # 独立写事务能取锁，解析扫描没有持有写锁。
        settling = until(client, auth_header, task_id, lambda row: row.get("timeout_pending") is True)
        assert (settling["status"], settling["stage"], settling["can_retry"]) == ("running", "parsing", False)
        assert "等待" in settling["message"]
        snapshot = client.get(f"/api/tasks/{task_id}/events", headers=auth_header)
        assert json.loads(snapshot.text.split("data: ", 1)[1])["timeout_pending"] is True
        release.set()
    finally:
        release.set()
        writer.close()
        pool.submit(lambda: None).result(timeout=8)
    final = until(client, auth_header, task_id, lambda row: row["stage"] == "timeout")
    assert final["timeout_pending"] is False and final["can_retry"]
    print(f"parse: task #{task_id} {settling['status']}/{settling['stage']} timeout_pending={settling['timeout_pending']}"
          f" -> {final['status']}/{final['stage']} retry={final['can_retry']}")
    assert not syntax_reached.is_set()
    with factory() as db:
        assert business_rows(db, project_id) == before
        assert db.get(Project, project_id).last_index_version == revision
        assert db.get(Project, project_id).status == "ready"


def test_parse_waiting_for_a_writer_does_not_enter_index_writes(
    background, client, auth_header, test_database, monkeypatch,
):
    pool, factory = background
    project_id = make_project(client, auth_header)
    diagram_id = analysis(client, auth_header, project_id, mode="sync")["diagram_id"]
    with factory() as db:
        before = business_rows(db, project_id)
        revision = db.get(Project, project_id).last_index_version
    before_guard, proceed, writing = Event(), Event(), Event()
    trace = {}
    engine = test_database["engine"]
    original = index_service.parse_project
    monkeypatch.setattr(get_settings(), "task_timeout_seconds", 1)

    def stop_before_guard(conn, cursor, statement, parameters, *args):
        if statement.startswith("UPDATE projects") and "EXISTS" in statement and "active_parse_task_id" in statement:
            before_guard.set()
            assert proceed.wait(8)
            trace["write_attempt"] = monotonic()

    def observe_writes(*args):
        writing.set()
        return original(*args)

    event.listen(engine, "before_cursor_execute", stop_before_guard)
    monkeypatch.setattr(index_service, "parse_project", observe_writes)
    writer = sqlite3.connect(test_database["database_path"])
    try:
        start = monotonic()
        started = data(client.post(f"/api/projects/{project_id}/parse", headers=auth_header, json={"mode": "async"}))
        assert before_guard.wait(8)
        writer.execute("BEGIN IMMEDIATE")
        proceed.set()
        over = until(client, auth_header, started["task_id"], lambda row: row.get("timeout_pending"))
        assert over["stage"] == "saving"
        released = monotonic()
        writer.rollback()
    finally:
        writer.close()
        proceed.set()
        pool.submit(lambda: None).result(timeout=8)
        event.remove(engine, "before_cursor_execute", stop_before_guard)
    final = until(client, auth_header, started["task_id"], lambda row: row["stage"] == "timeout")
    print(f"parse: write attempt at {trace['write_attempt']-start:.3f}s, "
          f"write-lock release at {released-start:.3f}s, task #{final['id']} {final['status']}/{final['stage']}")
    assert not writing.is_set()
    with factory() as db:
        assert business_rows(db, project_id) == before
        assert db.get(Project, project_id).last_index_version == revision
        assert db.get(Project, project_id).status == "ready"
        assert not db.get(Diagram, diagram_id).is_outdated


def test_index_commit_stays_successful_when_the_parse_worker_returns_late(
    background, client, auth_header, monkeypatch,
):
    from app.services.index_service import IndexService
    from app.tasks import common

    pool, factory = background
    project_id = make_project(client, auth_header, parse=False)
    finished, allow_exit, watcher_checked = Event(), Event(), Event()
    real_parse, real_mark = IndexService.parse_full, common.mark_terminal
    monkeypatch.setattr(get_settings(), "task_timeout_seconds", 2)

    def after_commit(self, project, task, **kwargs):
        result = real_parse(self, project, task, **kwargs)
        finished.set()
        assert allow_exit.wait(8)
        return result

    def checked(*args):
        real_mark(*args)
        watcher_checked.set()

    monkeypatch.setattr(IndexService, "parse_full", after_commit)
    monkeypatch.setattr(common, "mark_terminal", checked)
    try:
        started = data(client.post(f"/api/projects/{project_id}/parse", headers=auth_header, json={"mode": "async"}))
        assert finished.wait(8)
        assert watcher_checked.wait(8)
        row = task(client, auth_header, started["task_id"])
        assert (row["status"], row["stage"], row["timeout_pending"]) == ("success", "finished", False)
    finally:
        allow_exit.set()
        pool.submit(lambda: None).result(timeout=8)
    with factory() as db:
        project = db.get(Project, project_id)
        assert (project.status, project.last_index_version) == ("ready", row["result_json"]["code_version"])
        assert db.scalar(select(SourceFile.id).where(SourceFile.project_id == project_id)) is not None
