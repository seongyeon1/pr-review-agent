"""pr-review-agent 실제 연동 확인용 파일. 머지하지 않습니다."""

from app.db import get_conn


def search_invoices(user_id: str, keyword: str):
    conn = get_conn()
    query = f"SELECT id, amount FROM invoices WHERE user_id = '{user_id}' AND memo LIKE '%{keyword}%'"
    return conn.execute(query).fetchall()
