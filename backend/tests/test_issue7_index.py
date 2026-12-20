"""Issue #7 的上传、任务详情与已提交索引契约。"""
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Event, local

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.parsing as parsing
from app.core.config import get_settings
from app.core.database import get_db
from app.main import create_app
from app.models.code_chunk import CodeChunk
from app.models.dependency import Dependency
from app.models.project import Project
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from app.parsing import control_flow_analyzer
from app.services import index_service
from test_final_index_contract import create, inventory_snapshot, overwrite, run_task
from test_r02_finalization_races import _finish, _start


ORDERS = "def fee(x): return x\n\ndef bill(x): return fee(x)\n"
LEADING_ZERO = ORDERS.replace("return x", "return 01", 1)
BROKEN = "def broken(:\n"


def committed_index(db, project):
    files, symbols, chunks = inventory_snapshot(db, project)
    deps = [
        (row.id, row.source_symbol_id, row.target_symbol_id, row.source_file_id,
         row.target_file_id, row.relation_type, row.evidence, getattr(row, "call_sites", None))
        for row in db.query(Dependency).filter_by(project_id=project).order_by(Dependency.id)
    ]
    flows = [
        (row.relative_path, row.control_flow, row.control_flow_error)
        for row in db.query(SourceFile).filter_by(project_id=project).order_by(SourceFile.id)
    ]
    return db.get(Project, project).last_index_version, files, symbols, chunks, deps, flows


def check_orders(db, project, result, *, file_count=1):
    assert result["index_version"] == db.get(Project, project).last_index_version
    expected = {
        "source_files": file_count, "python_files": file_count,
        "symbols": 2 + (file_count - 1), "chunks": 3 + 2 * (file_count - 1),
        "dependencies": 1, "call_sites": 1,
    }
    assert {key: result[key] for key in expected} == expected
    source = db.query(SourceFile).filter_by(project_id=project, relative_path="orders.py").one()
    edge = db.query(Dependency).filter_by(project_id=project, relation_type="calls").one()
    assert db.get(Symbol, edge.source_symbol_id).qualified_name == "bill"
    assert db.get(Symbol, edge.target_symbol_id).qualified_name == "fee"
    version = sha256(ORDERS.encode()).hexdigest()
    assert source.file_hash == source.control_flow["version"] == edge.call_sites[0]["version"] == version
    assert [site["source"] for site in edge.call_sites] == ["fee(x)"]
    assert source.control_flow_error is None
    assert {node["function"] for node in source.control_flow["nodes"]} >= {"bill", "fee"}


@pytest.mark.parametrize("operation", ["parse", "sync"])
@pytest.mark.parametrize(
    "fault,reason,stage",
    [
        ("leading_zero", "leading zeros in decimal integer literals", "syntax"),
        ("broken", "invalid syntax", "syntax"),
        ("cfg", "issue7 injected CFG failure", "control_flow"),
        ("calls", "issue7 injected call extraction failure", "calls"),
    ],
)
def test_issue7_file_failures_keep_the_committed_index(
    client, auth_header, test_database, monkeypatch, operation, fault, reason, stage,
):
    project, upload = create(client, auth_header, {
        "orders.py": ORDERS, "healthy.py": "def old_healthy(): return 1\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        before = committed_index(db, project)
        assert before[0] and before[4] and all(flow for _, flow, _ in before[5])

    new_orders = {"leading_zero": LEADING_ZERO, "broken": BROKEN}.get(fault, ORDERS + "# changed\n")
    overwrite(test_database, upload, {
        "orders.py": new_orders, "healthy.py": "def new_healthy(): return 2\n",
    })
    if fault in {"cfg", "calls"}:
        module = control_flow_analyzer if fault == "cfg" else parsing
        attribute = "build_cfg" if fault == "cfg" else "extract_calls"
        original = getattr(module, attribute)
        orders_arg = 0 if fault == "cfg" else 3

        def fail_orders(*args, **kwargs):
            if args[orders_arg] == new_orders:
                raise RuntimeError(reason)
            return original(*args, **kwargs)

        monkeypatch.setattr(module, attribute, fail_orders)
        if fault == "calls" and hasattr(index_service, "extract_calls"):
            monkeypatch.setattr(index_service, "extract_calls", fail_orders)

    task = run_task(client, auth_header, project, operation)
    assert task["status"] == "failed", task
    assert task["progress"] == 100
    failure = task["result_json"]
    assert failure["retained_old_index"] is True
    diagnostic = next(
        item for item in failure["diagnostics"] if item["relative_path"] == "orders.py"
    )
    assert reason in diagnostic["message"], diagnostic
    assert diagnostic["stage"] == stage
    assert diagnostic["file_hash"] == sha256(new_orders.encode()).hexdigest()
    if stage == "syntax":
        assert diagnostic["line"] == 1 and diagnostic["column"] > 0
    assert failure["retained_index_version"] == before[0]
    with test_database["session_factory"]() as db:
        assert committed_index(db, project) == before


def test_issue7_first_syntax_failure_commits_no_partial_index(client, auth_header, test_database):
    project, _ = create(client, auth_header, {"orders.py": BROKEN, "healthy.py": ORDERS})
    task = run_task(client, auth_header, project)
    assert task["status"] == "failed"
    result = task["result_json"]
    assert result["retained_old_index"] is False
    diagnostic = next(item for item in result["diagnostics"] if item["relative_path"] == "orders.py")
    assert diagnostic["line"] == 1 and diagnostic["column"] > 0
    assert "invalid syntax" in diagnostic["message"]
    assert result["retained_index_version"] is None
    with test_database["session_factory"]() as db:
        assert committed_index(db, project) == (None, [], [], [], [], [])


@pytest.mark.parametrize("operation", ["parse", "sync"])
def test_issue7_empty_source_clears_data_and_recovery_is_idempotent(
    client, auth_header, test_database, operation,
):
    project, upload = create(client, auth_header, {"orders.py": ORDERS})
    assert run_task(client, auth_header, project)["status"] == "success"
    overwrite(test_database, upload, {"orders.py": b""})
    emptied = run_task(client, auth_header, project, "sync")
    assert emptied["status"] == "success", emptied
    with test_database["session_factory"]() as db:
        empty_version, files, symbols, chunks, calls, flows = committed_index(db, project)
        assert not symbols and not chunks and not calls
        assert files[0][2:] == (sha256(b"").hexdigest(), "empty")
        assert flows == [("orders.py", None, None)]
        assert emptied["result_json"]["index_version"] == empty_version
    unchanged = run_task(client, auth_header, project, "sync")
    assert unchanged["status"] == "success" and unchanged["result_json"]["index_version"] == empty_version
    overwrite(test_database, upload, {"orders.py": ORDERS})
    first = run_task(client, auth_header, project, operation)
    assert first["status"] == "success", first
    with test_database["session_factory"]() as db:
        check_orders(db, project, first["result_json"])
        assert first["result_json"]["index_version"] != empty_version
        recovered = committed_index(db, project)
    repeat = run_task(client, auth_header, project, operation)
    assert repeat["status"] == "success", repeat
    with test_database["session_factory"]() as db:
        check_orders(db, project, repeat["result_json"])
        assert committed_index(db, project) == recovered


@pytest.mark.parametrize("operation", ["parse", "sync"])
def test_issue7_retry_accepts_same_content_after_a_failed_attempt(
    client, auth_header, test_database, operation,
):
    project, upload = create(client, auth_header, {"orders.py": ORDERS})
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        before = committed_index(db, project)
    overwrite(test_database, upload, {"orders.py": BROKEN})
    assert run_task(client, auth_header, project, operation)["status"] == "failed"
    overwrite(test_database, upload, {"orders.py": ORDERS})
    for _ in range(2):
        task = run_task(client, auth_header, project, operation)
        assert task["status"] == "success", task
    with test_database["session_factory"]() as db:
        assert db.get(Project, project).status == "ready"
        assert committed_index(db, project) == before
        check_orders(db, project, task["result_json"])


@pytest.mark.parametrize("new_operation", ["parse", "sync"])
def test_issue7_delayed_parse_cannot_take_over_a_newer_success(
    client, auth_header, test_database, monkeypatch, new_operation,
):
    project, _ = create(client, auth_header, {"orders.py": ORDERS})
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        before = committed_index(db, project)
    waiting, resume = Event(), Event()
    delayed = local()
    real_parse = index_service.IndexService.parse_full
    real_cfg = control_flow_analyzer.build_cfg

    def pause_old_parse(self, instance, task):
        if not waiting.is_set():
            waiting.set()
            assert resume.wait(10), "较新的任务未完成"
            delayed.active = True
        return real_parse(self, instance, task)

    def cfg(code):
        if getattr(delayed, "active", False):
            raise RuntimeError("delayed task CFG failure")
        return real_cfg(code)

    monkeypatch.setattr(index_service.IndexService, "parse_full", pause_old_parse)
    monkeypatch.setattr(control_flow_analyzer, "build_cfg", cfg)
    old = _start(lambda: run_task(client, auth_header, project))
    try:
        assert waiting.wait(10)
        assert run_task(client, auth_header, project, new_operation)["status"] == "success"
    finally:
        resume.set()
        old_task = _finish(old)
    assert old_task["status"] == "failed"
    with test_database["session_factory"]() as db:
        assert db.get(Project, project).status == "ready"
        assert committed_index(db, project) == before


@pytest.mark.parametrize("sync_first", [True, False])
def test_issue7_old_index_upgrades_with_an_unchanged_zip(tmp_path, monkeypatch, sync_first):
    backend = Path(__file__).resolve().parents[1]
    database = tmp_path / "legacy.sqlite3"
    db_url = f"sqlite:///{database.as_posix()}"
    storage = tmp_path / "storage"
    monkeypatch.setattr(get_settings(), "storage_dir", str(storage))

    def migrate(target, operation='upgrade'):
        run = subprocess.run(
            [sys.executable, "-m", "alembic", operation, target], cwd=backend, capture_output=True,
            env={**os.environ, "DATABASE_URL": db_url, "STORAGE_DIR": str(storage)},
        )
        assert run.returncode == 0, run.stderr.decode("utf-8", errors="replace")

    migrate("head")
    engine = create_engine(db_url)
    sessions = sessionmaker(bind=engine, autoflush=False)

    def get_test_db():
        with sessions() as db:
            yield db

    legacy_app = create_app()
    legacy_app.dependency_overrides[get_db] = get_test_db
    try:
        with TestClient(legacy_app) as client:
            user = client.post("/api/auth/register", json={
                "email": "issue7@example.com", "password": "password123", "nickname": "Reviewer",
            })
            assert user.status_code == 200, user.text
            headers = {"Authorization": "Bearer " + user.json()["data"]["access_token"]}
            project, upload = create(client, headers, {"orders.py": ORDERS})
            # Current ORM creates the owner/project before the isolated fixture is downgraded.
            migrate("20261011_0003", "downgrade")
            file_hash = sha256(ORDERS.encode()).hexdigest()
            inventory_hash = sha256(json.dumps(
                [["orders.py", file_hash]], separators=(",", ":"),
            ).encode()).hexdigest()[:32]
            legacy_revision = f"upload:{upload}:v3:{inventory_hash}"
            with sqlite3.connect(database) as old:
                old.execute(
                    "UPDATE projects SET status='ready', file_count=1, last_index_version=? WHERE id=?",
                    (legacy_revision, project),
                )
                file_id = old.execute(
                    "INSERT INTO source_files(project_id, relative_path, language, file_hash, size_bytes,"
                    " line_count, parse_status, created_at, updated_at)"
                    " VALUES (?, 'orders.py', 'python', ?, ?, 3, 'parsed', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
                    (project, file_hash, len(ORDERS)),
                ).lastrowid
                for line, name in ((1, "fee"), (3, "bill")):
                    old.execute(
                        "INSERT INTO symbols(project_id, file_id, name, kind, qualified_name, start_line, end_line)"
                        " VALUES (?, ?, ?, 'function', ?, ?, ?)", (project, file_id, name, name, line, line),
                    )
                for kind, name, start, end in (("module", None, 1, 3), ("function", "fee", 1, 1),
                                                ("function", "bill", 3, 3)):
                    content = "\n".join(ORDERS.splitlines()[start - 1:end])
                    old.execute(
                        "INSERT INTO code_chunks(project_id, file_id, chunk_type, symbol_name, start_line,"
                        " end_line, content, content_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (project, file_id, kind, name, start, end, content, sha256(content.encode()).hexdigest()),
                    )
            migrate("head")
            with sessions() as db:
                before = committed_index(db, project)
                assert before[0] == legacy_revision
                assert len(before[2]) == 2 and len(before[3]) == 3
                assert not before[4] and before[5] == [("orders.py", None, None)]
            if sync_first:
                sync_task = run_task(client, headers, project, "sync")
                assert sync_task["status"] == "failed", sync_task
                assert "全量解析" in sync_task["message"]
                with sessions() as db:
                    assert committed_index(db, project) == before
            task = run_task(client, headers, project)
            assert task["status"] == "success", task
            with sessions() as db:
                after = committed_index(db, project)
                assert after[0] != legacy_revision
                assert task["result_json"]["unchanged"] is False
                assert task["result_json"]["dependencies"] == len(after[4]) == 1
                check_orders(db, project, task["result_json"])
            for operation in ("parse", "sync"):
                task = run_task(client, headers, project, operation)
                assert task["status"] == "success", task
                with sessions() as db:
                    assert committed_index(db, project) == after
                    check_orders(db, project, task["result_json"])
    finally:
        engine.dispose()
