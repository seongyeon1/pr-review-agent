"""pr-review-agent 실제 연동 확인용 파일. 머지하지 않습니다."""

from app import gateway


def charge(order):
    try:
        gateway.charge(order.card_token, order.amount)
    except Exception:
        pass
    order.mark_paid()
