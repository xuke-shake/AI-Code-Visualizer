def stock_status(quantity: int, stock: int):
    """检查订单数量与库存。"""
    if quantity > stock:
        return "OUT_OF_STOCK"
    return "RESERVED"


def restock(quantity: int, stock: int):
    """补货时检查库存状态。"""
    return stock_status(quantity, stock)
