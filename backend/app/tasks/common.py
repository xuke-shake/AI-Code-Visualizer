
"""后台任务状态转换与截止时间。业务结果与成功状态由调用方一起提交。"""
import logging
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from datetime import datetime, timezone
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED
from threading import Lock, Thread
from time import monotonic, sleep

from sqlalchemy import event, select, update
from sqlalchemy.exc import OperationalError

from app.core.database import SessionLocal
from app.models.analysis_task import AnalysisTask
from app.models.project import Project
from app.services.task_source import recover_parse_project
from app.tasks.executor import run_in_background

logger = logging.getLogger(__name__)
ACTIVE_STATUSES = ("pending", "running")
TIMEOUT_MESSAGE = "任务执行超时，结果不会发布。后台线程可能仍在退出。"
TIMEOUT_PENDING_MESSAGE = "任务已到执行时限，正在等待回滚或收尾。终态确认后可查看重试资格。"
_deadlines: dict[int, float] = {}
_deadlines_lock = Lock()


class TaskStopped(Exception):
    """任务已经终止，调用方必须回滚尚未提交的写入。"""


class TaskDeadlineExceeded(TaskStopped):
    """执行或等待 SQLite 锁时超过任务截止时间。"""


def check_deadline(deadline: float | None) -> None:
    if deadline is not None and monotonic() >= deadline:
        raise TaskDeadlineExceeded()


def timeout_pending(task_id: int, status: str) -> bool:
    if status not in ACTIVE_STATUSES:
        return False
    with _deadlines_lock:
        deadline = _deadlines.get(task_id)
    return deadline is not None and monotonic() >= deadline


def sqlite_lock_error(exc: OperationalError) -> bool:
    code = getattr(exc.orig, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in (SQLITE_BUSY, SQLITE_LOCKED)


@contextmanager
def sqlite_lock_budget(db, *, deadline: float | None = None, max_wait_ms: int | None = None):
    """Bound SQLite lock waits, including COMMIT, on one checked-out connection."""
    bind = db.get_bind()
    if bind.dialect.name != "sqlite" or (deadline is None and max_wait_ms is None):
        yield
        return
    check_deadline(deadline)
    original_bind = db.bind
    with bind.connect() as connection:
        driver = connection.connection.driver_connection
        with_timeout = driver.execute("PRAGMA busy_timeout")
        try:
            original_timeout = with_timeout.fetchone()[0]
        finally:
            with_timeout.close()

        current_timeout = original_timeout

        def set_lock_budget(*_):
            nonlocal current_timeout
            budget = original_timeout if max_wait_ms is None else min(original_timeout, max_wait_ms)
            if deadline is not None:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TaskDeadlineExceeded()
                budget = min(budget, int(remaining * 1000))
            if budget != current_timeout:
                driver.execute(f"PRAGMA busy_timeout = {budget}").close()
                current_timeout = budget

        # An external connection stays checked out when Session.commit() ends its
        # transaction. Restore its PRAGMA before returning it to the pool.
        db.bind = connection
        if deadline is None:
            set_lock_budget()
        else:
            event.listen(connection, "before_cursor_execute", set_lock_budget)
            event.listen(connection, "commit", set_lock_budget)
        try:
            yield
        except OperationalError as exc:
            # The integer millisecond budget rounds down. SQLite can report BUSY
            # just before the monotonic deadline while the reader still holds its lock.
            if deadline is not None and deadline - monotonic() <= 0.002 and sqlite_lock_error(exc):
                raise TaskDeadlineExceeded() from exc
            raise
        finally:
            if deadline is not None:
                event.remove(connection, "before_cursor_execute", set_lock_budget)
                event.remove(connection, "commit", set_lock_budget)
            try:
                db.rollback()
            finally:
                try:
                    # SQLITE_BUSY during COMMIT leaves SQLite's transaction open
                    # even if SQLAlchemy has deactivated its transaction object.
                    if driver.in_transaction:
                        driver.rollback()
                    driver.execute(f"PRAGMA busy_timeout = {original_timeout}").close()
                finally:
                    db.bind = original_bind


def update_task(db, task_id: int, statuses: tuple[str, ...], **values) -> bool:
    result = db.execute(
        update(AnalysisTask)
        .where(AnalysisTask.id == task_id, AnalysisTask.status.in_(statuses))
        .values(**values)
    )
    return result.rowcount == 1


def set_stage(db, task_id: int, stage: str, progress: int, message: str, *,
              from_status: str = "running", deadline: float | None = None) -> None:
    check_deadline(deadline)
    changed = update_task(db, task_id, (from_status,), status="running",
                          stage=stage, progress=progress, message=message)
    check_deadline(deadline)
    if not changed:
        raise TaskStopped()


def finish_success(db, task_id: int, message: str, result: dict, *, deadline: float | None = None) -> None:
    changed = update_task(db, task_id, ("running",), status="success", stage="finished",
                          progress=100, message=message, result_json=result,
                          finished_at=datetime.now(timezone.utc))
    check_deadline(deadline)
    if not changed:
        raise TaskStopped()


def fail_task(db, task_id: int, stage: str, message: str, **values) -> bool:
    return update_task(db, task_id, ACTIVE_STATUSES, status="failed", stage=stage,
                       progress=100, message=message, finished_at=datetime.now(timezone.utc), **values)


def mark_terminal(task_id: int, stage: str, message: str) -> None:
    # Short attempts leave SQLite readable between retries when a read lock
    # delays this terminal write. The deadline remains available to the API.
    max_wait_ms = 40 if stage == "timeout" else None
    with SessionLocal() as db, sqlite_lock_budget(db, max_wait_ms=max_wait_ms):
        if fail_task(db, task_id, stage, message):
            task = db.get(AnalysisTask, task_id)
            if task.task_type == "parse":
                recover_parse_project(db, task.project, task)
            db.commit()


def handle_worker_failure(db, task_id: int, deadline: float, exc: Exception, default: str) -> None:
    db.rollback()
    if isinstance(exc, TaskDeadlineExceeded) or monotonic() >= deadline:
        try:
            mark_terminal(task_id, "timeout", TIMEOUT_MESSAGE)
        except OperationalError as error:
            if not sqlite_lock_error(error):
                raise
            # The watcher retries after this worker has released all writes.
            raise TaskDeadlineExceeded() from error
    elif not isinstance(exc, TaskStopped):
        message = getattr(exc, "message", None) or default
        mark_terminal(task_id, "failed", message)
        logger.exception("后台任务异常 task_id=%s", task_id)


def submit_with_timeout(task_id: int, timeout_seconds: float, fn, *args):
    deadline = monotonic() + timeout_seconds
    with _deadlines_lock:
        _deadlines[task_id] = deadline
    try:
        future = run_in_background(fn, *args, deadline=deadline)
    except Exception:
        with _deadlines_lock:
            _deadlines.pop(task_id, None)
        raise

    def watch_timeout() -> None:
        try:
            future.result(timeout=max(0, deadline - monotonic()))
        except (FutureTimeout, TaskDeadlineExceeded):
            cancelled = future.cancel()
            message = "任务排队超时，未开始执行。" if cancelled else TIMEOUT_MESSAGE
            # 解析事务可能仍占用 SQLite 的写锁。等锁释放后再尝试条件更新，
            # 已成功提交的任务会跳过此更新。
            while True:
                try:
                    mark_terminal(task_id, "timeout", message)
                    return
                except OperationalError as exc:
                    if not sqlite_lock_error(exc):
                        logger.exception("写入超时状态失败 task_id=%s", task_id)
                        return
                    sleep(0.05)
        except Exception:
            logger.exception("后台任务线程异常退出 task_id=%s", task_id)
        finally:
            with _deadlines_lock:
                if _deadlines.get(task_id) == deadline:
                    del _deadlines[task_id]

    Thread(target=watch_timeout, name=f"task-timeout-{task_id}", daemon=True).start()
    return future


def mark_interrupted_tasks() -> None:
    """单进程启动时，修复上次退出留下的任务及其项目状态。"""
    with SessionLocal() as db:
        try:
            result = db.execute(
                update(AnalysisTask)
                .where(AnalysisTask.status.in_(ACTIVE_STATUSES))
                .values(status="failed", stage="interrupted", progress=100,
                        message="后端重启，任务执行已中断", finished_at=datetime.now(timezone.utc))
            )
            projects = db.scalars(select(Project).where(Project.status == "parsing")).all()
            for project in projects:
                task = db.get(AnalysisTask, project.active_parse_task_id) if project.active_parse_task_id else None
                if task is None:
                    # 旧库没有归属字段。此时服务尚未接收请求，可以处理遗留项目。
                    task = db.scalar(
                        select(AnalysisTask)
                        .where(AnalysisTask.project_id == project.id, AnalysisTask.task_type == "parse")
                        .order_by(AnalysisTask.id.desc()).limit(1)
                    )
                recover_parse_project(db, project, task, on_startup=True)
            db.commit()
            if result.rowcount:
                logger.info("已标记 %s 个中断任务", result.rowcount)
        except Exception:
            db.rollback()
            logger.warning("标记中断任务失败（请确认数据库已升级）", exc_info=True)
