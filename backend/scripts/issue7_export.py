"""通过 ZIP 上传 API 生成 Issue #7 的可核对样例，数据库和存储均为临时目录。"""
from argparse import ArgumentParser
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import platform
from tempfile import TemporaryDirectory
from zipfile import ZipFile


BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
EXAMPLES = ROOT / "examples" / "issue7"


def request(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    response.raise_for_status()
    return response.json()["data"]


def run_task(client, project_id, operation):
    start = request(client, "POST", f"/api/projects/{project_id}/{operation}", json={"mode": "sync"})
    task = request(client, "GET", f"/api/tasks/{start['task_id']}")
    if task["status"] != "success":
        raise RuntimeError(f"{operation}: {task['message']} {task['result_json']}")
    return {key: task[key] for key in ("status", "message", "result_json")}


def upload_project(client, name, files):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for path, content in sorted(files.items()):
            archive.writestr(path, content)
    upload = request(client, "POST", "/api/uploads", files={
        "file": ("issue7.zip", buffer.getvalue(), "application/zip"),
    })
    project = request(client, "POST", "/api/projects", json={
        "name": name, "source_type": "zip", "upload_id": upload["upload_id"],
    })
    return project["project"]["id"]


def read_committed(db, project_id):
    from app.models.dependency import Dependency
    from app.models.project import Project
    from app.models.source_file import SourceFile
    from app.models.symbol import Symbol

    revision = db.get(Project, project_id).last_index_version
    files = {row.id: row for row in db.query(SourceFile).filter_by(project_id=project_id)
             .order_by(SourceFile.relative_path)}
    symbols = {row.id: row for row in db.query(Symbol).filter_by(project_id=project_id)
               .order_by(Symbol.file_id, Symbol.start_line, Symbol.qualified_name)}
    call_edges = []
    for row in db.query(Dependency).filter(
        Dependency.project_id == project_id, Dependency.relation_type.in_(("calls", "unknown_call")),
    ).order_by(Dependency.id):
        source = files[row.source_file_id]
        target = files.get(row.target_file_id)
        target_symbol = symbols.get(row.target_symbol_id)
        sites = getattr(row, "call_sites", None) or []
        call_edges.append({
            "relative_path": source.relative_path,
            "caller": sites[0]["caller"] if sites else symbols[row.source_symbol_id].qualified_name,
            "target": f"{target.relative_path}::{target_symbol.qualified_name}" if target_symbol else None,
            "target_file": target.relative_path if target else None,
            "evidence": row.evidence,
            "sites": sites,
        })
    return {
        "index_version": revision,
        "files": {row.relative_path: row.file_hash for row in files.values()},
        "functions": [
            {"name": row.qualified_name, "relative_path": files[row.file_id].relative_path,
             "start_line": row.start_line, "end_line": row.end_line, "version": files[row.file_id].file_hash}
            for row in symbols.values() if row.kind in {"function", "method"}
        ],
        "call_edges": call_edges,
        "control_flow": {row.relative_path: row.control_flow for row in files.values()},
    }


def compare_calls(index, files, *, legacy):
    if legacy and ":v3:" not in index["index_version"]:
        raise RuntimeError("历史基线模式需要在修复前的 v3 工程运行")
    expected = json.loads((EXAMPLES / "expected_calls.json").read_text(encoding="utf-8"))
    records = defaultdict(list)
    for edge in index["call_edges"]:
        path, caller = edge["relative_path"], edge["caller"]
        if legacy:
            records[path, caller].append({
                "target": edge["target"], "target_file": edge["target_file"], "evidence": edge["evidence"],
            })
        for site in edge["sites"]:
            records[path, caller, site["start_line"], site["start_col"], site["end_line"], site["end_col"]].append({
                **site, "target": edge["target"], "target_file": edge["target_file"],
            })
    concrete = sum(row["target"] is not None for rows in records.values() for row in rows)
    correct = unknown = 0
    comparisons = []
    for line, caller, expression, target, history in expected:
        source = files["main.py"]
        col = source.splitlines()[line - 1].rindex(expression.encode("utf-8"))
        end_col = col + len(expression.encode("utf-8"))
        key = ("main.py", caller) if legacy else ("main.py", caller, line, col, line, end_col)
        actual = records.pop(key, [])
        # The baseline had no source positions. Each annotated caller in this fixture has one call.
        correct += int(target is not None and any(row["target"] == target for row in actual))
        unknown += int(target is None and any(row.get("status") == "unknown" for row in actual))
        passed = len(actual) == 1 and actual[0]["target"] == target and (
            (legacy and target is not None) or (
                not legacy and actual[0]["status"] == ("unknown" if target is None else "resolved")
                and actual[0]["source"] == expression and actual[0]["end_line"] == line
                and actual[0]["end_col"] == end_col
                and actual[0]["version"] == sha256(source).hexdigest()
            )
        )
        comparisons.append({
            "relative_path": "main.py", "caller": caller, "line": line, "col": col,
            "source": expression, "expected_target": target, "historical": history,
            "actual": actual, "passed": passed, "peer_review": "",
        })
    expected_concrete = sum(target is not None for _, _, _, target, _ in expected)
    return {
        "precision": {"correct": correct, "concrete": concrete, "ratio": correct / concrete if concrete else None},
        "recall": {"correct": correct, "expected_concrete": expected_concrete, "ratio": correct / expected_concrete},
        "unknown": {"correct": unknown, "expected_unknown": len(expected) - expected_concrete},
        "comparisons": comparisons,
        "extra": [
            {"location_key": list(key), "actual": actual}
            for key, actual in records.items()
        ],
    }


def sample_output(client, sessions, *, legacy):
    calls_root = EXAMPLES / "calls"
    calls = {path.relative_to(calls_root).as_posix(): path.read_bytes()
             for path in calls_root.rglob("*.py")}
    calls_id = upload_project(client, "issue7-calls", calls)
    task = run_task(client, calls_id, "parse")
    with sessions() as db:
        call_index = read_committed(db, calls_id)
    comparison = compare_calls(call_index, calls, legacy=legacy)
    if legacy:
        return {"index_version": call_index["index_version"], "files": call_index["files"],
                "task": task, "comparison": comparison}

    repeat = run_task(client, calls_id, "parse")
    sync = run_task(client, calls_id, "sync")
    with sessions() as db:
        if call_index != read_committed(db, calls_id):
            raise RuntimeError("重复解析或同步改变了未修改样例的证据")
    flow_paths = {
        "flow.py": EXAMPLES / "flow.py",
        "main.py": ROOT / "examples" / "semester-acceptance" / "main.py",
        "auth.py": ROOT / "examples" / "semester-acceptance" / "auth.py",
        "file_scanner.py": BACKEND / "app" / "parsing" / "file_scanner.py",
    }
    flow_id = upload_project(client, "issue7-flow", {
        name: path.read_bytes() for name, path in flow_paths.items()
    })
    flow_task = run_task(client, flow_id, "parse")
    with sessions() as db:
        flow_index = read_committed(db, flow_id)
    return {
        "columns": "0-based UTF-8 byte offsets, end exclusive; lines are 1-based",
        "calls": {**call_index, "task": task, "repeat_parse": repeat, "repeat_sync": sync},
        "flow": {**flow_index, "task": flow_task},
        "comparison": comparison,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--legacy-baseline", action="store_true", help="导出修复前仅有聚合边的本地实测")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="aicv-issue7-") as workspace:
        temporary = Path(workspace)
        os.environ.update({
            "DATABASE_URL": f"sqlite:///{(temporary / 'issue7.sqlite3').as_posix()}",
            "STORAGE_DIR": str(temporary / "storage"),
            "SECRET_KEY": "issue7-temporary-local-export",
            "LLM_ENABLED": "off",
        })
        from alembic import command
        from alembic.config import Config
        from fastapi.testclient import TestClient
        from sqlalchemy import text
        from app.core.database import SessionLocal, engine
        from app.main import create_app

        config = Config(str(BACKEND / "alembic.ini"))
        config.set_main_option("script_location", (BACKEND / "migrations").as_posix())
        try:
            command.upgrade(config, "head")
            with TestClient(create_app()) as client:
                login = request(client, "POST", "/api/auth/register", json={
                    "email": "issue7@example.com", "password": "issue7-local-review", "nickname": "Reviewer",
                })
                client.headers["Authorization"] = "Bearer " + login["access_token"]
                output = sample_output(client, SessionLocal, legacy=args.legacy_baseline)
            with SessionLocal() as db:
                output["alembic_revision"] = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        finally:
            engine.dispose()
    output["python"] = platform.python_version()
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    scores = output["comparison"]
    print(f"{args.output.resolve()} | {scores['precision']} | {scores['recall']} | {scores['unknown']}")
    if not args.legacy_baseline:
        mismatches = [row["caller"] for row in scores["comparisons"] if not row["passed"]]
        if mismatches or scores["extra"]:
            parser.exit(1, f"固定预期对照失败，待核对调用者 {mismatches}，额外位置 {len(scores['extra'])}\n")


if __name__ == "__main__":
    main()
