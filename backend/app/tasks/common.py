"""后台任务共用的阶段更新、超时监视与中断标记。"""
import logging
import threading
from datetime import datetime, timezone

from sqlalchemy import update

from app.core.database import SessionLocal
from app.models.analysis_task import AnalysisTask
from app.tasks.executor import run_in_background

logger = logging.getLogger(__name__)


def set_stage(db, task_id: int, stage: str, progress: int, message: str, status: str) -> None:
    task = db.get(AnalysisTask, task_id)
    if task is None:
        return
    # 已被超时/中断标记为失败的任务，不再被覆盖为运行中或成功。
    if task.status == "failed" and status != "failed":
        return
    task.stage = stage
    task.progress = progress
    task.message = message
    task.status = status
    if stage in {"finished", "failed", "timeout", "interrupted"}:
        task.finished_at = datetime.now(timezone.utc)
    db.commit()


def mark_terminal(task_id: int, stage: str, message: str) -> None:
    db = SessionLocal()
    try:
        task = db.get(AnalysisTask, task_id)
        if task is None:
            return
        task.status = "failed"
        task.stage = stage
        task.progress = 100
        task.message = message
        task.finished_at = datetime.now(timezone.utc)
        db.commit()
    finally:
        db.close()


def submit_with_timeout(task_id: int, timeout_seconds: float, fn, *args, **kwargs):
    """提交后台任务，并启动一个监视线程在超时后把任务标记为超时。"""
    future = run_in_background(fn, *args, **kwargs)

    def _watch_timeout() -> None:
        try:
            future.result(timeout=timeout_seconds)
        except TimeoutError:
            mark_terminal(task_id, "timeout", "任务执行超时，已停止等待，可手动重试")
        except Exception:  # noqa: BLE001 - 监视线程只负责兜底，不抛异常
            pass

    threading.Thread(target=_watch_timeout, daemon=True).start()
    return future


def mark_interrupted_tasks() -> None:
    """应用启动时，把上次进程残留的排队/运行中任务标记为中断。"""
    db = SessionLocal()
    try:
        result = db.execute(
            update(AnalysisTask)
            .where(AnalysisTask.status.in_(["pending", "running"]))
            .values(
                status="failed",
                stage="interrupted",
                progress=100,
                message="程序重启导致任务中断，请手动重试",
                finished_at=datetime.now(timezone.utc),
            )
        )
        db.commit()
        if result.rowcount:
            logger.info("已标记 %s 个中断任务", result.rowcount)
    except Exception:  # noqa: BLE001 - 启动清理为尽力而为，数据库未就绪时静默跳过
        db.rollback()
        logger.warning("标记中断任务失败（数据库可能尚未初始化）", exc_info=True)
    finally:
        db.close()
