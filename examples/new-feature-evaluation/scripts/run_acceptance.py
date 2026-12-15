"""Run the full API demo flow five times for each fixed project."""

from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx

from eval_common import (
    BACKEND_URL,
    FIXTURES,
    RESULTS,
    environment_meta,
    load_manifest,
    read_json,
    register_and_login,
    scenario_api,
    upload_and_parse,
    wait_task,
    write_json,
)

OUT_DIR = RESULTS / "acceptance"
FIXED_QUESTIONS = {
    "order_service": ("A02", "discount_status", "payment.py"),
    "library_service": ("B02", "borrow_status", "loans.py"),
}


def start_async_analysis(client, headers, project_id, prompt):
    response = client.post(
        f"/api/projects/{project_id}/analysis",
        headers=headers,
        json={"prompt": prompt, "diagram_type": "flowchart", "title": prompt[:40], "mode": "async"},
        timeout=60,
    )
    payload = response.json()
    if response.status_code != 200 or payload.get("code") != 0:
        raise RuntimeError(f"submit analysis failed: {response.status_code} {response.text[:300]}")
    return payload["data"]["task_id"]


def evidence_spans(evidence):
    result = defaultdict(set)
    for item in evidence or []:
        file, start, end = item.get("file"), item.get("start_line"), item.get("end_line")
        if file and isinstance(start, int) and isinstance(end, int):
            result[file].update(range(start, end + 1))
    return result


def evidence_covers(evidence, manifest, project, file, function):
    spans = evidence_spans(evidence)
    start, end = manifest["projects"][project]["function_ranges"][f"{file}::{function}"]
    return set(range(start, end + 1)).issubset(spans.get(file, set()))


def one_run(client, headers, project, run_number, qa_ref, manifest):
    started = environment_meta()["started_at"]
    steps = []

    def step(name, passed, detail):
        steps.append({"name": name, "pass": bool(passed), "detail": detail})
        print(f"  {name}: {'PASS' if passed else 'FAIL'} {detail}", flush=True)

    project_name = f"accept-{project}-{run_number}-{int(time.time())}-{int(time.time() * 1000) % 1000}"
    info = upload_and_parse(client, headers, project, project_name)
    project_id = info["id"]
    version1 = info["version"]
    step("upload_parse", len(info["functions"]) >= 10, f"project={project_id} version={version1} functions={len(info['functions'])}")
    step("project_functions", len(info["functions"]) >= 10, f"functions={len(info['functions'])}")

    relations = client.get(f"/api/projects/{project_id}/relationships", headers=headers, timeout=60).json()["data"]
    step(
        "call_relationships",
        len(relations.get("calls", [])) >= 10,
        f"calls={len(relations.get('calls', []))}",
    )

    qid, function_name, evidence_file = FIXED_QUESTIONS[project]
    qref = next(q for q in qa_ref["questions"] if q["id"] == qid)
    qresp = client.post(
        f"/api/projects/{project_id}/questions",
        headers=headers,
        json={"question": qref["question"]},
        timeout=600,
    )
    qdata = qresp.json().get("data", {})
    qanswer = qdata.get("answer") or ""
    ev_ok = evidence_covers(qdata.get("evidence") or [], manifest, project, evidence_file, function_name)
    q_ok = (
        qresp.status_code == 200
        and qdata.get("status") == "answered"
        and all(token in qanswer for token in qref.get("required_tokens", []))
        and ev_ok
    )
    step("qa_answer_evidence", q_ok, f"record={qdata.get('id')} status={qdata.get('status')} answer={qanswer[:80]!r}")

    q_restore = client.get(f"/api/questions/{qdata.get('id')}", headers=headers, timeout=30).json().get("data", {})
    step(
        "qa_history_restore",
        q_restore.get("answer") == qdata.get("answer") and q_restore.get("evidence") == qdata.get("evidence"),
        f"restored_record={q_restore.get('id')}",
    )

    function = next(item for item in info["functions"] if item["name"] == function_name)
    api = scenario_api(client, headers, project_id)
    generation = api["generate"](function["id"], function["version"], "rules")
    rows = [
        row
        for row in api["list"](function["id"])["items"]
        if row["source"].get("mode") == "rules"
    ]
    first = rows[0]
    fields = dict(first["fields"], expected="验收预期：按独立规则处理", rule="验收规则")
    patched = client.patch(
        f"/api/projects/{project_id}/scenarios/{first['id']}",
        headers=headers,
        json={"revision": first["revision"], "fields": fields, "reviewed": True, "confirm": True},
        timeout=60,
    )
    reloaded = client.get(
        f"/api/projects/{project_id}/scenarios", headers=headers, params={"function_id": function["id"]}
    ).json()["data"]["items"]
    saved = next(item for item in reloaded if item["id"] == first["id"])
    step(
        "scenario_generate_confirm_save",
        generation["data"].get("added") == 3
        and patched.status_code == 200
        and saved.get("confirmed") is True
        and saved["fields"].get("expected") == fields["expected"],
        f"added={generation['data'].get('added')} confirmed={saved.get('confirmed')}",
    )

    prompt = (
        "生成订单支付与库存检查流程图"
        if project == "order_service"
        else "生成会员借阅与逾期罚款流程图"
    )
    task_id = start_async_analysis(client, headers, project_id, prompt)
    task = wait_task(client, headers, task_id, timeout=180)
    diagram_id = (task.get("result_json") or {}).get("diagram_id")
    task_list = client.get(
        "/api/tasks", headers=headers, params={"project_id": project_id}, timeout=60
    ).json()["data"]
    task_ok = (
        task.get("status") == "success"
        and bool(diagram_id)
        and any(item["id"] == task_id for item in task_list.get("items", []))
    )
    step(
        "background_diagram_task",
        task_ok,
        f"task={task_id} status={task.get('status')} diagram={diagram_id}",
    )

    finished = environment_meta()["started_at"]
    return {
        "project": project,
        "run": run_number,
        "project_id": project_id,
        "project_name": project_name,
        "version": version1,
        "started_at": started,
        "finished_at": finished,
        "pass": all(item["pass"] for item in steps),
        "steps": steps,
        "qa_record_id": qdata.get("id"),
        "scenario_id": first["id"],
        "task_id": task_id,
        "diagram_id": diagram_id,
    }


def main() -> int:
    qa_ref = read_json(FIXTURES / "qa_reference.json")
    manifest = load_manifest()
    started = environment_meta()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    runs = []
    with httpx.Client(base_url=BACKEND_URL, timeout=120) as client:
        headers, email = register_and_login(client, "acceptance")
        write_info = {"user_email": email, **started}
        for project in ("order_service", "library_service"):
            for run_number in range(1, 6):
                print(f"[acceptance] {project} run {run_number}/5", flush=True)
                runs.append(one_run(client, headers, project, run_number, qa_ref, manifest))
    summary = {
        "schema": "ai-code-visualizer/new-feature-evaluation/acceptance/v1",
        "finished_at": environment_meta()["started_at"],
        "environment": write_info,
        "runs_per_project": 5,
        "total_runs": len(runs),
        "passed_runs": sum(1 for item in runs if item["pass"]),
        "failed_runs": sum(1 for item in runs if not item["pass"]),
        "by_project": {
            name: {
                "runs": sum(1 for item in runs if item["project"] == name),
                "passed": sum(1 for item in runs if item["project"] == name and item["pass"]),
            }
            for name in ("order_service", "library_service")
        },
        "runs": runs,
    }
    write_json(OUT_DIR / "runs.json", summary)
    print(f"[acceptance] passed_runs={summary['passed_runs']} failed_runs={summary['failed_runs']}")
    return 0 if summary["failed_runs"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
