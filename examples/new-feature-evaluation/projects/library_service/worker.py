from fees import member_summary


def nightly(
    available: bool,
    active: bool,
    days_late: int,
    lost: bool,
    requested: int,
):
    """夜间汇总任务。"""
    return member_summary(available, active, days_late, lost, requested)
