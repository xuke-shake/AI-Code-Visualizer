
import json

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session
from starlette.responses import StreamingResponse

from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.responses import request_trace_id, success
from app.models.user import User
from app.schemas.diagram import AnalysisCreate
from app.services.task_service import TaskService
from app.tasks.analysis_worker import submit_diagram_analysis
from app.tasks.parse_worker import submit_parse

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("")
def list_tasks(
    request: Request,
    project_id: int | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    service = TaskService(db)
    items, total = service.list_tasks(current_user, project_id, page, page_size)
    data = {
        "items": [service.describe(item).model_dump() for item in items],
        "total": total,
        "page": page,
        "page_size": page_size,
    }
    return success(data, trace_id=request_trace_id(request))


@router.get("/{task_id}")
def get_task(task_id: int, request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TaskService(db)
    task = service.get_task(current_user, task_id)
    return success(service.describe(task, detail=True).model_dump(), trace_id=request_trace_id(request))


@router.post("/{task_id}/retry")
def retry_task(task_id: int, request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TaskService(db)
    original = service.get_task(current_user, task_id)
    new_task, payload = service.create_retry(original)
    task_id, project_id, user_id = new_task.id, new_task.project_id, new_task.user_id
    source = new_task.source_json
    data = service.describe(new_task).model_dump()
    db.commit()
    if isinstance(payload, AnalysisCreate):
        submit_diagram_analysis(task_id, user_id, project_id, payload, source)
    else:
        submit_parse(project_id, task_id)
    return success(data, trace_id=request_trace_id(request))


@router.get("/{task_id}/events")
def task_events(task_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TaskService(db)
    task = service.describe(service.get_task(current_user, task_id))
    payload = {
        "task_id": task.id,
        "project_id": task.project_id,
        "type": task.task_type,
        "status": task.status,
        "progress": task.progress,
        "stage": task.stage,
        "message": task.message,
        "timeout_pending": task.timeout_pending,
        "updated_at": (task.finished_at or task.created_at).isoformat(),
    }
    return StreamingResponse(
        iter([f"event: task_snapshot\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"]),
        media_type="text/event-stream",
    )
