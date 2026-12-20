def borrow_status(available: bool, active: bool):
    """判断会员借阅状态。"""
    if not active:
        return "INACTIVE_MEMBER"
    if not available:
        return "NO_COPY"
    return "BORROWED"


def fine_status(days_late: int, lost: bool):
    """计算图书罚款状态。"""
    if days_late < 0:
        raise ValueError("INVALID_DAYS")
    if lost:
        return "REPLACEMENT_FEE"
    if days_late == 0:
        return "NO_FINE"
    return "FINE"


def reservation_status(requested: int, available: int):
    """检查图书预约状态。"""
    if requested <= 0:
        return "INVALID_QUANTITY"
    if requested > available:
        return "WAITLIST"
    return "RESERVED"
