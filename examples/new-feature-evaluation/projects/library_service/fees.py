from loans import borrow_status, fine_status, reservation_status


def overdue_report(days_late: int, lost: bool):
    """生成逾期处理结果。"""
    return fine_status(days_late, lost)


def member_summary(
    available: bool,
    active: bool,
    days_late: int,
    lost: bool,
    requested: int,
):
    """汇总借阅、罚款和预约结果。"""
    borrow = borrow_status(available, active)
    fine = fine_status(days_late, lost)
    reserve = reservation_status(requested, 1)
    return f"{borrow}/{fine}/{reserve}"
