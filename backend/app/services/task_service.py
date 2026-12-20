
import re

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictException, ForbiddenException, NotFoundException
from app.models.analysis_task import AnalysisTask
from app.models.diagram import Diagram
from app.models.project import Project
from app.models.source_file import SourceFile
from app.models.user import User
from app.schemas.diagram import AnalysisCreate
from app.schemas.task import ParseRequest, TaskOut
from app.services.index_service import has_current_index
from app.services.task_source import same_source, usable_parse_source
from app.tasks.common import ACTIVE_STATUSES, TIMEOUT_PENDING_MESSAGE, timeout_pending, update_task


class TaskService:
    def __init__(self, db: Session):
        self.db = db

    def get_task(self, user: User, task_id: int) -> AnalysisTask:
        task = self.db.get(AnalysisTask, task_id)
        if not task:
            raise NotFoundException("任务不存在")
        project = self.db.get(Project, task.project_id)
        if not project or (user.role != "admin" and project.owner_id != user.id):
            raise ForbiddenException("无权访问该任务")
        return task

    def describe(self, task: AnalysisTask, *, detail: bool = False) -> TaskOut:
        result = TaskOut.model_validate(task)
        result.timeout_pending = timeout_pending(task.id, task.status)
        if result.timeout_pending:
            result.message = TIMEOUT_PENDING_MESSAGE
        metadata = result.result_json or {}
        diagram_id = metadata.get("diagram_id")
        if task.task_type == "diagram" and type(diagram_id) is int:
            result.diagram_id = diagram_id
            if detail and not metadata.get("code_version"):
                diagram = self.db.get(Diagram, diagram_id)
                if diagram and diagram.project_id == task.project_id:
                    # 旧图的节点映射可能存有真实索引版本，也可能只有单文件哈希。
                    versions = {
                        item.get("code_version") for item in (diagram.node_mapping_json or {}).values()
                        if isinstance(item, dict) and isinstance(item.get("code_version"), str)
                    }
                    if len(versions) == 1:
                        version = versions.pop()
                        if re.fullmatch(r"(?:upload:\d+:v3:|git:v3:)[0-9a-f]{32}", version):
                            result.result_json = {**metadata, "code_version": version}
        if detail:
            payload, reason = self._retry_request(task)
            result.can_retry = payload is not None
            result.retry_reason = reason
        return result

    def create_retry(self, original: AnalysisTask) -> tuple[AnalysisTask, AnalysisCreate | ParseRequest]:
        # SQLite 串行化这次条件写。持锁读取当前来源和进行中的重试，再提交新任务。
        if original.status != "failed" or not update_task(self.db, original.id, ("failed",), status="failed"):
            raise ConflictException("只有失败、超时或中断的任务可以重试")
        self.db.refresh(original)
        payload, reason = self._retry_request(original)
        if payload is None:
            raise ConflictException(reason)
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
            source_json=original.source_json,
        )
        self.db.add(new_task)
        self.db.flush()
        return new_task, payload

    def _retry_request(self, task: AnalysisTask) -> tuple[AnalysisCreate | ParseRequest | None, str | None]:
        if task.status != "failed" or task.stage not in {"failed", "timeout", "interrupted"}:
            return None, "只有失败、超时或中断的任务可以重试"
        if task.task_type not in {"diagram", "parse"}:
            return None, "该任务类型不支持重试"
        action = "重新解析" if task.task_type == "parse" else "重新提交分析"
        if not task.request_json:
            return None, f"原始请求未记录，请{action}"
        if not task.source_json or not task.source_json.get("repository_id"):
            return None, f"原源码来源未记录，请{action}"
        project = self.db.get(Project, task.project_id, populate_existing=True)
        if project is None or not same_source(project, task.source_json):
            return None, f"原源码版本或来源已变化，请{action}"
        if task.task_type == "diagram" and (
            not has_current_index(project)
            or self.db.scalar(select(SourceFile.id).where(SourceFile.project_id == project.id).limit(1)) is None
        ):
            return None, "原代码索引版本不可用，请重新解析后提交分析"
        if task.task_type == "parse" and not usable_parse_source(project, task.source_json):
            return None, "原源码来源无法确认或已不可用，请重新解析"
        retry_id = self.db.scalar(
            select(AnalysisTask.id).where(AnalysisTask.retry_of == task.id, AnalysisTask.status.in_(ACTIVE_STATUSES)).limit(1)
        )
        if retry_id is not None:
            return None, f"重试任务 #{retry_id} 正在进行"
        request_type = AnalysisCreate if task.task_type == "diagram" else ParseRequest
        try:
            return request_type.model_validate(task.request_json), None
        except ValidationError:
            return None, f"原始请求不可用，请{action}"

    def latest_task_for_project(self, user: User, project_id: int, task_type: str | None = None) -> AnalysisTask | None:
        stmt = select(AnalysisTask).where(AnalysisTask.project_id == project_id).order_by(
            AnalysisTask.created_at.desc(), AnalysisTask.id.desc(),
        )
        if task_type:
            stmt = stmt.where(AnalysisTask.task_type == task_type)
        task = self.db.scalar(stmt.limit(1))
        if task:
            self.get_task(user, task.id)
        return task

    def list_tasks(
        self,
        user: User,
        project_id: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[AnalysisTask], int]:
        filters = [AnalysisTask.user_id == user.id]
        if project_id is not None:
            filters.append(AnalysisTask.project_id == project_id)
        stmt = (
            select(AnalysisTask).where(*filters)
            .order_by(AnalysisTask.created_at.desc(), AnalysisTask.id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        )
        items = list(self.db.scalars(stmt))
        total = int(self.db.scalar(select(func.count()).select_from(AnalysisTask).where(*filters)) or 0)
        return items, total
