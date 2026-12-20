"""Issue #11: exercise the real task APIs and SQLite transactions."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Event
from time import monotonic, sleep
from zipfile import ZipFile

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.analysis_task import AnalysisTask
from app.models.diagram import Diagram
from app.models.project import Project
from app.tasks import analysis_worker, common, executor, parse_worker


def upload(client, headers, entry="main"):
    payload = BytesIO()
    with ZipFile(payload, "w") as archive:
        archive.writestr("src/demo.py", f"def {entry}():\n    return 1\n\ndef other():\n    return 2\n")
    response = client.post("/api/uploads", headers=headers, files={"file": ("demo.zip", payload.getvalue())})
    return data(response)["upload_id"]


def data(response):
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest.fixture()
def background(test_database, monkeypatch):
    factory = test_database["session_factory"]
    for module in (analysis_worker, common, parse_worker):
        monkeypatch.setattr(module, "SessionLocal", factory)
    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(executor, "_executor", pool)
        yield pool, factory


def make_project(client, headers, parse=True):
    project_id = data(client.post("/api/projects", headers=headers, json={
        "name": "后台验收", "source_type": "zip", "upload_id": upload(client, headers),
    }))["project"]["id"]
    if parse:
        result = data(client.post(f"/api/projects/{project_id}/parse", headers=headers, json={"mode": "sync"}))
        assert result["status"] == "success", result
    return project_id


def analysis(client, headers, project_id, **payload):
    return data(client.post(f"/api/projects/{project_id}/analysis", headers=headers, json={
        "prompt": "为 main 生成流程图", "mode": "async", **payload,
    }))


def task(client, headers, task_id):
    return data(client.get(f"/api/tasks/{task_id}", headers=headers))


def until(client, headers, task_id, predicate):
    end = monotonic() + 8
    while monotonic() < end:
        current = task(client, headers, task_id)
        if predicate(current):
            return current
        sleep(0.025)
    pytest.fail(f"任务 {task_id} 未到预期状态: {current}")


def test_function_result_and_successful_retry_rejection(client, auth_header):
    project_id = make_project(client, auth_header)
    result = analysis(client, auth_header, project_id, mode="sync", parameters={
        "selectedPaths": ["src/demo.py"], "selectedFunction": "main",
    })
    record = task(client, auth_header, result["task_id"])
    assert record["stage"] == "finished"
    assert record["result_json"]["analysis_scope"] == {
        "kind": "function", "paths": ["src/demo.py"],
        "function": {"path": "src/demo.py", "name": "main", "qualified_name": "main"},
    }
    assert record["result_json"]["code_version"] == data(
        client.get(f"/api/projects/{project_id}", headers=auth_header)
    )["last_index_version"]
    assert record["diagram_id"] == result["diagram_id"]
    assert record["can_retry"] is False
    assert client.post(f"/api/tasks/{record['id']}/retry", headers=auth_header).status_code == 409


def test_scope_uses_indexed_functions_only_when_explicitly_identified(client, auth_header):
    project_id = make_project(client, auth_header)
    by_function = analysis(client, auth_header, project_id, mode="sync", prompt="生成 main() 的流程图",
                           parameters={"selectedFunction": "main"})
    by_file = analysis(client, auth_header, project_id, mode="sync", prompt="生成文件的流程图",
                       parameters={"selectedPaths": ["src/demo.py"]})
    by_project = analysis(client, auth_header, project_id, mode="sync", prompt="生成项目流程图")
    function_scope = task(client, auth_header, by_function["task_id"])["result_json"]["analysis_scope"]
    assert function_scope["kind"] == "function" and function_scope["function"]["name"] == "main"
    assert task(client, auth_header, by_file["task_id"])["result_json"]["analysis_scope"] == {
        "kind": "files", "paths": ["src/demo.py"],
    }
    assert task(client, auth_header, by_project["task_id"])["result_json"]["analysis_scope"] == {
        "kind": "project", "paths": ["src/demo.py"],
    }


def test_queued_timeout_never_enters_analysis(client, auth_header, background, monkeypatch):
    project_id = make_project(client, auth_header)
    pool, factory = background
    blocked, called = Event(), Event()
    monkeypatch.setattr(get_settings(), "task_timeout_seconds", 1)
    original = analysis_worker.DiagramService.create_analysis

    def observed(*args, **kwargs):
        called.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(analysis_worker.DiagramService, "create_analysis", observed)
    pool.submit(blocked.wait, 8)
    try:
        started = analysis(client, auth_header, project_id)
        assert started["diagram_id"] is None and started["status"] == "pending"
        assert client.post(f"/api/tasks/{started['task_id']}/retry", headers=auth_header).status_code == 409
        expired = until(client, auth_header, started["task_id"], lambda r: r["stage"] == "timeout")
        assert expired["status"] == "failed"
    finally:
        blocked.set()
    pool.submit(lambda: None).result(timeout=8)
    assert not called.is_set()
    with factory() as db:
        assert db.scalar(select(Diagram).where(Diagram.project_id == project_id)) is None
        assert db.get(AnalysisTask, started["task_id"]).stage == "timeout"
        assert db.get(Project, project_id).status == "ready"



def test_running_analysis_timeout_discards_late_result(background, client, auth_header, monkeypatch):
    from app.agents.orchestrator import AgentOrchestrator

    project_id = make_project(client, auth_header)
    pool, factory = background
    entered, release = Event(), Event()
    monkeypatch.setattr(get_settings(), "task_timeout_seconds", 1)
    original = AgentOrchestrator.run_analysis

    def pause_generation(*args, **kwargs):
        entered.set()
        assert release.wait(8)
        return original(*args, **kwargs)

    monkeypatch.setattr(AgentOrchestrator, "run_analysis", pause_generation)
    started = analysis(client, auth_header, project_id)
    try:
        assert entered.wait(8)
        current = task(client, auth_header, started["task_id"])
        assert (current["status"], current["stage"]) == ("running", "analyzing")
        assert client.post(f"/api/tasks/{current['id']}/retry", headers=auth_header).status_code == 409
        timed_out = until(client, auth_header, current["id"], lambda r: r["stage"] == "timeout")
        assert "线程可能仍在退出" in timed_out["message"]
    finally:
        release.set()
    pool.submit(lambda: None).result(timeout=8)
    with factory() as db:
        assert db.get(AnalysisTask, started["task_id"]).stage == "timeout"
        assert db.scalar(select(Diagram).where(Diagram.project_id == project_id)) is None


def test_saving_is_observable_and_success_survives_worker_return_delay(background, client, auth_header, test_database, monkeypatch):
    import json
    from sqlalchemy import event

    project_id = make_project(client, auth_header)
    pool, factory = background
    saving, allow_write, committed, return_worker = Event(), Event(), Event(), Event()
    deadline_reached = Event()
    monkeypatch.setattr(get_settings(), "task_timeout_seconds", 3)
    original, mark = analysis_worker.DiagramService.create_analysis, common.mark_terminal

    def observe_commit(*args, **kwargs):
        diagram = original(*args, **kwargs)
        committed.set()
        assert return_worker.wait(8)
        return diagram

    def pause_insert(conn, cursor, statement, *args):
        if statement.startswith("INSERT INTO diagrams"):
            saving.set()
            assert allow_write.wait(8)

    def observe_timeout(*args):
        mark(*args)
        deadline_reached.set()

    monkeypatch.setattr(analysis_worker.DiagramService, "create_analysis", observe_commit)
    monkeypatch.setattr(common, "mark_terminal", observe_timeout)
    engine = test_database["engine"]
    event.listen(engine, "before_cursor_execute", pause_insert)
    try:
        started = analysis(client, auth_header, project_id)
        assert saving.wait(8)
        record = task(client, auth_header, started["task_id"])
        assert (record["status"], record["stage"]) == ("running", "saving")
        snapshot = client.get(f"/api/tasks/{record['id']}/events", headers=auth_header)
        assert snapshot.status_code == 200
        assert json.loads(snapshot.text.split("data: ", 1)[1])["stage"] == "saving"
        allow_write.set()
        assert committed.wait(8)
        assert deadline_reached.wait(8)
    finally:
        allow_write.set()
        return_worker.set()
        pool.submit(lambda: None).result(timeout=8)
        event.remove(engine, "before_cursor_execute", pause_insert)

    final = task(client, auth_header, started["task_id"])
    assert (final["status"], final["stage"]) == ("success", "finished")
    with factory() as db:
        assert db.get(Diagram, final["diagram_id"]).project_id == project_id
        assert db.get(AnalysisTask, final["id"]).result_json["diagram_id"] == final["diagram_id"]


def test_writer_waiting_past_deadline_stops_even_before_monitor_gets_lock(background, client, auth_header, test_database, monkeypatch):
    import sqlite3
    from threading import current_thread
    from sqlalchemy import event

    project_id = make_project(client, auth_header)
    pool, factory = background
    at_guard, allow_guard, took_write, watcher_ready, allow_watcher, watcher_done, inserted = (Event() for _ in range(7))
    monkeypatch.setattr(get_settings(), "task_timeout_seconds", 2)
    original = common.mark_terminal

    def mark(task_id, stage, message):
        watcher = current_thread().name.startswith("task-timeout-")
        if watcher:
            watcher_ready.set()
            assert allow_watcher.wait(8)
        original(task_id, stage, message)
        if watcher:
            watcher_done.set()

    def is_guard(statement):
        return statement.startswith("UPDATE projects") and "last_index_version" in statement

    def pause_guard(conn, cursor, statement, *args):
        if is_guard(statement):
            at_guard.set()
            assert allow_guard.wait(8)
        if statement.startswith("INSERT INTO diagrams"):
            inserted.set()

    def observe_write(conn, cursor, statement, *args):
        if is_guard(statement):
            took_write.set()

    monkeypatch.setattr(common, "mark_terminal", mark)
    engine = test_database["engine"]
    event.listen(engine, "before_cursor_execute", pause_guard)
    event.listen(engine, "after_cursor_execute", observe_write)
    connection = sqlite3.connect(test_database["database_path"])
    try:
        started = analysis(client, auth_header, project_id)
        assert at_guard.wait(8)
        connection.execute("BEGIN IMMEDIATE")
        allow_guard.set()
        assert watcher_ready.wait(8)
        assert not took_write.is_set()
        # The budget expires with the external writer held. The publication
        # must end even while the separate watchdog is paused.
        pool.submit(lambda: None).result(timeout=8)
        assert not took_write.is_set()
        assert not inserted.is_set()
        settling = task(client, auth_header, started["task_id"])
        assert settling["status"] == "running" and settling["timeout_pending"]
        connection.rollback()
    finally:
        connection.close()
        allow_guard.set()
        allow_watcher.set()
        if watcher_ready.is_set():
            assert watcher_done.wait(8)
        pool.submit(lambda: None).result(timeout=8)
        event.remove(engine, "before_cursor_execute", pause_guard)
        event.remove(engine, "after_cursor_execute", observe_write)
    final = task(client, auth_header, started["task_id"])
    print(f"diagram: waiting for writer ended without acquiring it, task #{final['id']} {final['status']}/{final['stage']}")
    assert (final["status"], final["stage"], final["timeout_pending"]) == ("failed", "timeout", False)
    with factory() as db:
        assert db.scalar(select(Diagram).where(Diagram.project_id == project_id)) is None


def test_parse_late_write_rolls_back_existing_index(background, client, auth_header, monkeypatch):
    from sqlalchemy import inspect
    from app.models.code_chunk import CodeChunk
    from app.models.dependency import Dependency
    from app.models.source_file import SourceFile
    from app.models.symbol import Symbol
    from app.services import index_service

    project_id = make_project(client, auth_header)
    previous_diagram = analysis(client, auth_header, project_id, mode="sync")["diagram_id"]
    pool, factory = background
    monkeypatch.setattr(get_settings(), "task_timeout_seconds", 2)
    writing, release, watcher_started, watcher_done = (Event() for _ in range(4))
    original, mark = index_service.parse_project, common.mark_terminal

    def rows(db):
        return {
            model.__tablename__: [
                tuple(getattr(row, column.key) for column in inspect(model).columns)
                for row in db.scalars(select(model).where(model.project_id == project_id).order_by(model.id))
            ]
            for model in (SourceFile, Symbol, CodeChunk, Dependency)
        }

    def pause_written(db, pid, path):
        stats = original(db, pid, path)
        assert stats["source_files"] == 1
        writing.set()
        assert release.wait(8)
        return stats

    def observe_timeout(*args):
        from threading import current_thread
        watcher = current_thread().name.startswith("task-timeout-")
        if watcher:
            watcher_started.set()
        mark(*args)
        if watcher:
            watcher_done.set()

    monkeypatch.setattr(index_service, "parse_project", pause_written)
    monkeypatch.setattr(common, "mark_terminal", observe_timeout)
    with factory() as db:
        previous_version = db.get(Project, project_id).last_index_version
        previous_rows = rows(db)

    started = data(client.post(f"/api/projects/{project_id}/parse", headers=auth_header, json={"mode": "async"}))
    try:
        assert started["status"] == "pending"
        assert writing.wait(8)
        record = task(client, auth_header, started["task_id"])
        assert (record["status"], record["stage"]) == ("running", "saving")
        assert watcher_started.wait(8)
    finally:
        release.set()
        pool.submit(lambda: None).result(timeout=8)
        if watcher_started.is_set():
            assert watcher_done.wait(8)
    record = task(client, auth_header, started["task_id"])
    assert (record["status"], record["stage"], record["can_retry"]) == ("failed", "timeout", True)
    with factory() as db:
        project = db.get(Project, project_id)
        assert (project.status, project.active_parse_task_id, project.last_index_version) == ("ready", None, previous_version)
        assert rows(db) == previous_rows
        assert not db.get(Diagram, previous_diagram).is_outdated


def test_retry_is_independent_deduplicated_and_checks_source_at_enqueue_and_start(background, client, auth_header, monkeypatch):
    from app.agents.orchestrator import AgentOrchestrator
    from app.core.exceptions import AppException

    project_id = make_project(client, auth_header)
    previous_diagram = analysis(client, auth_header, project_id, mode="sync")["diagram_id"]
    pool, factory = background
    original_run = AgentOrchestrator.run_analysis
    failed_once = Event()

    def fail_once(*args, **kwargs):
        if not failed_once.is_set():
            failed_once.set()
            raise AppException("受控的分析失败")
        return original_run(*args, **kwargs)

    monkeypatch.setattr(AgentOrchestrator, "run_analysis", fail_once)
    started = analysis(client, auth_header, project_id)
    original = until(client, auth_header, started["task_id"], lambda r: r["status"] == "failed")
    assert original["can_retry"] and original["message"] == "受控的分析失败"

    def retry():
        return client.post(f"/api/tasks/{original['id']}/retry", headers=auth_header)

    successful_retry = data(retry())
    success = until(client, auth_header, successful_retry["id"], lambda r: r["status"] == "success")
    assert success["retry_of"] == original["id"]
    assert success["diagram_id"] != previous_diagram
    assert task(client, auth_header, original["id"])["message"] == original["message"]
    assert data(client.get(f"/api/diagrams/{previous_diagram}", headers=auth_header))["id"] == previous_diagram

    hold = Event()
    pool.submit(hold.wait, 12)
    try:
        with ThreadPoolExecutor(max_workers=2) as callers:
            responses = [request.result(timeout=8) for request in (callers.submit(retry), callers.submit(retry))]
        assert sorted(r.status_code for r in responses) == [200, 409]
        pending = data(next(r for r in responses if r.status_code == 200))
        assert pending["status"] == "pending" and pending["retry_of"] == original["id"]
        refused = task(client, auth_header, original["id"])
        assert not refused["can_retry"] and f"#{pending['id']}" in refused["retry_reason"]

        new_upload = upload(client, auth_header, "replacement")
        data(client.patch(f"/api/projects/{project_id}", headers=auth_header, json={"upload_id": new_upload}))
        refusal = retry()
        assert refusal.status_code == 409 and "原源码版本" in refusal.json()["message"]
    finally:
        hold.set()

    final = until(client, auth_header, pending["id"], lambda r: r["status"] == "failed")
    assert "原源码版本" in final["message"]
    pool.submit(lambda: None).result(timeout=8)
    with factory() as db:
        assert len(db.scalars(select(Diagram).where(Diagram.project_id == project_id)).all()) == 2
        assert db.get(AnalysisTask, original["id"]).message == original["message"]

