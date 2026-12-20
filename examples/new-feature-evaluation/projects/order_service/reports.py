from checkout import checkout_order
from payment import discount_status, payment_status


def describe_payment(paid: bool, cancelled: bool):
    """返回支付状态的业务说明。"""
    return payment_status(paid, cancelled)


def report_order(paid: bool, cancelled: bool, expired: bool, total: int):
    """汇总支付状态与优惠券状态。"""
    pay = payment_status(paid, cancelled)
    coupon = discount_status(expired, total)
    return f"{pay}/{coupon}"


def run_checkout(
    paid: bool,
    cancelled: bool,
    expired: bool,
    total: int,
    quantity: int,
    stock: int,
    weight: int,
):
    """执行完整订单结算。"""
    return checkout_order(paid, cancelled, expired, total, quantity, stock, weight)
