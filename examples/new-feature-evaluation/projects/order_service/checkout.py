from inventory import stock_status
from payment import discount_status, payment_status, shipping_status


def checkout_order(
    paid: bool,
    cancelled: bool,
    expired: bool,
    total: int,
    quantity: int,
    stock: int,
    weight: int,
):
    """结算订单时依次检查支付、优惠券、库存和物流。"""
    pay = payment_status(paid, cancelled)
    if pay != "PAID":
        return pay
    coupon = discount_status(expired, total)
    if coupon != "APPLIED":
        return coupon
    stock_result = stock_status(quantity, stock)
    if stock_result != "RESERVED":
        return stock_result
    shipping = shipping_status(weight)
    if shipping != "STANDARD":
        return shipping
    return "CHECKOUT_OK"
