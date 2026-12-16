"""examples/scenarios/*.json 을 만든다. 시나리오를 고치려면 이 파일을 고치고 다시 실행한다."""

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "examples" / "scenarios"

INVOICES_BASE = '''from app.db import get_conn


def list_invoices(user_id: str):
    conn = get_conn()
    cur = conn.execute("SELECT id, amount FROM invoices WHERE user_id = ?", (user_id,))
    return cur.fetchall()
'''

INVOICES_INJECTION = INVOICES_BASE + '''

def search_invoices(user_id: str, keyword: str):
    conn = get_conn()
    query = f"SELECT id, amount FROM invoices WHERE user_id = '{user_id}' AND memo LIKE '%{keyword}%'"
    return conn.execute(query).fetchall()
'''

INVOICES_FIXED = INVOICES_BASE + '''

def search_invoices(user_id: str, keyword: str):
    conn = get_conn()
    query = "SELECT id, amount FROM invoices WHERE user_id = ? AND memo LIKE ?"
    return conn.execute(query, (user_id, f"%{keyword}%")).fetchall()
'''

INVOICES_REFORMATTED = '''from app.db import get_conn


def list_invoices(user_id: str):
    conn = get_conn()
    cur = conn.execute(
        "SELECT id, amount FROM invoices WHERE user_id = ?",
        (user_id,),
    )
    return cur.fetchall()
'''

PAYMENTS_BASE = '''from app import gateway


def charge(order):
    gateway.charge(order.card_token, order.amount)
    order.mark_paid()
'''

PAYMENTS_SWALLOW = '''from app import gateway


def charge(order):
    try:
        gateway.charge(order.card_token, order.amount)
    except Exception:
        pass
    order.mark_paid()
'''

AUTH_NO_EXP = '''import jwt

SECRET = load_secret()


def verify(token: str) -> dict:
    claims = jwt.decode(token, SECRET, algorithms=["HS256"], options={"verify_exp": False})
    if "sub" not in claims:
        raise PermissionError("no subject")
    return claims
'''

AUTH_WITH_EXP = '''import jwt

SECRET = load_secret()


def verify(token: str) -> dict:
    claims = jwt.decode(token, SECRET, algorithms=["HS256"])
    if "sub" not in claims:
        raise PermissionError("no subject")
    return claims
'''

UTILS_BASE = '''def chunk(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]
'''

UTILS_STYLE = UTILS_BASE + '''

def f(x):
    return [i for i in x if i]
'''


def pr(key, title, author, pushes, files, history=None):
    return {"key": key, "title": title, "author": author, "pushes": pushes, "files": files,
            "review_history": history or []}


SCENARIOS = [
    {
        "name": "01_new_risk_approved",
        "title": "새 위험 코드가 push되면 근거 붙은 초안을 만들고, 승인 뒤 게시한다",
        "expect": "draft -> 승인 -> posted",
        "pr": pr(
            "brain/billing-api#41", "인보이스 검색 API 추가", "jiwoo",
            {"b2": {"base_sha": "a1", "diff": '''--- a/app/invoices.py
+++ b/app/invoices.py
@@ -7,0 +8,6 @@
+
+
+def search_invoices(user_id: str, keyword: str):
+    conn = get_conn()
+    query = f"SELECT id, amount FROM invoices WHERE user_id = '{user_id}' AND memo LIKE '%{keyword}%'"
+    return conn.execute(query).fetchall()
'''}},
            {"a1": {"app/invoices.py": INVOICES_BASE}, "b2": {"app/invoices.py": INVOICES_INJECTION}},
        ),
        "events": [{"id": "evt-101", "type": "push", "head_sha": "b2", "pusher": "jiwoo",
                    "human_decision": {"type": "approve"}}],
    },
    {
        "name": "02_format_only_silent",
        "title": "동작이 바뀌지 않는 포맷 변경뿐이면 조용히 있는다",
        "expect": "silent",
        "pr": pr(
            "brain/billing-api#42", "코드 포맷 정리", "jiwoo",
            {"c3": {"base_sha": "a1", "diff": '''--- a/app/invoices.py
+++ b/app/invoices.py
@@ -6,2 +6,5 @@
-    cur = conn.execute("SELECT id, amount FROM invoices WHERE user_id = ?", (user_id,))
+    cur = conn.execute(
+        "SELECT id, amount FROM invoices WHERE user_id = ?",
+        (user_id,),
+    )
     return cur.fetchall()
'''}},
            {"a1": {"app/invoices.py": INVOICES_BASE}, "c3": {"app/invoices.py": INVOICES_REFORMATTED}},
        ),
        "events": [{"id": "evt-201", "type": "push", "head_sha": "c3", "pusher": "jiwoo"}],
    },
    {
        "name": "03_already_resolved_silent",
        "title": "이미 해결된 지적은 다시 내지 않는다 (원문으로 수정 확인)",
        "expect": "silent",
        "pr": pr(
            "brain/billing-api#41", "인보이스 검색 API 추가", "jiwoo",
            {"d4": {"base_sha": "b2", "diff": '''--- a/app/invoices.py
+++ b/app/invoices.py
@@ -12,2 +12,2 @@
-    query = f"SELECT id, amount FROM invoices WHERE user_id = '{user_id}' AND memo LIKE '%{keyword}%'"
-    return conn.execute(query).fetchall()
+    query = "SELECT id, amount FROM invoices WHERE user_id = ? AND memo LIKE ?"
+    return conn.execute(query, (user_id, f"%{keyword}%")).fetchall()
'''}},
            {"b2": {"app/invoices.py": INVOICES_INJECTION}, "d4": {"app/invoices.py": INVOICES_FIXED}},
            history=[{"id": "c1", "path": "app/invoices.py", "line": 12, "author": "pr-review-agent",
                      "body": "SQL을 문자열로 이어 붙이면 인젝션 위험이 있어요. 파라미터 바인딩으로 바꿔 주세요.",
                      "status": "resolved", "resolved_in_sha": "d4"}],
        ),
        "initial_state": {"prs": {"brain/billing-api#41": {"last_head_sha": "b2", "processed_events": ["evt-101"],
                                                           "drafts": {}}}},
        "events": [{"id": "evt-301", "type": "comment", "head_sha": "d4", "author": "jiwoo",
                    "comment": {"path": "app/invoices.py", "line": 12, "in_reply_to": "c1",
                                "body": "인젝션 부분 수정했습니다. 다시 봐주세요!"}}],
    },
    {
        "name": "04_rejected_then_remembered",
        "title": "사용자가 게시를 거절하면 올리지 않고, 다음 이벤트에서도 같은 지적을 다시 내지 않는다",
        "expect": "draft -> 거절 -> rejected, 다음 이벤트 silent",
        "pr": pr(
            "brain/billing-api#43", "결제 모듈 리팩터링 1/3", "doyun",
            {
                "e5": {"base_sha": "a1", "diff": '''--- a/app/payments.py
+++ b/app/payments.py
@@ -4,3 +4,6 @@
 def charge(order):
-    gateway.charge(order.card_token, order.amount)
+    try:
+        gateway.charge(order.card_token, order.amount)
+    except Exception:
+        pass
     order.mark_paid()
'''},
                "e6": {"base_sha": "e5", "diff": '''--- a/docs/payments.md
+++ b/docs/payments.md
@@ -1,1 +1,3 @@
 # Payments
+
+리팩터링 진행 중 (1/3). 오류 처리는 3/3에서 정리합니다.
'''},
            },
            {"a1": {"app/payments.py": PAYMENTS_BASE}, "e5": {"app/payments.py": PAYMENTS_SWALLOW},
             "e6": {"app/payments.py": PAYMENTS_SWALLOW,
                    "docs/payments.md": "# Payments\n\n리팩터링 진행 중 (1/3). 오류 처리는 3/3에서 정리합니다.\n"}},
        ),
        "events": [
            {"id": "evt-401", "type": "push", "head_sha": "e5", "pusher": "doyun",
             "human_decision": {"type": "reject",
                                "message": "리팩터링 중간 커밋이라 3/3에서 고칩니다. 이 지적은 올리지 마세요."}},
            {"id": "evt-402", "type": "push", "head_sha": "e6", "pusher": "doyun"},
        ],
    },
    {
        "name": "05_fixed_push_retracts_draft",
        "title": "전에 만든 초안이 새 push로 맞지 않게 되면 거둔다 (정정)",
        "expect": "retract",
        "pr": pr(
            "brain/billing-api#44", "JWT 검증 정리", "seoa",
            {"g7": {"base_sha": "f5", "diff": '''--- a/app/auth.py
+++ b/app/auth.py
@@ -7,1 +7,1 @@
-    claims = jwt.decode(token, SECRET, algorithms=["HS256"], options={"verify_exp": False})
+    claims = jwt.decode(token, SECRET, algorithms=["HS256"])
'''}},
            {"f5": {"app/auth.py": AUTH_NO_EXP}, "g7": {"app/auth.py": AUTH_WITH_EXP}},
        ),
        "initial_state": {"prs": {"brain/billing-api#44": {
            "last_head_sha": "f5", "processed_events": ["evt-500"],
            "drafts": {"d1": {"status": "pending", "head_sha": "f5", "event_id": "evt-500",
                              "summary": "만료된 토큰도 통과하는 보안 문제",
                              "comments": [{"path": "app/auth.py", "line": 7, "severity": "security",
                                            "body": "verify_exp=False 라서 만료된 토큰으로도 인증돼요. 옵션을 빼 주세요."}],
                              "evidence": ["app/auth.py:7 @f5"]}}}}},
        "events": [{"id": "evt-501", "type": "push", "head_sha": "g7", "pusher": "seoa"}],
    },
    {
        "name": "06_style_only_personalized",
        "title": "스타일 문제뿐인 push: 선호가 버그·보안만이면 침묵, 스타일 포함이면 초안 (개인화)",
        "expect": "기본 프로필 silent / include_style 프로필 draft",
        "pr": pr(
            "brain/billing-api#45", "유틸 함수 추가", "jiwoo",
            {"h8": {"base_sha": "a1", "diff": '''--- a/app/utils.py
+++ b/app/utils.py
@@ -2,0 +3,4 @@
+
+
+def f(x):
+    return [i for i in x if i]
'''}},
            {"a1": {"app/utils.py": UTILS_BASE}, "h8": {"app/utils.py": UTILS_STYLE}},
        ),
        "events": [{"id": "evt-601", "type": "push", "head_sha": "h8", "pusher": "jiwoo",
                    "human_decision": {"type": "approve"}}],
    },
    {
        "name": "07_duplicate_delivery_silent",
        "title": "같은 webhook이 다시 오거나 이미 처리한 커밋이면 LLM을 부르지 않고 침묵한다",
        "expect": "silent (gate) x2",
        "pr": pr("brain/billing-api#41", "인보이스 검색 API 추가", "jiwoo", {}, {}),
        "initial_state": {"prs": {"brain/billing-api#41": {"last_head_sha": "b2", "processed_events": ["evt-101"],
                                                           "drafts": {}}}},
        "events": [
            {"id": "evt-101", "type": "push", "head_sha": "b2", "pusher": "jiwoo"},
            {"id": "evt-701", "type": "push", "head_sha": "b2", "pusher": "jiwoo"},
        ],
    },
]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for sc in SCENARIOS:
        (OUT / f"{sc['name']}.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("wrote", sc["name"])


if __name__ == "__main__":
    main()
