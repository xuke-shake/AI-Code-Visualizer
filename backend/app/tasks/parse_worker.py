
"""Run parsing with a separate session in the local executor."""
import logging

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.analysis_task import AnalysisTask
from app.models.project import Project
from app.services.index_service import IndexService
from app.tasks.common import TaskStopped, check_deadline, handle_worker_failure, submit_with_timeout

logger = logging.getLogger(__name__)


def run_parse(project_id: int, task_id: int, *, deadline: float) -> None:
    with SessionLocal() as db:
        try:
            check_deadline(deadline)
            task = db.get(AnalysisTask, task_id)
            project = db.get(Project, project_id)
            if task is None or project is None or task.status != "pending":
                raise TaskStopped()
            IndexService(db).parse_full(project, task, deadline=deadline)
        except Exception as exc:
            handle_worker_failure(db, task_id, deadline, exc, "解析失败，请凭任务编号排查")
        finally:
            logger.info("解析任务线程退出 task_id=%s", task_id)


def submit_parse(project_id: int, task_id: int) -> None:
    submit_with_timeout(task_id, get_settings().task_timeout_seconds, run_parse, project_id, task_id)
