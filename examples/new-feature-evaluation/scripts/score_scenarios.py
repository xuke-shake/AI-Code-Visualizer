"""Score generated scenario paths and validate their evidence against frozen source."""

from __future__ import annotations

import csv
import json
import re
from collections import defaultdict

from eval_common import FIXTURES, RESULTS, load_manifest, read_json, write_json


def steps_key(steps: list[dict]) -> tuple:
    return tuple(
        (int(item["line"]), str(item["test"]).strip(), bool(item["taken"]))
        for item in steps
    )


def parse_json_array(text: str):
    if not text:
        return None, "empty"
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start, end = cleaned.find("["), cleaned.rfind("]")
    if start < 0 or end < start:
        return None, "no JSON array"
    try:
        return json.loads(cleaned[start : end + 1]), None
    except json.JSONDecodeError as exc:
        return None, str(exc)


def module_rows(rows_by_function: list[dict]) -> list[dict]:
    result = []
    for item in rows_by_function:
        for row in item.get("scenarios") or []:
            result.append(row)
    return result


def evidence_check(row: dict, manifest: dict) -> tuple[bool, list[str]]:
    reasons = []
    source = row.get("source") or {}
    fields = row.get("fields") or {}
    project_file = source.get("file")
    function = source.get("name")
    project = row.get("_project")
    if not project or f"{project_file}::{function}" not in manifest["projects"][project]["function_ranges"]:
        return False, [f"unknown function {project_file}::{function}"]
    fn_start, fn_end = manifest["projects"][project]["function_ranges"][f"{project_file}::{function}"]
    start, end = fields.get("start"), fields.get("end")
    if not isinstance(start, int) or not isinstance(end, int):
        return False, ["non-integer evidence range"]
    if (source.get("start"), source.get("end")) != (fn_start, fn_end):
        reasons.append(f"function range {source.get('start')}-{source.get('end')} != {fn_start}-{fn_end}")
    if start < fn_start or end > fn_end or start > end:
        reasons.append(f"evidence range {start}-{end} outside function {fn_start}-{fn_end}")
    if start > source.get("line", 0) or end < source.get("end_line", 0):
        reasons.append("evidence does not contain result line")
    for step in source.get("steps") or []:
        if not (start <= step.get("line", -1) <= end):
            reasons.append(f"evidence misses condition line {step.get('line')}")
    if not source.get("behavior") or not (source.get("steps") or []):
        reasons.append("missing behavior/steps")
    return not reasons, reasons


def normalize_plain_item(item: dict) -> dict:
    steps = item.get("steps") or []
    normalized_steps = []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        try:
            normalized_steps.append(
                {
                    "line": int(step.get("line")),
                    "test": str(step.get("test") or "").strip(),
                    "taken": bool(step.get("taken")),
                }
            )
        except (TypeError, ValueError):
            pass
    return {
        "trigger_condition": item.get("trigger_condition") or item.get("condition") or "",
        "behavior": str(item.get("behavior") or "").strip(),
        "steps": normalized_steps,
        "evidence_start": item.get("evidence_start"),
        "evidence_end": item.get("evidence_end"),
    }


def score_mode(reference_rows: list[dict], raw_rows: list[dict], manifest: dict) -> dict:
    targets = {}
    for ref in reference_rows:
        targets[(ref["project"], ref["function"])] = ref
    rows = module_rows(raw_rows)
    for row in rows:
        location = next(
            (
                item
                for item in raw_rows
                if row in (item.get("scenarios") or [])
            ),
            None,
        )
        row["_project"] = location["project"] if location else None

    generated_by_function = defaultdict(list)
    for row in rows:
        generated_by_function[(row.get("_project"), row["source"].get("name"))].append(row)
    matched = {}
    used = set()
    for ref in reference_rows:
        key = (ref["behavior"], steps_key(ref["steps"]))
        choice = None
        for row in generated_by_function.get((ref["project"], ref["function"]), []):
            if id(row) in used:
                continue
            if row["source"].get("behavior") == key[0] and steps_key(
                row["source"].get("steps") or []
            ) == key[1]:
                choice = row
                break
        if choice is None:
            matched[ref["id"]] = None
            continue
        used.add(id(choice))
        row_fields = choice.get("fields") or {}
        condition_ok = row_fields.get("condition") == ref["condition"]
        evidence_ok, evidence_reasons = evidence_check(choice, manifest)
        matched[ref["id"]] = {
            "row": choice,
            "condition_ok": condition_ok,
            "condition_and_result_correct": condition_ok,
            "evidence_valid": evidence_ok,
            "evidence_reasons": evidence_reasons,
        }

    extras = [row for row in rows if id(row) not in used]
    extra_checks = []
    for row in extras:
        ok, reasons = evidence_check(row, manifest)
        extra_checks.append(
            {
                "project": row.get("_project"),
                "function": row["source"].get("name"),
                "behavior": row["source"].get("behavior"),
                "fields_condition": row["fields"].get("condition"),
                "evidence_valid": ok,
                "reasons": reasons,
            }
        )

    result = {
        "total_references": len(reference_rows),
        "generated_rows": len(rows),
        "matched_rows": len([item for item in matched.values() if item]),
        "condition_and_result_correct": sum(
            1 for item in matched.values() if item and item["condition_and_result_correct"]
        ),
        "matched_evidence_valid": sum(
            1 for item in matched.values() if item and item["evidence_valid"]
        ),
        "generated_evidence_valid": sum(
            1 for item in matched.values() if item and item["evidence_valid"]
        )
        + sum(1 for item in extra_checks if item["evidence_valid"]),
        "extra_generated_rows": len(extras),
        "extra_evidence_valid": sum(1 for item in extra_checks if item["evidence_valid"]),
        "items": [
            {
                "id": ref["id"],
                "project": ref["project"],
                "function": ref["function"],
                "matched": matched[ref["id"]] is not None,
                "condition_and_result_correct": bool(
                    matched[ref["id"]] and matched[ref["id"]]["condition_and_result_correct"]
                ),
                "evidence_valid": bool(matched[ref["id"]] and matched[ref["id"]]["evidence_valid"]),
                "evidence_reasons": matched[ref["id"]]["evidence_reasons"]
                if matched[ref["id"]]
                else ["no matching generated scenario"],
            }
            for ref in reference_rows
        ],
        "extras": extra_checks,
    }
    return result


def parse_plain(raw_plain: list[dict], reference_rows: list[dict]) -> list[dict]:
    items = []
    for row in raw_plain:
        response = row.get("response") or {}
        try:
            content = response["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError):
            content = ""
        parsed, error = parse_json_array(content)
        items.append(
            {
                "project": row["project"],
                "function": row["function"],
                "parse_error": error,
                "response": parsed,
                "messages": row.get("messages"),
            }
        )
    return items


def main() -> None:
    reference = read_json(FIXTURES / "scenario_reference.json")["scenarios"]
    manifest = load_manifest()
    summary = {
        "schema": "ai-code-visualizer/new-feature-evaluation/scenario-score/v1",
        "mode_results": {},
        "plain": {},
    }
    for mode in ("rules", "assisted"):
        raw = read_json(RESULTS / "scenarios" / f"system_{mode}.json")
        summary["mode_results"][mode] = score_mode(reference, raw, manifest)
    raw_plain = read_json(RESULTS / "scenarios" / "plain.raw.json")
    parsed_plain = parse_plain(raw_plain, reference)
    summary["plain"]["parsed"] = parsed_plain
    summary["plain"]["parse_failures"] = sum(1 for item in parsed_plain if item["parse_error"])
    plain_review_path = RESULTS / "scenarios" / "plain_review.tsv"
    if plain_review_path.exists():
        with plain_review_path.open(encoding="utf-8", newline="") as fp:
            review = list(csv.DictReader(fp, delimiter="\t"))
        summary["plain"]["manual_review"] = {
            "strict_condition_result_correct": sum(
                1 for row in review if row["plain_strict_condition_result"].lower() == "true"
            ),
            "input_result_matches": sum(
                1 for row in review if row["plain_input_result_matches"].lower() == "true"
            ),
            "total": len(review),
            "file": "results/scenarios/plain_review.tsv",
        }
    write_json(RESULTS / "scenarios" / "score.json", summary)
    for mode, data in summary["mode_results"].items():
        print(mode, json.dumps({k: data[k] for k in (
            "total_references", "generated_rows", "matched_rows",
            "condition_and_result_correct", "matched_evidence_valid",
            "generated_evidence_valid", "extra_generated_rows", "extra_evidence_valid",
        )}, ensure_ascii=False))
    print("plain parse failures", summary["plain"]["parse_failures"])


if __name__ == "__main__":
    main()
