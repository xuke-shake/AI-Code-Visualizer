from app.models.symbol import Symbol
from app.models.dependency import Dependency
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.responses import fail, request_trace_id, success
from app.models.analysis_task import AnalysisTask
from app.models.user import User
from app.schemas.diagram import AnalysisCreate, AnalysisStartOut, DiagramOut
from app.services.diagram_service import DiagramService
from app.services.function_scope import get_indexed_function
from app.services.index_service import has_current_index
from app.services.project_service import ProjectService
from app.services.task_service import TaskService
from app.services.task_source import project_source
from app.tasks.common import fail_task, set_stage
from app.tasks.analysis_worker import submit_diagram_analysis
from app.core.exceptions import AppException, ConflictException
from app.models.source_file import SourceFile
from sqlalchemy import select


logger = logging.getLogger(__name__)


def _persist_failed_analysis(db: Session, task_id: int, message: str) -> None:
    try:
        db.rollback()
        fail_task(db, task_id, "failed", message)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("failed to persist diagram task failure task_id=%s", task_id)

router = APIRouter(tags=["analysis"])


@router.post("/projects/{project_id}/analysis")
def create_analysis(project_id: int, payload: AnalysisCreate, request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    project_service = ProjectService(db)
    project = project_service.get_owned(current_user, project_id)
    if not has_current_index(project):
        raise ConflictException("当前源码尚未完成解析，请先解析后生成")

    if payload.function_id is not None:
        get_indexed_function(db, project, payload.function_id, payload.source_revision)

    if payload.parameters and "selectedPaths" in payload.parameters:
        selected_paths = payload.parameters.get("selectedPaths")
        if selected_paths is not None:
            if not selected_paths:
                raise AppException("请至少选择一个已解析文件")
            known_paths = set(db.scalars(select(SourceFile.relative_path).where(SourceFile.project_id == project_id)).all())
            if set(selected_paths) - known_paths:
                raise AppException("所选文件不属于项目已解析文件")

    preflight_source = project_source(project)
    user_id = current_user.id

    if payload.mode == "async":
        task = project_service.create_task(current_user, project, "diagram", "图表分析任务已提交，等待后台执行")
        task.request_json = payload.model_dump()
        task.source_json = preflight_source
        task_id = task.id
        db.commit()
        submit_diagram_analysis(
            task_id,
            user_id,
            project_id,
            payload,
            preflight_source,
        )
        data = AnalysisStartOut(task_id=task_id, status="pending", diagram_id=None).model_dump()
        return success(data, trace_id=request_trace_id(request))

    task = project_service.create_task(current_user, project, "diagram", "图表分析任务已创建")
    task.request_json = payload.model_dump()
    task.source_json = preflight_source
    task_id = task.id
    set_stage(db, task_id, "analyzing", 10, "正在准备分析", from_status="pending")
    db.commit()

    try:
        diagram = DiagramService(db).create_analysis(
            user_id, project_id, task_id, payload, expected_source=preflight_source,
        )
    except AppException as exc:
        _persist_failed_analysis(db, task_id, exc.message)
        return JSONResponse(
            status_code=exc.status_code,
            content=fail(
                exc.code,
                exc.message,
                trace_id=request_trace_id(request),
                data={"task_id": task_id, "status": "failed"},
            ),
        )
    except Exception:
        logger.exception(
            "diagram generation failed task_id=%s trace_id=%s",
            task_id,
            request_trace_id(request),
        )
        message = "图表生成失败，请凭任务编号重试或排查"
        _persist_failed_analysis(db, task_id, message)
        return JSONResponse(
            status_code=500,
            content=fail(
                50000,
                message,
                trace_id=request_trace_id(request),
                data={"task_id": task_id, "status": "failed"},
            ),
        )

    task = db.get(AnalysisTask, task_id)
    metadata = task.result_json if task and isinstance(task.result_json, dict) else {}
    data = AnalysisStartOut(
        task_id=task_id,
        status=task.status if task else "success",
        diagram_id=diagram.id,
        generation_mode=metadata.get("generation_mode"),
        quality_status=metadata.get("quality_status"),
        reason=metadata.get("reason"),
    ).model_dump()
    return success(data, trace_id=request_trace_id(request))


@router.get("/analysis/{task_id}")
def get_analysis(task_id: int, request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TaskService(db)
    task = service.get_task(current_user, task_id)
    return success(service.describe(task, detail=True).model_dump(), trace_id=request_trace_id(request))


@router.get("/projects/{project_id}/relationships")
def get_relationships(project_id: int, request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """返回项目的函数清单、函数调用关系与控制流，供验收核对逐条对应原代码。"""
    project = ProjectService(db).get_owned(current_user, project_id)
    if not has_current_index(project):
        raise ConflictException("当前源码尚未完成解析，请先解析后生成")

    source_files = db.scalars(
        select(SourceFile).where(SourceFile.project_id == project_id).order_by(SourceFile.relative_path)
    ).all()
    symbols = db.scalars(
        select(Symbol).where(Symbol.project_id == project_id).order_by(Symbol.file_id, Symbol.start_line)
    ).all()
    deps = db.scalars(
        select(Dependency).where(Dependency.project_id == project_id).order_by(Dependency.id)
    ).all()

    file_by_id = {f.id: f for f in source_files}
    symbol_by_id = {s.id: s for s in symbols}

    functions = [
        {
            "id": s.id,
            "name": s.name,
            "kind": s.kind,
            "qualified_name": s.qualified_name,
            "file": file_by_id[s.file_id].relative_path if s.file_id in file_by_id else None,
            "start_line": s.start_line,
            "end_line": s.end_line,
            "signature": s.signature,
        }
        for s in symbols
        if s.kind in ("function", "method")
    ]

    sites = [
        {
            "id": d.id,
            "caller": symbol_by_id[d.source_symbol_id].qualified_name
            if d.source_symbol_id and d.source_symbol_id in symbol_by_id else None,
            "callee": symbol_by_id[d.target_symbol_id].qualified_name
            if d.target_symbol_id and d.target_symbol_id in symbol_by_id else None,
            "callee_file": file_by_id[d.target_file_id].relative_path
            if d.target_file_id and d.target_file_id in file_by_id else None,
            "source_file": file_by_id[d.source_file_id].relative_path
            if d.source_file_id and d.source_file_id in file_by_id else None,
            "line_number": site["start_line"],
            "start_col": site["start_col"],
            "end_line": site["end_line"],
            "end_col": site["end_col"],
            "code_snippet": site.get("source"),
            "version": site["version"],
            "confidence": float(d.confidence) if d.confidence is not None else None,
            "evidence": site.get("evidence") or site.get("source") or "未知",
            "unknown": not site.get("source") or d.relation_type != "calls" or d.target_symbol_id not in symbol_by_id
            or d.target_file_id not in file_by_id or d.source_file_id not in file_by_id
            or site.get("status") != "resolved" or site["version"] != file_by_id[d.source_file_id].file_hash,
        }
        for d in deps
        if d.relation_type in ("calls", "unknown_call")
        for site in d.call_sites or []
    ]

    flows = [
        {
            "file": f.relative_path,
            "version": (f.control_flow or {}).get("version"),
            "control_flow": f.control_flow,
            "error": f.control_flow_error,
        }
        for f in source_files
    ]

    return success(
        {"functions": functions, "calls": [site for site in sites if not site["unknown"]],
         "unknown_calls": [site for site in sites if site["unknown"]],
         "code_version": project.last_index_version, "control_flows": flows},
        trace_id=request_trace_id(request),
    )
