
"""Restart and migration acceptance tests using a real HTTP server and temporary SQLite."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from time import monotonic, sleep

import httpx

from test_issue11_tasks import analysis, data, make_project, task, until

BACKEND = Path(__file__).resolve().parents[1]
SERVER = """
from pathlib import Path
from threading import Event
import os
import sys
import uvicorn
from app.services import index_service

gate = Path(os.environ["ISSUE11_TEST_GATE"])
original = index_service.parse_project

def pause_after_index_writes(db, project_id, zip_path):
    stats = original(db, project_id, zip_path)
    if gate.joinpath("armed").exists():
        gate.joinpath("inside-parse").touch()
        Event().wait(60)
    return stats

if os.environ["ISSUE11_TEST_PAUSE"] == "1":
    index_service.parse_project = pause_after_index_writes
uvicorn.run("app.main:app", host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
"""


def isolated_settings(tmp_path):
    database = tmp_path / "state.sqlite3"
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{database.as_posix()}",
        "STORAGE_DIR": str(tmp_path / "storage"),
        "SECRET_KEY": "test-secret",
        "LLM_ENABLED": "off",
        "TASK_TIMEOUT_SECONDS": "30",
        "TASK_DEMO_DELAY_SECONDS": "0",
        "ISSUE11_TEST_GATE": str(tmp_path),
        "PYTHONUTF8": "1",
    }
    return database, env


def upgrade(env, revision):
    process = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", revision], cwd=BACKEND, env=env,
        capture_output=True, text=True, timeout=45,
    )
    assert process.returncode == 0, process.stdout + process.stderr


@contextmanager
def serve(tmp_path, env, *, pause=False):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    child_env = {**env, "ISSUE11_TEST_PAUSE": "1" if pause else "0"}
    with (tmp_path / ("paused.log" if pause else "server.log")).open("w+", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-u", "-c", SERVER, str(port)], cwd=BACKEND, env=child_env,
            stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10, trust_env=False) as client:
                end = monotonic() + 25
                while monotonic() < end and process.poll() is None:
                    try:
                        if client.get("/health").status_code == 200:
                            break
                    except httpx.TransportError:
                        sleep(0.1)
                else:
                    log.seek(0)
                    raise AssertionError(log.read())
                yield client, process
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=15)


def test_restart_during_real_index_writes_recovers_and_retries(tmp_path):
    database, env = isolated_settings(tmp_path)
    upgrade(env, "head")
    with serve(tmp_path, env, pause=True) as (client, process):
        token = data(client.post("/api/auth/register", json={
            "email": "restart@example.com", "password": "password123", "nickname": "Restart",
        }))["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        project = make_project(client, headers)
        prior = data(client.get(f"/api/projects/{project}", headers=headers))["last_index_version"]
        diagram_id = analysis(client, headers, project, mode="sync")["diagram_id"]

        (tmp_path / "armed").touch()
        started = data(client.post(f"/api/projects/{project}/parse", headers=headers, json={"mode": "async"}))
        task_id = started["task_id"]
        end = monotonic() + 12
        while not (tmp_path / "inside-parse").exists() and monotonic() < end:
            sleep(0.025)
        assert (tmp_path / "inside-parse").exists()
        assert task(client, headers, task_id)["stage"] == "saving"
        assert data(client.get(f"/api/projects/{project}", headers=headers))["status"] == "parsing"
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT active_parse_task_id FROM projects WHERE id=?", (project,)).fetchone() == (task_id,)
            before = db.execute("SELECT id, relative_path, file_hash FROM source_files WHERE project_id=?", (project,)).fetchall()
        process.kill()
        assert process.wait(timeout=15) != 0

    with serve(tmp_path, env) as (client, _):
        interrupted = task(client, headers, task_id)
        assert (interrupted["status"], interrupted["stage"], interrupted["can_retry"]) == ("failed", "interrupted", True)
        recovered = data(client.get(f"/api/projects/{project}", headers=headers))
        assert (recovered["status"], recovered["last_index_version"]) == ("ready", prior)
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT active_parse_task_id FROM projects WHERE id=?", (project,)).fetchone() == (None,)
            assert db.execute("SELECT id, relative_path, file_hash FROM source_files WHERE project_id=?", (project,)).fetchall() == before

        retry = data(client.post(f"/api/tasks/{task_id}/retry", headers=headers))
        assert retry["id"] != task_id and retry["retry_of"] == task_id
        complete = until(client, headers, retry["id"], lambda r: r["status"] == "success")
        assert complete["stage"] == "finished" and complete["result_json"]["source_files"] == 1
        assert complete["result_json"]["code_version"] == prior
        assert task(client, headers, task_id)["message"] == interrupted["message"]
        assert data(client.get(f"/api/diagrams/{diagram_id}", headers=headers))["is_outdated"] is False
        assert analysis(client, headers, project, mode="sync")["diagram_id"] != diagram_id


def test_upgrade_0008_restores_old_stages_and_preserves_history(tmp_path):
    from app.core.security import create_access_token

    database, env = isolated_settings(tmp_path)
    upgrade(env, "20261206_0008")
    indexed = "upload:12:v3:" + "a" * 32
    with sqlite3.connect(database) as db:
        db.execute(
            "INSERT INTO users(id,email,password_hash,role,status,created_at) "
            "VALUES(1,'history@example.com','unused','user','normal',CURRENT_TIMESTAMP)"
        )
        db.execute(
            "INSERT INTO projects (id, owner_id, name, source_type, status, file_count, created_at, updated_at) "
            "VALUES (1, 1, '历史解析', 'zip', 'parsing', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        db.execute(
            "INSERT INTO diagrams (id,project_id,creator_id,title,diagram_type,mermaid_code,node_mapping_json,"
            "version,is_outdated,created_at) VALUES(7,1,1,'历史图','flowchart','flowchart TD',?,1,0,CURRENT_TIMESTAMP)",
            (json.dumps({"first": {"code_version": indexed, "file_path": "main.py"}}),),
        )
        db.executemany(
            "INSERT INTO analysis_tasks(id,project_id,user_id,task_type,status,stage,progress,message,result_json,created_at) "
            "VALUES(?,1,1,?,?,?,?,?,?,CURRENT_TIMESTAMP)",
            [
                (1, "diagram", "success", "queued", 100, "旧图成功", '{"diagram_id":7}'),
                (2, "parse", "failed", "queued", 100, "旧解析失败", None),
                (3, "diagram", "failed", "timeout", 100, "旧超时原因", None),
                (4, "parse", "running", "parsing", 10, "旧解析运行中", None),
            ],
        )
        db.execute("UPDATE analysis_tasks SET request_json=? WHERE id=3",
                   (json.dumps({"prompt": "旧请求", "mode": "async"}),))
    upgrade(env, "head")
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == ("20261215_0011",)
        assert db.execute("SELECT stage FROM analysis_tasks ORDER BY id").fetchall() == [
            ("finished",), ("failed",), ("timeout",), ("parsing",),
        ]
        assert db.execute("SELECT result_json,source_json FROM analysis_tasks WHERE id=1").fetchone() == ('{"diagram_id":7}', None)
    with serve(tmp_path, env) as (client, _):
        headers = {"Authorization": f"Bearer {create_access_token(str(1))}"}
        successful = task(client, headers, 1)
        assert successful["result_json"] == {"diagram_id": 7, "code_version": indexed}
        assert data(client.get("/api/diagrams/7", headers=headers))["title"] == "历史图"
        assert task(client, headers, 4)["stage"] == "interrupted"
        assert data(client.get("/api/projects/1", headers=headers))["status"] == "failed"
        failed = task(client, headers, 2)
        assert failed["result_json"] is None and not failed["can_retry"]
        assert "重新解析" in failed["retry_reason"]
        unknown_source = task(client, headers, 3)
        assert unknown_source["stage"] == "timeout" and not unknown_source["can_retry"]
        assert "原源码来源未记录" in unknown_source["retry_reason"]
        refusal = client.post("/api/tasks/2/retry", headers=headers)
        assert refusal.status_code == 409 and "原始请求未记录" in refusal.json()["message"]
