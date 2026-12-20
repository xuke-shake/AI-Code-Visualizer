"""Run the fixed corpus through FastAPI with a migrated, temporary SQLite database."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile


LOCATION_FIELDS = ("id", "file", "start_line", "end_line", "symbol", "revision", "sources", "score")
MODEL_COUNTS = ("model_attempts", "model_calls", "model_successes")
MINIMUM_CORRECT_ANSWERS = 12


def data(response):
    response.raise_for_status()
    return response.json()["data"]


def locations(items):
    return [{key: item[key] for key in LOCATION_FIELDS if key in item} for item in items]


class ControlledProvider:
    """Return exact quotes from the submitted context without constructing an SDK."""

    def __init__(self, trace, settings):
        self.trace = trace

    def chat(self, system_prompt, user_prompt, temperature=0.1):
        from app.agents.llm_provider import LLMResult
        from app.parsing.search_terms import GENERAL_TERMS, concepts, keyword_terms, source_terms

        wanted = concepts(keyword_terms(self.trace["question"]))
        statements, citations = [], []
        for item in self.trace["prepared"]:
            code = item["content"]
            lines = code.split("\n")
            anchors = []
            for line, words in source_terms(code).code.items():
                overlap = wanted & concepts(words)
                if overlap:
                    weight = len(overlap - GENERAL_TERMS) * 3 + len(overlap)
                    anchors.append((weight, line))
            if not anchors:
                continue
            line = max(anchors, key=lambda anchor: (anchor[0], -anchor[1]))[1]
            quote = lines[line - 1].strip()[:160]
            if not quote:
                continue
            number = item["id"]
            statements.append(f"已核对该片段中与问题匹配的源码行 [{number}]。")
            citations.append({"id": number, "quote": quote})
        if not citations:
            statements.append("提交的片段中无法定位匹配的源码行。")
        return LLMResult(json.dumps({
            "answer": "\n".join(statements),
            "sufficient_evidence": bool(citations),
            "citations": citations,
        }, ensure_ascii=False))

    def close(self):
        pass


def _matching(items, locator):
    first, last = locator["lines"]
    return [item for item in items if item["file"] == locator["file"]
            and item["start_line"] <= last and first <= item["end_line"]]


def _coverage(items, locator):
    first, last = locator["lines"]
    relevant = _matching(items, locator)
    return all(any(item["start_line"] <= line <= item["end_line"] for item in relevant)
               for line in range(first, last + 1))


def _judge(row, case, model_ready, controlled):
    expected = case["must_have_evidence"]
    issues = row["issues"]
    if not (row["history_restored"] and row["history_listed"]):
        issues.append("历史详情或列表回读未通过")
    if row["sent_chars"] > row["context_budget"]:
        issues.append("实际送模上下文超过字符预算")

    if expected and model_ready:
        if row["status"] != "answered" or not row["citation_ids"]:
            issues.append("有依据题未保存为带引用的已回答记录")
        if any(row[key] != 1 for key in MODEL_COUNTS):
            issues.append("模型初始化、调用、返回次数应各为 1")
        submitted = {item.get("id"): item for item in row["sent_evidence"]}
        locators = ("file", "start_line", "end_line", "revision")
        if row["citation_ids"] != [item.get("id") for item in row["evidence"]] or any(
            item.get("id") not in submitted
            or any(item.get(key) != submitted[item["id"]].get(key) for key in locators) for item in row["evidence"]
        ):
            issues.append("保存的引用与实际发送的证据不一致")
        for locator in case.get("required_context", []):
            in_candidates = _coverage(row["retrieval"], locator)
            in_context = _coverage(row["sent_evidence"], locator)
            row["coverage_checks"].append({
                **locator, "in_candidates": in_candidates, "in_sent_context": in_context,
            })
            if not in_context:
                stage = "预算裁剪" if in_candidates else "候选选择"
                issues.append(f"{stage}缺少 {locator['file']}:{'-'.join(map(str, locator['lines']))}")
        for pair in case.get("context_precedence", []):
            first = _matching(row["sent_evidence"], pair["first"])
            later = _matching(row["sent_evidence"], pair["later"])
            ordered = bool(first) and (not later or first[0]["id"] < later[0]["id"])
            row["precedence_checks"].append({
                **pair, "first_ids": [item["id"] for item in first],
                "later_ids": [item["id"] for item in later], "passed": ordered,
            })
            if not ordered:
                issues.append("实际上下文中的检测实现排序未通过")
    elif expected:
        if row["status"] != "failed" or not row["retrieval"] or any(row[key] for key in MODEL_COUNTS):
            issues.append("无可用模型时的取证或配置状态异常")
    elif (row["status"] != "insufficient_evidence" or row["citation_ids"] or row["evidence"]
          or not (row["answer"] and row["reason"])):
        issues.append("证据不足题未以空引用明确拒答")
    elif controlled and any(row[key] for key in MODEL_COUNTS):
        issues.append("证据不足题不应触发模型")

    row["verdict"] = "failed" if issues else "pending" if expected and not controlled else "passed"


def new_report(controlled):
    return {
        "mode": "controlled" if controlled else "real",
        "verdict": "failed", "exit_code": 1, "failure_summary": [],
        "real_model_acceptance": "pending", "rows": [], "diagnostic_rows": [],
        **dict.fromkeys(MODEL_COUNTS, 0),
    }


def _finish_report(report, required_refusals, *, controlled, model_ready):
    rows = report["rows"]
    report["protocol_valid_supported"] = sum(
        row["status"] == "answered" and not row["issues"] for row in rows
    )
    report["explicit_refusals"] = sum(
        row["status"] == "insufficient_evidence" and row["verdict"] == "passed" for row in rows
    )
    if controlled:
        if not report["failure_summary"]:
            report.update(verdict="passed", exit_code=0)
        return

    report["minimum_correct_with_valid_citations"] = MINIMUM_CORRECT_ANSWERS
    if not model_ready:
        if not report["failure_summary"]:
            report.update(verdict="pending", exit_code=2)
        return

    history_ok = (
        report["history_records"] == len(rows)
        and report["diagnostic_history_records"] == len(report["diagnostic_rows"])
        and report.get("total_history_records") == len(rows) + len(report["diagnostic_rows"])
    )
    if not history_ok or report["explicit_refusals"] != required_refusals:
        return
    if report["protocol_valid_supported"] >= MINIMUM_CORRECT_ANSWERS:
        report.update(verdict="pending", exit_code=2)
    elif report["model_attempts"] and not report["model_successes"]:
        report.update(verdict="pending", exit_code=2, pending_reason="真实模型未成功返回，请查看各题原因")
    else:
        report["failure_summary"].append(
            f"通过状态、证据与引用校验的有依据题不足 {MINIMUM_CORRECT_ANSWERS} 道"
        )


def run(client, archive, definitions, *, controlled):
    from app.api import qa
    from app.core.config import get_settings

    settings = get_settings()
    model_ready = settings.llm_model_enabled and bool(settings.llm_base_url.strip() and settings.llm_model.strip())
    report = new_report(controlled)
    report.update(
        llm_mode="controlled" if controlled else settings.llm_enabled,
        llm_configured=None if controlled else model_ready,
        llm_model_enabled=settings.llm_model_enabled,
        pending_reason=("固定回包只核验取证、状态、引用协议与历史回读" if controlled
                        else "等待人工结合实际回答与引用评分" if model_ready
                        else "缺少已启用的模型配置或可用 LLM_API_KEY"),
        source_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
    )
    with ZipFile(archive) as source:
        report["file_count"] = len(source.namelist())

    trace = {}
    original_search, original_prepare, original_provider = qa.search_code, qa.prepare_context, qa.LLMProvider

    def search(*args, **kwargs):
        hits = original_search(*args, **kwargs)
        trace["retrieval"] = locations(hits)
        return hits

    def prepare(*args, **kwargs):
        evidence, rendered = original_prepare(*args, **kwargs)
        trace.update(prepared=evidence, formatted=rendered)
        return evidence, rendered

    class ObservedProvider:
        def __init__(self, settings):
            trace["model_attempts"] += 1
            self.provider = ControlledProvider(trace, settings) if controlled else original_provider(settings=settings)

        def chat(self, system_prompt, user_prompt, temperature=0.1):
            trace["model_calls"] += 1
            expected_prompt = f"问题：{trace['question']}\n\n代码证据：\n{trace['formatted']}"
            if user_prompt != expected_prompt:
                raise ValueError("无法对照准备的证据与模型收到的证据")
            trace.update(sent_evidence=locations(trace["prepared"]), sent_chars=len(trace["formatted"]))
            result = self.provider.chat(system_prompt, user_prompt, temperature=temperature)
            trace["model_successes"] += 1
            return result

        def close(self):
            self.provider.close()

    token = data(client.post("/api/auth/register", json={
        "email": "issue8@example.com", "password": "fixture-password", "nickname": "Issue 8",
    }))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    with archive.open("rb") as source:
        upload = data(client.post("/api/uploads", headers=headers, files={
            "file": (archive.name, source, "application/zip"),
        }))
    project = data(client.post("/api/projects", headers=headers, json={
        "name": "Issue 8", "source_type": "zip", "upload_id": upload["upload_id"],
    }))["project"]
    project_url = f"/api/projects/{project['id']}"
    task = data(client.post(f"{project_url}/parse", headers=headers, json={"mode": "sync"}))
    if task["status"] != "success":
        report["failure_summary"].append("固定源码解析未成功")
        return report
    revision = data(client.get(project_url, headers=headers))["last_index_version"]
    report["source_revision"] = revision

    cases = definitions["supported_questions"] + definitions["insufficient_questions"]
    diagnostics = definitions.get("diagnostic_questions", [])
    with patch.multiple(qa, LLMProvider=ObservedProvider, search_code=search, prepare_context=prepare):
        for case in cases + diagnostics:
            text = case["question"]
            trace.clear()
            trace.update(dict.fromkeys(MODEL_COUNTS, 0), question=text, retrieval=[], sent_evidence=[], sent_chars=0)
            row = {
                "question_id": case["id"], "question": text, "status": "request_error",
                "answer": "", "reason": None, "citation_ids": [], "evidence": [],
                "record_id": None, "source_revision": None, "history_restored": False, "history_listed": False,
                "coverage_checks": [], "precedence_checks": [], "issues": [],
                "context_budget": settings.llm_max_context_chars,
            }
            try:
                record = data(client.post(f"{project_url}/questions", headers=headers, json={"question": text}))
                row.update(
                    record_id=record["id"], status=record["status"], answer=record["answer"],
                    reason=record["reason"], source_revision=record["source_revision"],
                    citation_ids=record.get("citation_ids", []), evidence=locations(record["evidence"]),
                )
                if record["source_revision"] != revision or record["question"] != text:
                    row["issues"].append("问答记录的版本或题面不一致")
                restored = data(client.get(f"/api/questions/{record['id']}", headers=headers))
                row["history_restored"] = record == restored
            except Exception as exc:
                row["issues"].append(f"提问或历史详情接口异常（{type(exc).__name__}）")
            row.update({key: trace[key] for key in MODEL_COUNTS + ("retrieval", "sent_evidence", "sent_chars")})
            target = report["diagnostic_rows"] if case in diagnostics else report["rows"]
            target.append(row)

    try:
        history = data(client.get(f"{project_url}/questions", headers=headers))
        ids = {item["id"] for item in history}
        report["total_history_records"] = len(history)
        if len(history) != len(cases) + len(diagnostics):
            report["failure_summary"].append("历史列表总数与题目总数不一致")
    except Exception as exc:
        ids = set()
        report["failure_summary"].append(f"历史列表接口异常（{type(exc).__name__}）")

    for field, group, history_key in (
        ("rows", cases, "history_records"), ("diagnostic_rows", diagnostics, "diagnostic_history_records"),
    ):
        for row, case in zip(report[field], group, strict=True):
            row["history_listed"] = row["record_id"] in ids
            _judge(row, case, model_ready or controlled, controlled)
            report["failure_summary"].extend(f"{case['id']} {issue}" for issue in row["issues"])
        report[history_key] = sum(row["history_restored"] and row["history_listed"] for row in report[field])

    report.update({key: sum(row[key] for row in report["rows"]) for key in MODEL_COUNTS})
    report["diagnostic_model_counts"] = {
        key: sum(row[key] for row in report["diagnostic_rows"]) for key in MODEL_COUNTS
    }
    report["statuses"] = dict(Counter(row["status"] for row in report["rows"]))
    report["controlled_model_calls"] = report["model_calls"] if controlled else 0
    _finish_report(report, len(definitions["insufficient_questions"]), controlled=controlled, model_ready=model_ready)
    return report


def write_report(output, report):
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for row in report["rows"] + report["diagnostic_rows"]:
        print(f"{row['question_id']} {row['verdict']} {row['status']} "
              f"候选 {len(row['retrieval'])}，送模 {len(row['sent_evidence'])}，引用 {row['citation_ids']}，"
              f"历史 {'通过' if row['history_restored'] and row['history_listed'] else '失败'}")
    print(f"总结果 {report['verdict']}，输出 {output}")
    if report["failure_summary"]:
        print("\n".join(report["failure_summary"]))
    if report["verdict"] == "pending":
        print(report["pending_reason"])
    return report["exit_code"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--controlled", action="store_true", help="Use local source quotes to verify the citation protocol.")
    args = parser.parse_args(argv)
    directory = Path(__file__).resolve().parent
    output = args.output.resolve()
    backend = directory.parents[1] / "backend"
    report = new_report(args.controlled)

    os.chdir(backend)
    sys.path.insert(0, str(backend))
    try:
        definitions = json.loads((directory / "qa_acceptance.json").read_text(encoding="utf-8"))
        supported = definitions["supported_questions"]
        insufficient = definitions["insufficient_questions"]
        if len(supported) != 15 or len(insufficient) != 5 or not (
            all(item["must_have_evidence"] is True for item in supported)
            and all(item["must_have_evidence"] is False for item in insufficient)
        ):
            report["failure_summary"].append("固定题集应包含 15 道有依据题和 5 道证据不足题")
            return write_report(output, report)
        with TemporaryDirectory(prefix="issue8-acceptance-") as temporary:
            root = Path(temporary)
            os.environ.update({
                "APP_ENV": "test", "DATABASE_URL": f"sqlite:///{(root / 'acceptance.sqlite3').as_posix()}",
                "STORAGE_DIR": str(root / "storage"), "SECRET_KEY": "issue8-test-only",
            })
            if args.controlled:
                os.environ.update({"LLM_ENABLED": "model", "LLM_API_KEY": "local-only",
                                   "LLM_BASE_URL": "http://127.0.0.1:1", "LLM_MODEL": "local-only"})
            subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
            from fastapi.testclient import TestClient

            from app.core.database import engine
            from app.main import app

            try:
                with TestClient(app) as client:
                    report = run(client, directory / "qa_source.zip", definitions, controlled=args.controlled)
            finally:
                engine.dispose()
    except Exception as exc:
        report["failure_summary"].append(f"验收准备或执行流程异常（{type(exc).__name__}）")
        report.update(verdict="failed", exit_code=1)
    return write_report(output, report)


if __name__ == "__main__":
    sys.exit(main())
