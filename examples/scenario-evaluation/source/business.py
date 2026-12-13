def login(account_found: bool, password_matches: bool):
    if not account_found:
        return "USER_NOT_FOUND"
    if not password_matches:
        return "WRONG_PASSWORD"
    return "OK"


def register(duplicate: bool, age: int):
    if duplicate:
        return "DUPLICATE"
    if age < 18:
        return "UNDERAGE"
    if age > 120:
        raise ValueError("INVALID_AGE")
    return "CREATED"


def withdraw(frozen: bool, amount: int, balance: int):
    if frozen:
        return "FROZEN"
    if amount <= 0:
        raise ValueError("INVALID_AMOUNT")
    if amount > balance:
        return "INSUFFICIENT_FUNDS"
    return "APPROVED"


def reserve(quantity: int, stock: int):
    if quantity <= 0:
        return "INVALID_QUANTITY"
    if quantity > stock:
        return "OUT_OF_STOCK"
    return "RESERVED"


def pay(already_paid: bool, cancelled: bool):
    if already_paid:
        return "ALREADY_PAID"
    if cancelled:
        return "CANCELLED"
    return "PAID"


def coupon(expired: bool, total: int):
    if expired:
        return "EXPIRED"
    if total < 100:
        return "BELOW_MINIMUM"
    return "APPLIED"
