
"""Run diagram analysis with a separate session in the local executor."""
import logging
from time import sleep

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.schemas.diagram import AnalysisCreate
from app.services.diagram_service import DiagramService
from app.tasks.common import handle_worker_failure, set_stage, submit_with_timeout

logger = logging.getLogger(__name__)


def run_diagram_analysis(task_id: int, user_id: int, project_id: int, payload: AnalysisCreate,
                         expected_source: dict, *, deadline: float) -> None:
    with SessionLocal() as db:
        try:
            set_stage(db, task_id, "analyzing", 10, "正在准备分析", from_status="pending", deadline=deadline)
            db.commit()
            delay = get_settings().task_demo_delay_seconds
            if delay:
                sleep(delay)
            DiagramService(db).create_analysis(
                user_id, project_id, task_id, payload, expected_source=expected_source, deadline=deadline,
            )
        except Exception as exc:
            handle_worker_failure(db, task_id, deadline, exc, "图表生成失败，请凭任务编号排查")
        finally:
            logger.info("图表任务线程退出 task_id=%s", task_id)


def submit_diagram_analysis(task_id: int, user_id: int, project_id: int, payload: AnalysisCreate,
                            expected_source: dict) -> None:
    submit_with_timeout(task_id, get_settings().task_timeout_seconds, run_diagram_analysis,
                        task_id, user_id, project_id, payload, expected_source)
