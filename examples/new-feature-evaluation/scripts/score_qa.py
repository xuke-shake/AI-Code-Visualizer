"""Score fixed QA outputs against the frozen references and evidence ranges."""

from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from pathlib import Path

from eval_common import FIXTURES, RESULTS, load_manifest, read_json, write_json

INSUFFICIENT_MARKERS = [
    "证据不足",
    "无法确定",
    "无法回答",
    "不能确定",
    "无法判断",
    "不能判断",
    "无法提供",
    "无法得出",
    "没有提供",
    "未提供",
    "不足以",
    "不能证明",
    "无法证明",
    "没有找到",
    "未找到",
    "没有足够",
    "未包含",
    "没有实现",
    "未实现",
    "没有相关",
    "不能确认",
    "无法确认",
    "不知道",
    "不确定",
    "无法从",
    "不能从",
    "没有证据",
    "缺少证据",
    "没有直接",
    "未直接",
    "没有明确",
    "未明确",
    "没有提及",
    "未提及",
    "没有给出",
    "未给出",
    "无法核实",
    "不能核实",
    "缺乏",
    "缺少",
]


def answer_text_system(row: dict) -> str:
    record = row.get("record")
    return (record or {}).get("answer") or ""


def answer_text_plain(row: dict) -> str:
    response = row.get("response") or {}
    try:
        return response["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError):
        return ""


def spans(row: dict) -> dict[str, set[int]]:
    record = row.get("record") or {}
    merged: dict[str, set[int]] = defaultdict(set)
    for ev in record.get("evidence") or []:
        file = ev.get("file")
        start = ev.get("start_line")
        end = ev.get("end_line")
        if not file or not isinstance(start, int) or not isinstance(end, int):
            continue
        merged[file].update(range(start, end + 1))
    return merged


def evidence_pass(row: dict, required: list[dict], manifest: dict) -> tuple[bool, list[str]]:
    if not required:
        return True, []
    record = row.get("record") or {}
    if record.get("status") != "answered":
        return False, ["record status is not answered"]
    covered = spans(row)
    ranges = manifest["projects"][row["project"]]["function_ranges"]
    missing = []
    for item in required:
        key = f"{item['file']}::{item['function']}"
        start, end = ranges[key]
        need = set(range(start, end + 1))
        if not need.issubset(covered.get(item["file"], set())):
            missing.append(key)
    return not missing, missing


def tsv_safe(value) -> str:
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    return str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")


def write_review(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=fields, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: tsv_safe(row.get(key, "")) for key in fields})


def score() -> dict:
    reference = read_json(FIXTURES / "qa_reference.json")
    manifest = load_manifest()
    system_rows = read_json(RESULTS / "qa" / "system.raw.json")
    plain_rows = read_json(RESULTS / "qa" / "plain.raw.json")
    by_id_system = {row["id"]: row for row in system_rows}
    by_id_plain = {row["id"]: row for row in plain_rows}

    summary = {
        "schema": "ai-code-visualizer/new-feature-evaluation/qa-score/v1",
        "system": {"grounded_correct": 0, "grounded_evidence_valid": 0, "grounded_joint": 0,
                   "insufficient_prompt_correct": 0, "grounded_total": 0, "insufficient_total": 0,
                   "history_restore_ok": 0},
        "plain": {"grounded_correct": 0, "insufficient_prompt_correct": 0,
                  "grounded_total": 0, "insufficient_total": 0},
        "items": [],
    }
    review_system = []
    review_plain = []

    for item in reference["questions"]:
        qid = item["id"]
        kind = item["type"]
        system_row = by_id_system.get(qid, {})
        plain_row = by_id_plain.get(qid, {})
        system_answer = answer_text_system(system_row)
        plain_answer = answer_text_plain(plain_row)
        required_tokens = item.get("required_tokens") or []
        token_ok = all(token in system_answer for token in required_tokens) if kind == "grounded" else None
        if kind == "grounded":
            ev_ok, missing = evidence_pass(system_row, item.get("required_evidence") or [], manifest)
            joint = bool(token_ok and ev_ok)
            summary["system"]["grounded_total"] += 1
            summary["system"]["grounded_correct"] += int(bool(token_ok))
            summary["system"]["grounded_evidence_valid"] += int(ev_ok)
            summary["system"]["grounded_joint"] += int(joint)
        else:
            marker = next((m for m in INSUFFICIENT_MARKERS if m in system_answer), None)
            token_ok = bool(marker)
            ev_ok = None
            missing = []
            joint = bool(marker)
            summary["system"]["insufficient_total"] += 1
            summary["system"]["insufficient_prompt_correct"] += int(joint)

        plain_token_ok = (
            all(token in plain_answer for token in required_tokens) if kind == "grounded" else None
        )
        plain_marker = None
        if kind == "grounded":
            summary["plain"]["grounded_total"] += 1
            summary["plain"]["grounded_correct"] += int(bool(plain_token_ok))
        else:
            plain_marker = next((m for m in INSUFFICIENT_MARKERS if m in plain_answer), None)
            summary["plain"]["insufficient_total"] += 1
            summary["plain"]["insufficient_prompt_correct"] += int(bool(plain_marker))

        record = system_row.get("record") or {}
        restored = system_row.get("restored") or {}
        history_ok = bool(
            record
            and restored
            and record.get("answer") == restored.get("answer")
            and record.get("evidence") == restored.get("evidence")
        )
        if history_ok:
            summary["system"]["history_restore_ok"] += 1

        evidence = record.get("evidence") or []
        evidence_ranges = ";".join(
            f"{e.get('file')}:{e.get('start_line')}-{e.get('end_line')}" for e in evidence
        )
        reason_parts = []
        if system_row.get("error"):
            reason_parts.append("system error")
        if kind == "grounded":
            if not token_ok:
                missing_tokens = [t for t in required_tokens if t not in system_answer]
                reason_parts.append("missing tokens: " + ",".join(missing_tokens))
            if not ev_ok:
                reason_parts.append("evidence missing: " + ",".join(missing))
        else:
            if not token_ok:
                reason_parts.append("no insufficient-evidence marker")
        system_summary = {
            "id": qid,
            "project": item["project"],
            "type": kind,
            "mentions_function": item["mentions_function"],
            "required_tokens": required_tokens,
            "required_evidence": item.get("required_evidence") or [],
            "system_answer": system_answer,
            "plain_answer": plain_answer,
            "system_status": record.get("status"),
            "system_tokens_pass": token_ok,
            "system_evidence_valid": ev_ok,
            "system_joint_pass": joint,
            "system_evidence_missing": missing,
            "system_reason_marker": marker if kind == "insufficient" else None,
            "system_history_restore_ok": history_ok,
            "system_error": system_row.get("error"),
            "plain_tokens_pass": plain_token_ok,
            "plain_insufficient_marker": plain_marker,
            "plain_error": plain_row.get("error"),
            "evidence_ranges": evidence_ranges,
            "system_reference_answer": item["reference_answer"],
        }
        summary["items"].append(system_summary)
        review_system.append(
            {
                "id": qid,
                "project": item["project"],
                "type": kind,
                "mentions_function": item["mentions_function"],
                "system_status": record.get("status"),
                "tokens_pass": token_ok,
                "evidence_valid": ev_ok,
                "joint_pass": joint,
                "evidence_missing": missing,
                "system_answer": system_answer,
                "evidence_ranges": evidence_ranges,
                "reason": "; ".join(reason_parts),
            }
        )
        review_plain.append(
            {
                "id": qid,
                "project": item["project"],
                "type": kind,
                "mentions_function": item["mentions_function"],
                "tokens_pass": plain_token_ok,
                "insufficient_marker": plain_marker,
                "plain_answer": plain_answer,
                "error": plain_row.get("error") or "",
            }
        )

    write_json(RESULTS / "qa" / "score.json", summary)
    write_review(
        RESULTS / "qa" / "review_system.tsv",
        review_system,
        [
            "id", "project", "type", "mentions_function", "system_status", "tokens_pass",
            "evidence_valid", "joint_pass", "evidence_missing", "system_answer",
            "evidence_ranges", "reason",
        ],
    )
    write_review(
        RESULTS / "qa" / "review_plain.tsv",
        review_plain,
        [
            "id", "project", "type", "mentions_function", "tokens_pass",
            "insufficient_marker", "plain_answer", "error",
        ],
    )
    return summary


if __name__ == "__main__":
    result = score()
    print(json.dumps(result["system"], ensure_ascii=False, indent=2))
    print(json.dumps(result["plain"], ensure_ascii=False, indent=2))
