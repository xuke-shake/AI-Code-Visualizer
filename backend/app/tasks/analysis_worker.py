"""后台执行图表分析任务。

在独立线程中运行，使用自己的数据库会话，按真实执行步骤更新任务的
阶段（排队 → 分析 → 保存 → 结束）与状态，并把失败原因写回任务记录。
"""
import logging
import time

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.analysis_task import AnalysisTask
from app.schemas.diagram import AnalysisCreate
from app.services.diagram_service import DiagramService
from app.tasks.common import set_stage, submit_with_timeout

logger = logging.getLogger(__name__)


def run_diagram_analysis(
    task_id: int,
    user_id: int,
    project_id: int,
    payload: AnalysisCreate,
    expected_source: tuple[str | None, int | None],
) -> None:
    settings = get_settings()
    if settings.task_demo_delay_seconds > 0:
        # 仅用于自测复现“超时/中断”场景，正常演示保持 0。
        time.sleep(settings.task_demo_delay_seconds)

    db = SessionLocal()
    try:
        set_stage(db, task_id, "analyzing", 20, "正在分析", "running")

        diagram = DiagramService(db).create_analysis(
            user_id,
            project_id,
            task_id,
            payload,
            expected_source=expected_source,
        )

        # create_analysis 内部已把 status 置为 success 并提交；这里补齐阶段。
        set_stage(db, task_id, "finished", 100, "图表生成成功", "success")
        logger.info("后台分析完成 task_id=%s diagram_id=%s", task_id, diagram.id)
    except Exception as exc:  # noqa: BLE001 - 后台任务需要兜底所有异常并落库
        db.rollback()
        current = db.get(AnalysisTask, task_id)
        if current is not None and current.status == "failed":
            # 已被超时/中断标记为终止，保留原失败原因，不覆盖。
            logger.info("后台分析 task_id=%s 已被标记为终止，保留原状态", task_id)
            return
        message = getattr(exc, "message", None) or str(exc) or "图表生成失败"
        set_stage(db, task_id, "failed", 100, message, "failed")
        logger.exception("后台分析失败 task_id=%s", task_id)
    finally:
        db.close()


def submit_diagram_analysis(
    task_id: int,
    user_id: int,
    project_id: int,
    payload: AnalysisCreate,
    expected_source: tuple[str | None, int | None],
) -> None:
    settings = get_settings()
    submit_with_timeout(
        task_id,
        settings.task_timeout_seconds,
        run_diagram_analysis,
        task_id,
        user_id,
        project_id,
        payload,
        expected_source,
    )
