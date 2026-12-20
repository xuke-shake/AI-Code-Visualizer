def debit(amount): return amount

def bill(amount):
    debit(amount)
    return debit(amount + 1)

def twice(amount):
    return debit(amount), debit(amount + 2)

def guarded(lock, value):
    with lock:
        if value < 0:
            raise ValueError(value)
        return value

def choose(value):
    if value < 0:
        return -1
    elif value == 0:
        return 0
    else:
        return 1

def reject_or_return(value):
    if value < 0:
        raise ValueError(value)
    else:
        return value
    unreachable = value
