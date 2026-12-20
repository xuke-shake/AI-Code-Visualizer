import logging
from app.agents.qa_proof import complete_call, timed_answer
from app.agents.qa_branches import validate_branches
from app.services.qa_scope import scoped_evidence
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import StringConstraints
from sqlalchemy import exists, select, update
from sqlalchemy.orm import Session

from app.agents.llm_provider import LLMProvider, ModelTimeoutError
from app.agents.qa_answer import InvalidAnswer, SYSTEM_PROMPT, prepare_context, read_answer
from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.exceptions import AppException, ConflictException
from app.core.database import get_db
from app.core.responses import request_trace_id, success
from app.models.project import Project
from app.models.qa_record import QARecord
from app.models.user import User
from app.schemas.function_scope import FunctionScopeRequest
from app.services.function_scope import get_indexed_function
from app.services.index_service import has_current_index, lock_current_index
from app.services.project_service import ProjectService
from app.services.semantic_search import FUNCTION_TYPES, build_semantic_index, search_code

router = APIRouter(tags=["code-qa"])
logger = logging.getLogger(__name__)


class AskPayload(FunctionScopeRequest):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=4000)]


def _record_out(record: QARecord) -> dict:
    context = record.functions_json if isinstance(record.functions_json, dict) else {}
    evidence = record.evidence_json or []
    functions = {}
    for item in evidence:
        if item.get("kind") in FUNCTION_TYPES and item.get("symbol"):
            key = (item["file"], item["symbol_start_line"], item["symbol_end_line"], item["symbol"])
            functions[key] = {
                "file": key[0], "start_line": key[1], "end_line": key[2], "symbol": key[3],
            }
    from app.agents.qa_facts import safe_refusal
    answer = record.answer
    inference = context.get("inference")
    if record.status == "insufficient_evidence" and not safe_refusal(answer):
        answer = "证据不足，原回答未通过核验。"
        inference = dict(inference or {}, invalid_answer=True)
    return {"id": record.id, "project_id": record.project_id, "question": record.question,
            "answer": answer, "status": record.status, "reason": record.reason,
            "source_revision": record.source_revision, "functions": context.get("names", []) if context else record.functions_json or [],
            "function_id": context.get("function_id"), "inference": inference,
            "retrieval": context.get("retrieval", evidence),
            "function_locations": [functions[key] for key in sorted(functions)],
            "citation_ids": [item["id"] for item in evidence if "id" in item],
            "evidence": evidence, "created_at": record.created_at.isoformat()}


def _answer(record: QARecord, evidence: list[dict], formatted: str, trace_id: str, info: dict) -> None:
    if not evidence:
        record.answer = "未找到足以回答该问题的代码依据。"
        record.status = "insufficient_evidence"
        record.reason = "当前源码中没有可提交的足够证据"
        return

    settings = get_settings()
    if not settings.llm_model_enabled or not (settings.llm_base_url.strip() and settings.llm_model.strip()):
        record.reason = {
            "off": "模型已关闭，启用模型后可以生成文字回答",
            "rule": "当前为规则模式，未启用问答模型",
        }.get(settings.llm_enabled, "模型配置缺失，请检查模型地址、名称及 API 密钥")
        return

    provider = None
    try:
        provider = LLMProvider(settings=settings)
        info.update(mode="model", requested=settings.llm_model, api=settings.llm_api_format,
                    temperature=0.1 if settings.llm_api_format == "chat_completions" else None,
                    max_tokens=settings.llm_max_output_tokens)
        result = timed_answer(provider, info,
            SYSTEM_PROMPT, f"问题：{record.question}\n\n代码证据：\n{formatted}", temperature=0.1,
        )
        reported = getattr(result, "reported_model", None)
        info.update(completed=True, reported=reported if isinstance(reported, str) else None)
        answer, sufficient, cited = read_answer(result.content, evidence, record.source_revision)
        record.answer = answer
        if sufficient:
            answer, cited = complete_call(record.question, answer, cited, evidence, record.source_revision, info)
            record.answer = answer
            info["branch_check"] = validate_branches(record.question, answer, cited, info.setdefault("claim_checks", []))
            record.status = "answered"
            record.evidence_json = cited
            record.functions_json = sorted({
                item["symbol"] for item in cited if item["kind"] in FUNCTION_TYPES and item["symbol"]
            })
        else:
            record.status = "insufficient_evidence"
            record.reason = "模型判断当前代码证据不足"
    except InvalidAnswer as exc:
        info["invalid_answer"] = True
        info["failure_kind"] = "invalid_refusal" if "拒答" in str(exc) else "invalid_answer"
        if any(c["status"] == "contradicted" for c in info.get("claim_checks", [])):
            info["branch_check"] = "contradicted"
        record.answer = "无法生成回答。"
        logger.warning("问答模型响应未通过校验 project_id=%s trace_id=%s reason=%s",
                       record.project_id, trace_id, exc)
        record.reason = str(exc)
    except (ModelTimeoutError, TimeoutError):
        logger.exception("问答模型超时 project_id=%s trace_id=%s", record.project_id, trace_id)
        info["failure_kind"] = "timeout"
        record.reason = "模型调用超时，请稍后重试"
    except Exception:
        logger.exception("问答模型调用失败 project_id=%s trace_id=%s", record.project_id, trace_id)
        record.reason = "模型暂时不可用，请稍后重试"
    finally:
        if provider is not None:
            try:
                provider.close()
            except Exception:
                logger.warning("关闭问答模型连接失败 trace_id=%s", trace_id, exc_info=True)


@router.post("/projects/{project_id}/questions")
def ask_project(project_id: int, payload: AskPayload, request: Request,
                db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    project = ProjectService(db).get_owned(current_user, project_id)
    owner_id, project_created_at = project.owner_id, project.created_at
    user_created_at = current_user.created_at
    record = QARecord(project_id=project_id, user_id=current_user.id, question=payload.question,
                      answer="无法生成回答。", status="failed", source_revision=project.last_index_version,
                      functions_json=[], evidence_json=[])
    trace_id = request_trace_id(request)
    evidence = []
    info = dict(mode="unavailable", completed=False)
    if not has_current_index(project):
        if payload.function_id is not None:
            raise ConflictException("当前源码尚未完成解析，请重新解析后选择函数")
        record.reason = "当前源码尚未完成解析或索引已失效，请先解析项目"
    else:
        try:
            if not lock_current_index(db, project):
                record.reason = "取证期间源码已变化，请在解析完成后重新提问"
                db.rollback()
            else:
                function = (get_indexed_function(db, project, payload.function_id, payload.source_revision)
                            if payload.function_id is not None else None)
                build_semantic_index(db, project)
                hits = search_code(db, project, payload.question, function=function)
                hits, locate = scoped_evidence(db, project, payload.question, function, hits)
                evidence, formatted = prepare_context(hits, record.source_revision, get_settings().llm_max_context_chars)
                # Commit the reusable vector index and release database resources before generation.
                db.commit()
        except AppException:
            db.rollback()
            raise
        except Exception:
            db.rollback()
            logger.exception("问答取证失败 project_id=%s trace_id=%s", project_id, trace_id)
            record.reason = "读取源码证据失败，请重新解析后重试"
        if record.reason is None:
            if locate and evidence:
                first = evidence[0]
                record.answer = f"{first['symbol']} 定义在 {first['file']} 第 {first['symbol_start_line']} 行 [1]。"
                record.status, record.evidence_json, record.functions_json = "answered", evidence, [first["symbol"]]
                info["mode"] = "index"
            else:
                if not evidence:
                    info["mode"] = "no_evidence"
                _answer(record, evidence, formatted, trace_id, info)
    record.functions_json = dict(names=record.functions_json, function_id=payload.function_id,
                                 inference=info, retrieval=evidence)

    # A replacement ZIP preserves project identity. A removed and recreated
    # SQLite row may have the same numeric id, but must never receive this answer.
    active_user = exists(select(User.id).where(
        User.id == record.user_id, User.created_at == user_created_at, User.status == "normal",
    ))
    guard = db.execute(
        update(Project)
        .where(Project.id == project_id, Project.owner_id == owner_id,
               Project.created_at == project_created_at, active_user)
        .values(updated_at=Project.updated_at)
        .execution_options(synchronize_session=False)
    )
    if guard.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="项目或账号在问答期间已发生变化，请重新打开后提问")
    db.add(record)
    db.commit()
    db.refresh(record)
    return success(_record_out(record), trace_id=trace_id)


@router.get("/projects/{project_id}/questions")
def list_project_questions(project_id: int, request: Request, db: Session = Depends(get_db),
                           current_user: User = Depends(get_current_user)):
    ProjectService(db).get_owned(current_user, project_id)
    records = db.scalars(select(QARecord).where(QARecord.project_id == project_id,
                           QARecord.user_id == current_user.id).order_by(
                               QARecord.created_at.desc(), QARecord.id.desc(),
                           ).limit(100)).all()
    return success([_record_out(item) for item in records], trace_id=request_trace_id(request))


@router.get("/questions/{record_id}")
def get_question(record_id: int, request: Request, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_user)):
    record = db.scalar(select(QARecord).where(QARecord.id == record_id, QARecord.user_id == current_user.id))
    if record is None:
        raise HTTPException(status_code=404, detail="问答记录不存在")
    ProjectService(db).get_owned(current_user, record.project_id)
    return success(_record_out(record), trace_id=request_trace_id(request))
