"""后台执行源码解析任务。

解析任务同样进入后台线程，按真实步骤更新阶段（排队 → 解析 → 保存 → 结束），
并复用统一的超时监视与失败落库。
"""
import logging
import time

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.analysis_task import AnalysisTask
from app.models.project import Project
from app.services.index_service import IndexService
from app.tasks.common import set_stage, submit_with_timeout

logger = logging.getLogger(__name__)


def run_parse(project_id: int, task_id: int) -> None:
    settings = get_settings()
    if settings.task_demo_delay_seconds > 0:
        time.sleep(settings.task_demo_delay_seconds)

    db = SessionLocal()
    try:
        set_stage(db, task_id, "parsing", 10, "正在解析", "running")

        project = db.get(Project, project_id)
        task = db.get(AnalysisTask, task_id)
        if project is None or task is None:
            raise RuntimeError(f"解析任务或项目不存在 task_id={task_id} project_id={project_id}")

        IndexService(db).parse_full(project, task)

        # parse_full 内部已把 status 置为 success/failed 并提交；这里补齐阶段。
        task = db.get(AnalysisTask, task_id)
        if task is not None and task.status == "success":
            set_stage(db, task_id, "finished", 100, task.message or "解析完成", "success")
        elif task is not None and task.status == "failed":
            set_stage(db, task_id, "failed", 100, task.message or "解析失败", "failed")
        logger.info("后台解析完成 task_id=%s status=%s", task_id, task.status if task else "unknown")
    except Exception as exc:  # noqa: BLE001 - 后台任务需要兜底所有异常并落库
        db.rollback()
        current = db.get(AnalysisTask, task_id)
        if current is not None and current.status == "failed":
            logger.info("后台解析 task_id=%s 已被标记为终止，保留原状态", task_id)
            return
        message = getattr(exc, "message", None) or str(exc) or "解析失败"
        set_stage(db, task_id, "failed", 100, message, "failed")
        logger.exception("后台解析失败 task_id=%s", task_id)
    finally:
        db.close()


def submit_parse(project_id: int, task_id: int) -> None:
    settings = get_settings()
    submit_with_timeout(
        task_id,
        settings.task_timeout_seconds,
        run_parse,
        project_id,
        task_id,
    )
