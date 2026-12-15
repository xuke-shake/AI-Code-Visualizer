"""Reproduce background-task timeout, interruption, retry and QA model failure.

Starts short-lived uvicorn processes against an isolated SQLite database so the
tests do not disturb normal evaluation data.  The local model server is only
needed for the final retry and is expected to be running on port 11434.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from eval_common import (
    PROJECTS,
    RESULTS,
    wait_task,
    write_json,
    zip_payload,
    normalized_files,
    register_and_login,
    upload_and_parse,
)

REPO = Path(__file__).resolve().parents[3]
BACKEND = REPO / "backend"
WORK = REPO.parent / ".acceptance-work" / f"faults-{int(time.time())}"
DB = WORK / "faults.db"
STORAGE = WORK / "storage"


def iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Server:
    def __init__(self, name: str, port: int, db_url: str, storage_dir: str, env_overrides: dict):
        self.name = name
        self.port = port
        env = os.environ.copy()
        env.update(
            {
                "DATABASE_URL": db_url,
                "STORAGE_DIR": storage_dir,
                "SECRET_KEY": "change-me-in-production",
                "APP_ENV": "dev",
                "LLM_ENABLED": "off",
                "LLM_API_KEY": "",
                **env_overrides,
            }
        )
        self.env = env
        WORK.mkdir(parents=True, exist_ok=True)
        log_path = WORK / f"{name}.log"
        self.log = log_path.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=BACKEND,
            env=env,
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30)
        deadline = time.time() + 40
        while time.time() < deadline:
            try:
                response = self.client.get("/health", timeout=2)
                if response.status_code == 200:
                    return
            except Exception:
                pass
            time.sleep(0.3)
        raise RuntimeError(f"{name} did not become healthy; see {log_path}")

    def stop(self, force: bool = False) -> None:
        try:
            self.client.close()
        except Exception:
            pass
        if self.proc.poll() is None:
            if force or os.name == "nt":
                # The Windows venv launcher starts the real Python process as a
                # child; kill the tree so no server keeps the port or database.
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                    capture_output=True,
                    text=True,
                )
            else:
                self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                    capture_output=True,
                    text=True,
                )
        self.log.close()


def wait_until(client: httpx.Client, headers: dict, task_id: int, predicate, timeout=30):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = client.get(f"/api/tasks/{task_id}", headers=headers, timeout=10).json()["data"]
        if predicate(last):
            return last
        time.sleep(0.25)
    return last


def submit_diagram(client: httpx.Client, headers: dict, project_id: int, prompt: str) -> int:
    response = client.post(
        f"/api/projects/{project_id}/analysis",
        headers=headers,
        json={"prompt": prompt, "diagram_type": "flowchart", "mode": "async"},
        timeout=30,
    )
    payload = response.json()
    if response.status_code != 200 or payload.get("code") != 0:
        raise RuntimeError(f"submit failed: {response.status_code} {response.text[:500]}")
    return payload["data"]["task_id"]


def main() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    STORAGE.mkdir(parents=True, exist_ok=True)
    db_url = "sqlite:///../../.acceptance-work/" + WORK.name + "/faults.db"
    store_dir = "../../.acceptance-work/" + WORK.name + "/storage"
    base_env = os.environ.copy()
    base_env.update({"DATABASE_URL": db_url, "STORAGE_DIR": store_dir})
    migration = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND,
        env=base_env,
        capture_output=True,
        text=True,
    )
    operations = []

    def record(name, passed, detail):
        operations.append({"name": name, "pass": bool(passed), "detail": detail, "at": iso()})
        print(("PASS " if passed else "FAIL ") + name + " | " + str(detail), flush=True)

    record(
        "migration",
        migration.returncode == 0,
        f"exit={migration.returncode}",
    )

    n = t = i = f = m = None
    headers = None
    project_id = None
    unexpected = None
    try:
        n = Server("normal_setup", 8021, db_url, store_dir, {"TASK_TIMEOUT_SECONDS": "600", "TASK_DEMO_DELAY_SECONDS": "0"})
        headers, email = register_and_login(n.client, "faults")
        project = upload_and_parse(n.client, headers, "order_service", f"fault-project-{int(time.time())}")
        project_id = project["id"]
        version = project["version"]
        record("project_setup", bool(project_id and version), f"project={project_id} version={version}")
        n.stop()
        n = None

        # timeout: 3s worker delay vs 1s watchdog
        t = Server("timeout", 8022, db_url, store_dir, {"TASK_TIMEOUT_SECONDS": "1", "TASK_DEMO_DELAY_SECONDS": "3"})
        timeout_task_id = submit_diagram(t.client, headers, project_id, "超时场景验证")
        timeout_task = wait_until(t.client, headers, timeout_task_id, lambda task: task.get("status") not in {"pending", "running"}, timeout=15)
        record(
            "timeout",
            timeout_task and timeout_task.get("status") == "failed" and (timeout_task.get("stage") == "timeout"),
            f"task={timeout_task_id} status={timeout_task.get('status')} stage={timeout_task.get('stage')} message={timeout_task.get('message')}",
        )
        t.stop()
        t = None

        # interruption: leave a pending task in the database, kill the process, restart
        i = Server("interrupt", 8023, db_url, store_dir, {"TASK_TIMEOUT_SECONDS": "60", "TASK_DEMO_DELAY_SECONDS": "10"})
        interrupt_task_id = submit_diagram(i.client, headers, project_id, "中断场景验证")
        interrupt_before = wait_until(i.client, headers, interrupt_task_id, lambda task: task.get("status") in {"pending", "running"}, timeout=5)
        record(
            "interrupt_task_started",
            interrupt_before and interrupt_before.get("status") in {"pending", "running"},
            f"task={interrupt_task_id} status_before_kill={interrupt_before.get('status')}",
        )
        i.stop(force=True)
        i = None
        time.sleep(1)

        f = Server(
            "normal_retry",
            8024,
            db_url,
            store_dir,
            {
                "TASK_TIMEOUT_SECONDS": "600",
                "TASK_DEMO_DELAY_SECONDS": "0",
                "LLM_ENABLED": "model",
                "LLM_API_KEY": "local-eval",
                "LLM_BASE_URL": "http://127.0.0.1:11434/v1",
                "LLM_MODEL": "qwen2.5-coder-3b-instruct",
            },
        )
        interrupted = f.client.get(f"/api/tasks/{interrupt_task_id}", headers=headers, timeout=10).json()["data"]
        record(
            "interruption_after_restart",
            interrupted.get("status") == "failed" and interrupted.get("stage") == "interrupted",
            f"task={interrupt_task_id} status={interrupted.get('status')} stage={interrupted.get('stage')} message={interrupted.get('message')}",
        )
        tasks_after_restart = f.client.get("/api/tasks", headers=headers, params={"project_id": project_id}, timeout=10).json()["data"]
        record(
            "task_refresh_persistence",
            {timeout_task_id, interrupt_task_id} <= {item["id"] for item in tasks_after_restart.get("items", [])},
            f"listed={[item['id'] for item in tasks_after_restart.get('items', [])]}",
        )
        retry_response = f.client.post(f"/api/tasks/{timeout_task_id}/retry", headers=headers, timeout=30)
        retry_payload = retry_response.json()
        retry_ok = retry_response.status_code == 200 and retry_payload.get("code") == 0
        retry_id = retry_payload.get("data", {}).get("id") if retry_ok else None
        retry_after = wait_task(f.client, headers, retry_id, timeout=180) if retry_id else None
        original_after = f.client.get(f"/api/tasks/{timeout_task_id}", headers=headers, timeout=10).json()["data"]
        record(
            "retry",
            bool(retry_ok and retry_after and retry_after.get("status") == "success" and retry_after.get("retry_of") == timeout_task_id and original_after.get("status") == "failed"),
            f"original={timeout_task_id} status={original_after.get('status')} retry={retry_id} retry_status={retry_after.get('status') if retry_after else None} retry_of={retry_after.get('retry_of') if retry_after else None}",
        )
        # make sure the retry is finished before starting another server
        f.stop()
        f = None

        # model failure: valid index, unreachable model endpoint
        m = Server(
            "bad_model",
            8025,
            db_url,
            store_dir,
            {
                "TASK_TIMEOUT_SECONDS": "600",
                "TASK_DEMO_DELAY_SECONDS": "0",
                "LLM_ENABLED": "model",
                "LLM_API_KEY": "x",
                "LLM_BASE_URL": "http://127.0.0.1:9/v1",
                "LLM_MODEL": "unreachable",
            },
        )
        qa = m.client.post(
            f"/api/projects/{project_id}/questions",
            headers=headers,
            json={"question": "优惠券已过期时，优惠券状态检查返回哪个字符串？"},
            timeout=120,
        )
        qa_data = qa.json().get("data", {})
        record(
            "qa_model_failure",
            qa.status_code == 200 and qa_data.get("status") == "failed" and bool(qa_data.get("reason")),
            f"http={qa.status_code} status={qa_data.get('status')} reason={qa_data.get('reason')}",
        )
        m.stop()
        m = None

    except Exception as exc:  # keep the partial evidence and make the failure visible
        import traceback

        unexpected = f"{type(exc).__name__}: {exc}"
        operations.append(
            {
                "name": "unexpected_error",
                "pass": False,
                "detail": unexpected,
                "traceback": traceback.format_exc()[-3000:],
                "at": iso(),
            }
        )
        print(f"FAIL unexpected_error | {unexpected}", flush=True)
    finally:
        for server in (n, t, i, f, m):
            if server is not None:
                server.stop()

    result = {
        "schema": "ai-code-visualizer/new-feature-evaluation/fault-check/v1",
        "finished_at": iso(),
        "database": str(DB),
        "operations": operations,
        "passed": sum(1 for item in operations if item["pass"]),
        "failed": sum(1 for item in operations if not item["pass"]),
        "unexpected_error": unexpected,
    }
    write_json(RESULTS / "checks" / "faults.json", result)
    print(f"[faults] passed={result['passed']} failed={result['failed']}")
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
