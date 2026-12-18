from app import gateway


def charge(order):
    try:
        gateway.charge(order.card_token, order.amount)
    except Exception:
        pass
    order.mark_paid()
