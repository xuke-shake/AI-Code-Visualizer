import asyncio
import json
from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session
from starlette.responses import StreamingResponse
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppException, NotFoundException
from app.core.responses import request_trace_id, success
from app.models.analysis_task import AnalysisTask
from app.models.project import Project
from app.models.user import User
from app.schemas.diagram import AnalysisCreate
from app.schemas.task import TaskOut
from app.services.task_service import TaskService
from app.tasks.analysis_worker import submit_diagram_analysis

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("")
def list_tasks(
    request: Request,
    project_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    items, total = TaskService(db).list_tasks(current_user, project_id, page, page_size)
    data = {
        "items": [TaskOut.model_validate(item).model_dump() for item in items],
        "total": total,
        "page": page,
        "page_size": page_size,
    }
    return success(data, trace_id=request_trace_id(request))


@router.get("/{task_id}")
def get_task(task_id: int, request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    task = TaskService(db).get_task(current_user, task_id)
    return success(TaskOut.model_validate(task).model_dump(), trace_id=request_trace_id(request))


@router.post("/{task_id}/retry")
def retry_task(task_id: int, request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    original = TaskService(db).get_task(current_user, task_id)
    if original.task_type != "diagram":
        raise AppException("当前仅支持重试图表分析任务")
    if not original.request_json:
        raise AppException("该任务缺少原始请求，无法重试，请重新发起分析")

    project = db.get(Project, original.project_id)
    if project is None:
        raise NotFoundException("项目不存在")

    payload = AnalysisCreate(**original.request_json)
    new_task = AnalysisTask(
        project_id=original.project_id,
        user_id=original.user_id,
        task_type=original.task_type,
        status="pending",
        stage="queued",
        progress=0,
        message="重试任务已提交，等待后台执行",
        retry_of=original.id,
        request_json=original.request_json,
    )
    db.add(new_task)
    db.flush()
    new_task_id = new_task.id
    db.commit()

    preflight_source = (project.last_index_version, project.repository.upload_id if project.repository else None)
    submit_diagram_analysis(new_task_id, current_user.id, project.id, payload, preflight_source)

    return success(TaskOut.model_validate(new_task).model_dump(), trace_id=request_trace_id(request))


@router.get("/{task_id}/events")
def task_events(task_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    task = TaskService(db).get_task(current_user, task_id)

    async def event_stream():
        payload = {
            "task_id": task.id,
            "project_id": task.project_id,
            "type": task.task_type,
            "status": task.status,
            "progress": task.progress,
            "stage": task.task_type,
            "message": task.message,
            "updated_at": (task.finished_at or task.created_at).isoformat(),
        }
        # This endpoint is a single authenticated snapshot, not a persistent
        # real-time stream.  The explicit event name keeps that contract clear.
        yield "event: task_snapshot\n"
        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        await asyncio.sleep(0.01)

    return StreamingResponse(event_stream(), media_type="text/event-stream")
