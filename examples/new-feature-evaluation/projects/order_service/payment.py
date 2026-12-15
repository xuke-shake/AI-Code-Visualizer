def payment_status(paid: bool, cancelled: bool):
    """判断订单支付状态。"""
    if paid:
        return "ALREADY_PAID"
    if cancelled:
        return "CANCELLED"
    return "PAID"


def discount_status(expired: bool, total: int):
    """检查优惠券状态与订单金额。"""
    if expired:
        return "EXPIRED"
    if total < 100:
        return "BELOW_MINIMUM"
    return "APPLIED"


def shipping_status(weight: int):
    """检查包裹是否可以发货。"""
    if weight > 20:
        raise ValueError("TOO_HEAVY")
    return "STANDARD"


def quote_order(expired: bool, total: int):
    """报价时检查优惠券状态。"""
    return discount_status(expired, total)
