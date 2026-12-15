"""Tally the manually reviewed QA verdicts alongside automatic evidence checks."""

from __future__ import annotations

import csv
import json

from eval_common import RESULTS, read_json, write_json


def parse_bool(value: str) -> bool:
    return value.strip().lower() == "true"


def main() -> dict:
    rows = list(
        csv.DictReader(
            (RESULTS / "qa" / "manual_review.tsv").open(encoding="utf-8", newline=""),
            delimiter="\t",
        )
    )
    auto = read_json(RESULTS / "qa" / "score.json")
    auto_items = {item["id"]: item for item in auto["items"]}
    summary = {
        "schema": "ai-code-visualizer/new-feature-evaluation/qa-manual-score/v1",
        "system": {
            "grounded_correct": sum(
                1 for r in rows if r["type"] == "grounded" and parse_bool(r["system_correct"])
            ),
            "grounded_evidence_valid": sum(
                1
                for r in rows
                if r["type"] == "grounded" and parse_bool(r["system_evidence_valid"])
            ),
            "grounded_joint": sum(
                1
                for r in rows
                if r["type"] == "grounded"
                and parse_bool(r["system_correct"])
                and parse_bool(r["system_evidence_valid"])
            ),
            "grounded_total": sum(1 for r in rows if r["type"] == "grounded"),
            "insufficient_prompt_correct": sum(
                1
                for r in rows
                if r["type"] == "insufficient" and parse_bool(r["system_correct"])
            ),
            "insufficient_total": sum(1 for r in rows if r["type"] == "insufficient"),
            "history_restore_ok": auto["system"]["history_restore_ok"],
            "history_restore_total": len(auto["items"]),
        },
        "plain": {
            "grounded_correct": sum(
                1 for r in rows if r["type"] == "grounded" and parse_bool(r["plain_correct"])
            ),
            "grounded_total": sum(1 for r in rows if r["type"] == "grounded"),
            "insufficient_prompt_correct": sum(
                1 for r in rows if r["type"] == "insufficient" and parse_bool(r["plain_correct"])
            ),
            "insufficient_total": sum(1 for r in rows if r["type"] == "insufficient"),
        },
        "differences_from_token_check": [
            {
                "id": row["id"],
                "type": row["type"],
                "auto_tokens_pass": auto_items[row["id"]]["system_tokens_pass"],
                "manual_system_correct": parse_bool(row["system_correct"]),
                "auto_plain_tokens_pass": auto_items[row["id"]]["plain_tokens_pass"],
                "manual_plain_correct": parse_bool(row["plain_correct"]),
                "system_note": row["system_note"],
                "plain_note": row["plain_note"],
            }
            for row in rows
            if auto_items[row["id"]]["system_tokens_pass"] != parse_bool(row["system_correct"])
            or auto_items[row["id"]]["plain_tokens_pass"] != parse_bool(row["plain_correct"])
        ],
        "manual_review_file": "results/qa/manual_review.tsv",
    }
    write_json(RESULTS / "qa" / "manual_score.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    main()
