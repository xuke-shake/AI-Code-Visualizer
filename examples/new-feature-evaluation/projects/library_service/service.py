from loans import borrow_status, fine_status, reservation_status


def borrow_flow(available: bool, active: bool):
    """处理借阅流程。"""
    return borrow_status(available, active)


def fine_flow(days_late: int, lost: bool):
    """处理罚款流程。"""
    return fine_status(days_late, lost)


def reserve_flow(requested: int, available: int):
    """处理预约流程。"""
    return reservation_status(requested, available)
