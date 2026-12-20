from reports import report_order, run_checkout


def main_demo():
    """演示订单状态汇总。"""
    return report_order(False, False, False, 120)


def checkout_demo():
    """演示订单结算。"""
    return run_checkout(False, False, False, 120, 1, 5, 3)
