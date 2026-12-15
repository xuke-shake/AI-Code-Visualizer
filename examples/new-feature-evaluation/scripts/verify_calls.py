"""Verify the frozen 24-call reference against the real project relationship API."""

from __future__ import annotations

import csv
import time
from pathlib import Path

import httpx

from eval_common import (
    BACKEND_URL,
    FIXTURES,
    RESULTS,
    register_and_login,
    upload_and_parse,
    write_json,
)


def main() -> int:
    expected = {"order_service": set(), "library_service": set()}
    with (FIXTURES / "calls_reference.tsv").open(encoding="utf-8", newline="") as fp:
        for row in csv.DictReader(fp, delimiter="\t"):
            expected[row["project"]].add(
                (
                    row["source_file"],
                    row["caller"],
                    row["callee_file"],
                    row["callee"],
                    int(row["line"]),
                )
            )
    result = {"schema": "ai-code-visualizer/new-feature-evaluation/call-check/v1", "projects": {}}
    with httpx.Client(base_url=BACKEND_URL, timeout=120) as client:
        headers, email = register_and_login(client, "calls")
        for project in ("order_service", "library_service"):
            info = upload_and_parse(client, headers, project, f"eval-calls-{project}-{int(time.time())}")
            payload = client.get(f"/api/projects/{info['id']}/relationships", headers=headers, timeout=60).json()["data"]
            actual = {
                (
                    call.get("source_file"),
                    call.get("caller"),
                    call.get("callee_file"),
                    call.get("callee"),
                    call.get("line_number"),
                )
                for call in payload.get("calls", [])
            }
            missing = sorted(expected[project] - actual)
            unexpected = sorted(actual - expected[project])
            result["projects"][project] = {
                "expected": len(expected[project]),
                "actual": len(actual),
                "matched": len(expected[project] & actual),
                "missing": [list(row) for row in missing],
                "unexpected": [list(row) for row in unexpected],
                "functions": len(payload.get("functions", [])),
                "control_flows": len(payload.get("control_flows", [])),
            }
            print(project, result["projects"][project])
    result["user_email"] = email
    total_expected = sum(value["expected"] for value in result["projects"].values())
    result["total_expected"] = total_expected
    result["total_matched"] = sum(value["matched"] for value in result["projects"].values())
    result["passed"] = all(not value["missing"] for value in result["projects"].values())
    write_json(RESULTS / "checks" / "calls.json", result)
    print("passed", result["passed"], "matched", result["total_matched"], "of", total_expected)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
