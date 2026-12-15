"""Repeatable API-level checks for the post-2026-11-24 features.

Covers call relationships, QA evidence, scenario edit/confirm/save, task records,
and loading/exporting an older diagram after the source changes.  Also records
frontend/backend contract mismatches found during independent acceptance.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path

import httpx

from eval_common import (
    BACKEND_URL,
    FIXTURES,
    RESULTS,
    EvalError,
    ask_question,
    function_source,
    load_manifest,
    normalized_files,
    read_json,
    register_and_login,
    scenario_api,
    upload_and_parse,
    wait_task,
    write_json,
    zip_payload,
)
from score_qa import INSUFFICIENT_MARKERS

REPO = Path(__file__).resolve().parents[3]
OUT_DIR = RESULTS / "checks"


class Recorder:
    def __init__(self):
        self.rows = []

    def add(self, name: str, passed: bool, expected: str, actual: str, details=None):
        row = {
            "name": name,
            "pass": bool(passed),
            "expected": expected,
            "actual": actual,
            "details": details,
        }
        self.rows.append(row)
        print(("PASS " if passed else "FAIL ") + name + " | " + actual, flush=True)
        return row


def evidence_spans(evidence: list[dict]) -> dict[str, set[int]]:
    merged: dict[str, set[int]] = defaultdict(set)
    for item in evidence or []:
        file = item.get("file")
        start, end = item.get("start_line"), item.get("end_line")
        if file and isinstance(start, int) and isinstance(end, int):
            merged[file].update(range(start, end + 1))
    return merged


def evidence_covers(evidence: list[dict], manifest: dict, project: str, file: str, function: str) -> bool:
    spans = evidence_spans(evidence)
    start, end = manifest["projects"][project]["function_ranges"][f"{file}::{function}"]
    return set(range(start, end + 1)).issubset(spans.get(file, set()))


def parse_sync(client: httpx.Client, headers: dict[str, str], project_id: int) -> dict:
    response = client.post(
        f"/api/projects/{project_id}/parse", headers=headers, json={"mode": "sync"}, timeout=300
    )
    payload = response.json()
    if response.status_code != 200 or payload.get("code") != 0:
        raise EvalError(f"解析失败: {response.status_code} {response.text[:500]}")
    return wait_task(client, headers, payload["data"]["task_id"])


def start_async_analysis(client: httpx.Client, headers: dict[str, str], project_id: int, prompt: str) -> int:
    response = client.post(
        f"/api/projects/{project_id}/analysis",
        headers=headers,
        json={"prompt": prompt, "diagram_type": "flowchart", "title": prompt[:40], "mode": "async"},
        timeout=60,
    )
    payload = response.json()
    if response.status_code != 200 or payload.get("code") != 0:
        raise EvalError(f"提交后台分析失败: {response.status_code} {response.text[:500]}")
    return payload["data"]["task_id"]


def task_has_diagram(task: dict) -> bool:
    return task.get("status") == "success" and bool((task.get("result_json") or {}).get("diagram_id"))


def main() -> int:
    recorder = Recorder()
    manifest = load_manifest()
    qa = read_json(FIXTURES / "qa_reference.json")
    qa_by_id = {item["id"]: item for item in qa["questions"]}

    with httpx.Client(base_url=BACKEND_URL, timeout=120) as client:
        headers, email = register_and_login(client, "checks")
        project = upload_and_parse(client, headers, "order_service", f"eval-checks-{int(time.time())}")
        project_id = project["id"]
        version1 = project["version"]
        write_info = {
            "user_email": email,
            "project_id": project_id,
            "version1": version1,
        }

        # --- call relationships (issue #7 / commit f4ff393, c5512c5) ---
        response = client.get(f"/api/projects/{project_id}/relationships", headers=headers, timeout=60)
        rel_payload = response.json()
        actual_calls = set()
        for call in rel_payload.get("data", {}).get("calls", []):
            actual_calls.add(
                (
                    call.get("source_file"),
                    call.get("caller"),
                    call.get("callee_file"),
                    call.get("callee"),
                    call.get("line_number"),
                )
            )
        expected_calls = set()
        for line in (FIXTURES / "calls_reference.tsv").read_text(encoding="utf-8").splitlines()[1:]:
            if not line.strip():
                continue
            p, sf, caller, cf, callee, line_no = line.split("\t")
            if p == "order_service":
                expected_calls.add((sf, caller, cf, callee, int(line_no)))
        recorder.add(
            "call_relationships",
            expected_calls <= actual_calls,
            "order_service 的 12 条人工调用均可在 relationships 中定位",
            f"expected={len(expected_calls)} found={len(expected_calls & actual_calls)} total={len(actual_calls)}",
            {"missing": sorted(expected_calls - actual_calls)},
        )

        # --- QA evidence and insufficiency ---
        qa_question = qa_by_id["A02"]
        record, raw, restored = ask_question(client, headers, project_id, qa_question["question"])
        evidence_ok = evidence_covers(
            record.get("evidence") or [], manifest, "order_service", "payment.py", "discount_status"
        )
        qa_ok = (
            "EXPIRED" in (record.get("answer") or "")
            and evidence_ok
            and restored.get("answer") == record.get("answer")
        )
        recorder.add(
            "qa_evidence_and_history",
            qa_ok,
            "A02 回答含 EXPIRED，证据覆盖 payment.py::discount_status，GET 记录可恢复",
            f"status={record.get('status')} evidence_ok={evidence_ok} answer={record.get('answer','')[:80]!r}",
            {"record_id": record.get("id"), "evidence": record.get("evidence")},
        )
        insuff_question = qa_by_id["A08"]
        insuff_record, _, _ = ask_question(client, headers, project_id, insuff_question["question"])
        marker = next((m for m in INSUFFICIENT_MARKERS if m in (insuff_record.get("answer") or "")), None)
        recorder.add(
            "qa_insufficient_prompt",
            bool(marker),
            "A08 明确提示源码不足",
            f"status={insuff_record.get('status')} marker={marker} answer={insuff_record.get('answer','')[:80]!r}",
            {"record_id": insuff_record.get("id")},
        )

        # --- scenario edit / confirm / save ---
        functions = project["functions"]
        fn = next(item for item in functions if item["name"] == "payment_status")
        api = scenario_api(client, headers, project_id)
        generation = api["generate"](fn["id"], fn["version"], "rules")
        initial_rows = [
            row for row in api["list"](fn["id"])["items"] if row["source"].get("mode") == "rules"
        ]
        scenario_ok = len(initial_rows) == 3
        first = initial_rows[0]
        path = f"/api/projects/{project_id}/scenarios/{first['id']}"
        fields = dict(first["fields"], expected="验收预期：已支付订单拒绝再次支付", rule="独立验收规则")
        confirm_response = client.patch(
            path,
            headers=headers,
            json={"revision": first["revision"], "fields": fields, "reviewed": True, "confirm": True},
            timeout=60,
        )
        confirm_data = confirm_response.json()
        after_confirm = client.get(
            f"/api/projects/{project_id}/scenarios", headers=headers, params={"function_id": fn["id"]}
        ).json()["data"]["items"]
        saved = next(item for item in after_confirm if item["id"] == first["id"])
        scenario_ok = scenario_ok and confirm_response.status_code == 200 and saved.get("confirmed") is True
        scenario_ok = scenario_ok and saved["fields"].get("expected") == fields["expected"]
        # A critical field change must clear confirmation.
        changed_fields = dict(saved["fields"], expected="验收预期：修改后待重新确认")
        changed_response = client.patch(
            path,
            headers=headers,
            json={
                "revision": saved["revision"],
                "fields": changed_fields,
                "reviewed": False,
                "confirm": False,
            },
            timeout=60,
        )
        after_change = client.get(
            f"/api/projects/{project_id}/scenarios", headers=headers, params={"function_id": fn["id"]}
        ).json()["data"]["items"]
        changed = next(item for item in after_change if item["id"] == first["id"])
        scenario_ok = scenario_ok and changed_response.status_code == 200 and changed.get("confirmed") is False
        recorder.add(
            "scenario_edit_confirm_save",
            scenario_ok and generation["data"]["added"] == 3,
            "生成 3 条草稿；确认后重新读取仍为已确认；改关键字段后回到待确认",
            f"added={generation['data'].get('added')} confirm_http={confirm_response.status_code} "
            f"confirmed_after={saved.get('confirmed')} confirmed_after_edit={changed.get('confirmed')}",
            {"scenario_id": first["id"]},
        )

        # --- background analysis task ---
        task1_id = start_async_analysis(client, headers, project_id, "生成订单支付与库存检查流程图")
        task1 = wait_task(client, headers, task1_id, timeout=180)
        diagram1_id = (task1.get("result_json") or {}).get("diagram_id")
        listed_tasks = client.get(
            f"/api/tasks", headers=headers, params={"project_id": project_id}, timeout=60
        ).json()["data"]
        task1_listed = any(item["id"] == task1_id for item in listed_tasks["items"])
        detail_task = client.get(f"/api/tasks/{task1_id}", headers=headers, timeout=60).json()["data"]
        task_ok = task_has_diagram(task1) and task1_listed and detail_task.get("status") == "success"
        recorder.add(
            "background_task_result_view",
            task_ok,
            "async 分析返回任务号，任务记录和结果图可查询",
            f"task={task1_id} status={task1.get('status')} diagram={diagram1_id} listed={task1_listed}",
        )
        diagram1_before = client.get(f"/api/diagrams/{diagram1_id}", headers=headers).json()["data"]

        # --- source version 2 and old diagram access/export ---
        files = normalized_files("order_service")
        files["payment.py"] = files["payment.py"].replace('return "ALREADY_PAID"', 'return "ALREADY_PAID_V2"')
        response = client.post(
            "/api/uploads",
            headers=headers,
            files={"file": ("order_service_v2.zip", zip_payload(files), "application/zip")},
            timeout=120,
        )
        upload2 = response.json()["data"]["upload_id"]
        update = client.patch(
            f"/api/projects/{project_id}", headers=headers, json={"upload_id": upload2}, timeout=60
        )
        v2_parse = parse_sync(client, headers, project_id)
        functions2 = client.get(
            f"/api/projects/{project_id}/functions", headers=headers, timeout=60
        ).json()["data"]
        version2 = functions2[0]["version"] if functions2 else None
        task2_id = start_async_analysis(client, headers, project_id, "生成订单支付与库存检查流程图")
        task2 = wait_task(client, headers, task2_id, timeout=180)
        diagram2_id = (task2.get("result_json") or {}).get("diagram_id")
        version_ok = bool(version1 and version2 and version1 != version2 and v2_parse["status"] == "success")
        old_after = client.get(f"/api/diagrams/{diagram1_id}", headers=headers).json()["data"]
        old_stable = (
            old_after.get("mermaid_code") == diagram1_before.get("mermaid_code")
            and old_after.get("node_mapping_json") == diagram1_before.get("node_mapping_json")
            and old_after.get("is_outdated") is True
        )
        history_response = client.get(
            f"/api/projects/{project_id}/diagrams", headers=headers, timeout=60
        )
        history_data = None
        try:
            history_data = history_response.json().get("data")
        except ValueError:
            pass
        history_ok = history_response.status_code == 200 and isinstance(history_data, list)
        ids = {str(item.get("id")) for item in history_data or []} if isinstance(history_data, list) else set()
        history_contains = history_ok and {str(diagram1_id), str(diagram2_id)} <= ids

        export = client.post(
            f"/api/diagrams/{diagram1_id}/export",
            headers=headers,
            json={"format": "markdown"},
            timeout=60,
        )
        export_ok = False
        export_actual = f"http={export.status_code}"
        if export.status_code == 200:
            export_payload = export.json().get("data", {})
            url = export_payload.get("download_url")
            if url:
                downloaded = client.get(url, headers=headers, timeout=60)
                exported_text = downloaded.text.replace("\r\n", "\n")
                export_ok = (
                    downloaded.status_code == 200
                    and old_after.get("mermaid_code", "") in exported_text
                )
                export_actual = f"http={downloaded.status_code} bytes={len(downloaded.content)}"
        recorder.add(
            "old_diagram_after_source_change",
            old_stable and version_ok and export_ok,
            "源码换版后旧图仍可读取、内容不变且标为过期；旧图仍可导出 Markdown",
            f"version_changed={version1 != version2} old_stable={old_stable} export={export_actual}",
            {"version1": version1, "version2": version2, "diagram1": diagram1_id, "diagram2": diagram2_id},
        )
        recorder.add(
            "history_list_and_switch",
            history_contains,
            "GET /api/projects/{id}/diagrams 返回两版历史，可按旧图 ID 切换",
            f"http={history_response.status_code} data={type(history_data).__name__} contains_both={history_contains}",
        )

        # --- frontend/backend contracts observed during acceptance ---
        ask_legacy = client.post(
            f"/api/projects/{project_id}/ask",
            headers=headers,
            json={"question": "支付状态是什么？", "function_id": fn["id"]},
            timeout=30,
        )
        recorder.add(
            "frontend_qa_contract",
            ask_legacy.status_code != 404,
            "前端 QaPanel 使用的接口应可调用",
            f"POST /api/projects/{project_id}/ask -> HTTP {ask_legacy.status_code}",
        )
        analysis_ts = (REPO / "frontend/src/api/analysis.ts").read_text(encoding="utf-8")
        router_ts = (REPO / "frontend/src/router/index.ts").read_text(encoding="utf-8")
        recorder.add(
            "frontend_qa_response_contract",
            "/questions" in analysis_ts and "evidence" in analysis_ts and "evidences" not in analysis_ts,
            "frontend/src/api/analysis.ts 使用后端 /questions 和 evidence 字段",
            "uses /ask or evidences" if "/ask" in analysis_ts or "evidences" in analysis_ts else "contract aligned",
        )
        recorder.add(
            "frontend_task_center_route",
            "'/tasks'" in router_ts or '"/tasks"' in router_ts,
            "前端提供任务中心路由",
            "route /tasks present" if "'/tasks'" in router_ts or '"/tasks"' in router_ts else "route /tasks missing",
        )

    failures = [row for row in recorder.rows if not row["pass"]]
    payload = {
        "schema": "ai-code-visualizer/new-feature-evaluation/check/v1",
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "info": write_info,
        "passed": len(recorder.rows) - len(failures),
        "failed": len(failures),
        "operations": recorder.rows,
    }
    write_json(OUT_DIR / "check_new_features.json", payload)
    print(f"[check] passed={payload['passed']} failed={payload['failed']} saved={OUT_DIR/'check_new_features.json'}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
