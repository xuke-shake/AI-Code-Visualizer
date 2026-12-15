"""Collect module scenarios (rules/assisted) and plain-prompt scenario responses."""

from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict

import httpx

from eval_common import (
    BACKEND_URL,
    FIXTURES,
    RESULTS,
    EvalError,
    environment_meta,
    function_source,
    llm_chat,
    read_json,
    register_and_login,
    scenario_api,
    upload_and_parse,
    write_json,
)

PLAIN_SYSTEM_PROMPT = "你是软件测试工程师。只依据给出的函数源码工作。"
PLAIN_ROLE_PROMPT = """请只根据下面的 Python 函数源码生成正常和失败测试场景。不要执行代码，不要补充源码之外的业务规则。
覆盖所有可到达的正常、失败、提前返回和明确报错分支。
请只输出 JSON 数组，不要 Markdown 代码块或解释。每个对象包含字段：
trigger_condition（字符串）、inputs（参数对象）、behavior（字符串，例如 return 'X' 或 raise ValueError('Y')）、
evidence_start（整数）、evidence_end（整数）、steps（数组，每项含 line、test、taken）。
steps.test 使用源码条件表达式，taken 为布尔值，line 为文件中的绝对行号。"""


def target_functions() -> list[dict]:
    reference = read_json(FIXTURES / "scenario_reference.json")["scenarios"]
    targets = {}
    for item in reference:
        key = (item["project"], item["file"], item["function"])
        targets.setdefault(key, {"project": item["project"], "file": item["file"], "function": item["function"]})
    return list(targets.values())


def main() -> None:
    started = environment_meta()
    out_dir = RESULTS / "scenarios"
    out_dir.mkdir(parents=True, exist_ok=True)
    targets = target_functions()

    with httpx.Client(base_url=BACKEND_URL, timeout=120) as client:
        headers, email = register_and_login(client, "scenarios")
        projects = {}
        for project in ("order_service", "library_service"):
            print(f"[scenarios] creating project {project}", flush=True)
            projects[project] = upload_and_parse(
                client, headers, project, f"eval-scenarios-{project}-{int(time.time())}"
            )

        system_outputs: dict[str, list] = {"rules": [], "assisted": []}
        plain_outputs = []
        for index, target in enumerate(targets, 1):
            project = target["project"]
            file = target["file"]
            function = target["function"]
            project_id = projects[project]["id"]
            function_meta = next(
                item for item in projects[project]["functions"] if item["name"] == function
            )
            api = scenario_api(client, headers, project_id)
            code, start, end = function_source(project, file, function)
            for mode in ("rules", "assisted"):
                print(f"[scenarios] {index}/{len(targets)} {project}/{function} {mode}", flush=True)
                error = None
                generation = None
                rows = []
                try:
                    generation = api["generate"](function_meta["id"], function_meta["version"], mode)
                    rows = [
                        row
                        for row in api["list"](function_meta["id"])["items"]
                        if row["source"].get("mode") == mode
                        and row["source"].get("name") == function
                    ]
                except Exception as exc:
                    error = str(exc)
                system_outputs[mode].append(
                    {
                        "project": project,
                        "file": file,
                        "function": function,
                        "function_id": function_meta["id"],
                        "start_line": function_meta["start_line"],
                        "version": function_meta["version"],
                        "generation": generation,
                        "scenarios": rows,
                        "error": error,
                    }
                )

            print(f"[scenarios] {index}/{len(targets)} {project}/{function} plain-prompt", flush=True)
            messages = [
                {"role": "system", "content": PLAIN_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"{PLAIN_ROLE_PROMPT}\n\n"
                        f"文件：{file}\n函数：{function}\n函数定义起始行号：{start}\n"
                        f"源码：\n{code}"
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
            plain_outputs.append(
                {
                    "project": project,
                    "file": file,
                    "function": function,
                    "start_line": start,
                    "end_line": end,
                    "messages": messages,
                    "request": request,
                    "response": response,
                    "error": plain_error,
                }
            )

    meta = {
        **started,
        "finished_at": environment_meta()["started_at"],
        "kind": "scenarios",
        "fixture_sha256": {
            "scenario_reference.json": hashlib.sha256(
                (FIXTURES / "scenario_reference.json").read_bytes()
            ).hexdigest(),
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
        "target_functions": targets,
        "modes": ["rules", "assisted"],
        "plain_prompt": PLAIN_ROLE_PROMPT,
    }
    for mode, rows in system_outputs.items():
        write_json(out_dir / f"system_{mode}.json", rows)
    write_json(out_dir / "plain.raw.json", plain_outputs)
    write_json(out_dir / "run.json", meta)
    print(f"[scenarios] saved {out_dir}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except EvalError as exc:
        raise SystemExit(f"场景评测失败: {exc}") from exc
