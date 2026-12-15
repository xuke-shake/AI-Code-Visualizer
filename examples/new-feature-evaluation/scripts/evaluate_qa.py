"""Collect system QA outputs and plain-prompt QA responses against the fixed questions."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx

from eval_common import (
    BACKEND_URL,
    FIXTURES,
    PROJECTS,
    RESULTS,
    EvalError,
    ask_question,
    environment_meta,
    llm_chat,
    normalized_files,
    project_source_block,
    read_json,
    register_and_login,
    upload_and_parse,
    write_json,
)

PLAIN_SYSTEM_PROMPT = (
    "你是代码问答助手。请只依据给出的 Python 项目源码回答问题。"
    "如果源码中没有足够证据，请明确说明证据不足，不要推测或编造代码之外的数据。"
    "回答简洁，并指出依据所在的文件和函数。"
)


def main() -> None:
    reference = read_json(FIXTURES / "qa_reference.json")
    questions = reference["questions"]
    started = environment_meta()
    out_dir = RESULTS / "qa"
    out_dir.mkdir(parents=True, exist_ok=True)

    with httpx.Client(base_url=BACKEND_URL, timeout=120) as client:
        headers, email = register_and_login(client, "qa")
        projects = {}
        for project in ("order_service", "library_service"):
            print(f"[qa] creating project {project}", flush=True)
            projects[project] = upload_and_parse(
                client, headers, project, f"eval-qa-{project}-{int(__import__('time').time())}"
            )

        system_rows = []
        plain_rows = []
        for index, item in enumerate(questions, 1):
            project = item["project"]
            project_id = projects[project]["id"]
            print(f"[qa] {index:02d}/{len(questions)} {item['id']} system", flush=True)
            system_error = None
            try:
                record, raw, restored = ask_question(client, headers, project_id, item["question"])
            except Exception as exc:  # keep collecting the other questions for the report
                record, raw, restored = None, None, None
                system_error = str(exc)
            system_rows.append(
                {
                    "id": item["id"],
                    "project": project,
                    "question": item["question"],
                    "record": record,
                    "raw_response": raw,
                    "restored": restored,
                    "error": system_error,
                }
            )

            print(f"[qa] {index:02d}/{len(questions)} {item['id']} plain-prompt", flush=True)
            messages = [
                {"role": "system", "content": PLAIN_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"问题：{item['question']}\n\n"
                        f"下面是项目 {project} 的完整源码，请据此回答：\n"
                        f"{project_source_block(project)}"
                    ),
                },
            ]
            plain_error = None
            request = response = None
            try:
                request, response = llm_chat(messages, max_tokens=4000)
            except Exception as exc:
                request = messages
                plain_error = str(exc)
            plain_rows.append(
                {
                    "id": item["id"],
                    "project": project,
                    "question": item["question"],
                    "messages": messages,
                    "request": request,
                    "response": response,
                    "error": plain_error,
                }
            )

    meta = {
        **started,
        "finished_at": environment_meta()["started_at"],
        "kind": "qa",
        "fixture_sha256": {
            "qa_reference.json": hashlib.sha256((FIXTURES / "qa_reference.json").read_bytes()).hexdigest(),
            "project_manifest.json": hashlib.sha256(
                (FIXTURES / "project_manifest.json").read_bytes()
            ).hexdigest(),
        },
        "user_email": email,
        "projects": {
            name: {
                "id": item["id"],
                "upload_id": item["upload_id"],
                "task_id": item["task_id"],
                "version": item["version"],
                "function_count": len(item["functions"]),
            }
            for name, item in projects.items()
        },
        "reference_schema": reference["schema"],
        "plain_system_prompt": PLAIN_SYSTEM_PROMPT,
    }
    write_json(out_dir / "system.raw.json", system_rows)
    write_json(out_dir / "plain.raw.json", plain_rows)
    write_json(out_dir / "run.json", meta)
    print(f"[qa] saved {out_dir}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except EvalError as exc:
        raise SystemExit(f"QA 评测失败: {exc}") from exc
