"""Shared helpers for the issue #10 local evaluation scripts."""

from __future__ import annotations

import io
import json
import os
import secrets
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
PROJECTS = ROOT / "projects"
FIXTURES = ROOT / "fixtures"
RESULTS = ROOT / "results"

BACKEND_URL = os.environ.get("EVAL_BACKEND_URL", "http://127.0.0.1:8000")
LLM_BASE_URL = os.environ.get("EVAL_LLM_BASE_URL", "http://127.0.0.1:11434/v1")
LLM_API_KEY = os.environ.get("EVAL_LLM_API_KEY", "local-eval")
LLM_MODEL = os.environ.get("EVAL_LLM_MODEL", "qwen2.5-coder-3b-instruct")
LLM_TEMPERATURE = float(os.environ.get("EVAL_LLM_TEMPERATURE", "0.1"))


class EvalError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_manifest() -> dict:
    return read_json(FIXTURES / "project_manifest.json")


def normalized_files(project: str) -> dict[str, str]:
    files: dict[str, str] = {}
    root = PROJECTS / project
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        files[path.relative_to(root).as_posix()] = text
    return files


def zip_payload(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8"))
    return buffer.getvalue()


def project_zip(project: str) -> bytes:
    return zip_payload(normalized_files(project))


def function_source(project: str, file: str, function: str) -> tuple[str, int, int]:
    manifest = load_manifest()["projects"][project]
    start, end = manifest["function_ranges"][f"{file}::{function}"]
    lines = normalized_files(project)[file].splitlines()
    return "\n".join(lines[start - 1 : end]), start, end


def project_source_block(project: str) -> str:
    chunks = []
    for name, text in normalized_files(project).items():
        chunks.append(f"--- 文件：{name} ---\n{text}")
    return "\n\n".join(chunks)


def _json_response(response: httpx.Response, action: str) -> dict:
    try:
        payload = response.json()
    except ValueError as exc:
        raise EvalError(f"{action}: HTTP {response.status_code} 非 JSON 响应: {response.text[:500]}") from exc
    if response.status_code >= 400 or payload.get("code") not in (0, None):
        raise EvalError(f"{action}: HTTP {response.status_code} {payload}")
    return payload


def _unique_email(tag: str) -> str:
    return f"eval-{tag}-{int(time.time())}-{secrets.token_hex(3)}@example.com"


def register_and_login(client: httpx.Client, tag: str) -> tuple[dict[str, str], str]:
    email = _unique_email(tag)
    password = "eval-pass-123"
    response = client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "nickname": f"Eval {tag}"},
        timeout=60,
    )
    if response.status_code != 200:
        raise EvalError(f"注册评测用户失败: HTTP {response.status_code} {response.text[:500]}")
    payload = response.json()
    token = payload["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}, email


def upload_and_parse(client: httpx.Client, headers: dict[str, str], project: str, name: str) -> dict:
    data = project_zip(project)
    response = client.post(
        "/api/uploads",
        headers=headers,
        files={"file": (f"{name}.zip", data, "application/zip")},
        timeout=120,
    )
    upload = _json_response(response, f"上传 {project}")
    upload_id = upload["data"]["upload_id"]
    response = client.post(
        "/api/projects",
        headers=headers,
        json={"name": name, "source_type": "zip", "upload_id": upload_id},
        timeout=60,
    )
    created = _json_response(response, f"创建项目 {project}")
    project_id = created["data"]["project"]["id"]
    parse_start = client.post(
        f"/api/projects/{project_id}/parse",
        headers=headers,
        json={"mode": "sync"},
        timeout=300,
    )
    parse = _json_response(parse_start, f"解析 {project}")
    task_id = parse["data"]["task_id"]
    task = wait_task(client, headers, task_id)
    if task["status"] != "success":
        raise EvalError(f"解析 {project} 失败: {task}")
    functions_response = client.get(f"/api/projects/{project_id}/functions", headers=headers, timeout=60)
    functions = _json_response(functions_response, f"函数列表 {project}")["data"]
    version = functions[0]["version"] if functions else None
    return {
        "id": project_id,
        "name": name,
        "upload_id": upload_id,
        "task_id": task_id,
        "version": version,
        "functions": functions,
    }


def wait_task(
    client: httpx.Client,
    headers: dict[str, str],
    task_id: int,
    timeout: float = 300,
    interval: float = 0.5,
) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            response = client.get(f"/api/tasks/{task_id}", headers=headers, timeout=30)
        except httpx.TransportError:
            # Polling survives a transient keep-alive reset while the worker is
            # generating a diagram; the task record remains the source of truth.
            time.sleep(interval)
            continue
        payload = _json_response(response, f"查询任务 {task_id}")
        last = payload["data"]
        if last["status"] in {"success", "failed", "interrupted"}:
            return last
        time.sleep(interval)
    raise EvalError(f"任务 {task_id} 在 {timeout}s 内未结束: {last}")


def ask_question(
    client: httpx.Client,
    headers: dict[str, str],
    project_id: int,
    question: str,
) -> tuple[dict, dict, dict]:
    """Return (record, raw response, restored record)."""
    response = client.post(
        f"/api/projects/{project_id}/questions",
        headers=headers,
        json={"question": question},
        timeout=600,
    )
    raw = response.json()
    payload = _json_response(response, f"问答 {project_id}: {question[:30]}")
    record = payload["data"]
    restored_response = client.get(f"/api/questions/{record['id']}", headers=headers, timeout=30)
    restored = _json_response(restored_response, f"恢复问答 {record['id']}")["data"]
    return record, raw, restored


def scenario_api(client: httpx.Client, headers: dict[str, str], project_id: int) -> dict:
    base = f"/api/projects/{project_id}/scenarios"
    return {
        "list": lambda function_id: _json_response(
            client.get(base, headers=headers, params={"function_id": function_id}, timeout=60),
            f"场景列表 {project_id}",
        )["data"],
        "generate": lambda function_id, version, mode: _json_response(
            client.post(
                base + "/generate",
                headers=headers,
                json={"function_id": function_id, "version": version, "mode": mode},
                timeout=600,
            ),
            f"生成场景 {project_id}/{function_id}/{mode}",
        ),
    }


def llm_chat(messages: list[dict[str, str]], max_tokens: int = 4000) -> tuple[dict, dict]:
    """Call the local OpenAI-compatible model and return (request, raw response)."""
    request = {
        "model": LLM_MODEL,
        "messages": messages,
        "temperature": LLM_TEMPERATURE,
        "max_tokens": max_tokens,
    }
    response = httpx.post(
        LLM_BASE_URL.rstrip("/") + "/chat/completions",
        headers={"Authorization": f"Bearer {LLM_API_KEY}", "Content-Type": "application/json"},
        json=request,
        timeout=600,
    )
    if response.status_code >= 400:
        raise EvalError(f"本地模型调用失败: HTTP {response.status_code} {response.text[:1000]}")
    return request, response.json()


def llm_model_info() -> dict:
    response = httpx.get(
        LLM_BASE_URL.rstrip("/") + "/models",
        headers={"Authorization": f"Bearer {LLM_API_KEY}"},
        timeout=30,
    )
    return {
        "base_url": LLM_BASE_URL,
        "model": LLM_MODEL,
        "models_endpoint": response.json() if response.status_code < 400 else response.text,
    }


def environment_meta() -> dict:
    return {
        "started_at": now_iso(),
        "backend_url": BACKEND_URL,
        "llm": llm_model_info(),
        "llm_temperature": LLM_TEMPERATURE,
    }
