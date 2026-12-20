"""进程内后台任务执行器。

本学期要求「本地单执行者即可、不安排部署」，因此不依赖 Celery/Redis。
这里用一个进程内线程池，在后台执行分析任务，提交后立即返回，不阻塞调用方。
"""
import atexit
from concurrent.futures import Future, ThreadPoolExecutor

_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="analysis-bg")


def _shutdown() -> None:
    # 清理仍在队列中的工作。运行中的线程由 Python 执行器负责收尾。
    _executor.shutdown(wait=False, cancel_futures=True)


atexit.register(_shutdown)


def run_in_background(fn, *args, **kwargs) -> Future:
    """提交一个后台任务，立即返回 Future（不阻塞调用方）。"""
    return _executor.submit(fn, *args, **kwargs)
