from loans import borrow_status
from service import borrow_flow, fine_flow, reserve_flow


def handle_borrow(available: bool, active: bool):
    """转交借阅处理。"""
    return borrow_flow(available, active)


def handle_fines(days_late: int, lost: bool):
    """转交罚款处理。"""
    return fine_flow(days_late, lost)


def handle_reserve(requested: int, available: int):
    """转交预约处理。"""
    return reserve_flow(requested, available)


def direct_check(available: bool, active: bool):
    """直接检查借阅状态。"""
    return borrow_status(available, active)
