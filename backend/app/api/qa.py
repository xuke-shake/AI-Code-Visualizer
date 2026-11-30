import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.llm_provider import LLMProvider
from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.responses import request_trace_id, success
from app.models.project import Project
from app.models.qa_record import QARecord
from app.models.user import User
from app.services.project_service import ProjectService
from app.services.semantic_search import build_semantic_index, search_code

router = APIRouter(tags=["code-qa"])
logger = logging.getLogger(__name__)


class AskPayload(BaseModel):
    question: str = Field(min_length=2, max_length=4000)


def _record_out(record: QARecord) -> dict:
    return {"id": record.id, "project_id": record.project_id, "question": record.question,
            "answer": record.answer, "status": record.status, "reason": record.reason,
            "source_revision": record.source_revision, "functions": record.functions_json or [],
            "evidence": record.evidence_json or [], "created_at": record.created_at.isoformat()}


@router.post("/projects/{project_id}/questions")
def ask_project(project_id: int, payload: AskPayload, request: Request,
                db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    project = ProjectService(db).get_owned(current_user, project_id)
    record = QARecord(project_id=project_id, user_id=current_user.id, question=payload.question,
                      answer="", status="failed", source_revision=project.last_index_version,
                      functions_json=[], evidence_json=[])
    try:
        if project.status != "ready" or not project.last_index_version:
            raise ValueError("当前源码尚未完成解析")
        build_semantic_index(db, project)
        evidence = search_code(db, project, payload.question)
        if not evidence:
            record.answer = "未找到足以回答该问题的代码依据。"
            record.status = "insufficient_evidence"
            record.reason = "当前索引中没有匹配的代码片段"
        else:
            provider = LLMProvider()
            try:
                formatted = "\n\n".join(f"[{i+1}] {e['file']}:{e['start_line']}-{e['end_line']}\n{e['content']}" for i, e in enumerate(evidence))
                result = provider.chat(
                    "你是代码问答助手。只依据给出的代码回答。每项结论必须使用 [编号] 引用证据；证据不足时明确说不足，不得推测。",
                    f"问题：{payload.question}\n\n代码证据：\n{formatted}", temperature=0.1)
            finally:
                provider.close()
            if not result.content:
                raise RuntimeError("模型返回了空回答")
            record.answer = result.content
            record.status = "answered"
            record.evidence_json = evidence
            record.functions_json = sorted({e["symbol"] for e in evidence if e.get("symbol")})
    except Exception as exc:
        db.rollback()
        record = QARecord(project_id=project_id, user_id=current_user.id, question=payload.question,
                          answer="无法生成回答。", status="failed", reason=str(exc),
                          source_revision=project.last_index_version, functions_json=[], evidence_json=[])
    db.add(record)
    db.commit()
    db.refresh(record)
    return success(_record_out(record), trace_id=request_trace_id(request))


@router.get("/projects/{project_id}/questions")
def list_project_questions(project_id: int, request: Request, db: Session = Depends(get_db),
                           current_user: User = Depends(get_current_user)):
    ProjectService(db).get_owned(current_user, project_id)
    records = db.scalars(select(QARecord).where(QARecord.project_id == project_id,
                           QARecord.user_id == current_user.id).order_by(QARecord.created_at.desc()).limit(100)).all()
    return success([_record_out(item) for item in records], trace_id=request_trace_id(request))


@router.get("/questions/{record_id}")
def get_question(record_id: int, request: Request, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_user)):
    record = db.scalar(select(QARecord).where(QARecord.id == record_id, QARecord.user_id == current_user.id))
    if record is None:
        raise HTTPException(status_code=404, detail="问答记录不存在")
    ProjectService(db).get_owned(current_user, record.project_id)
    return success(_record_out(record), trace_id=request_trace_id(request))
