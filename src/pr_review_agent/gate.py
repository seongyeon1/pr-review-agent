"""LLM을 부르기 전의 값싼 확인: 같은 이벤트가 다시 온 경우만 걸러낸다.

그 밖의 모든 판단(포맷만 바뀜, 이미 해결됨, 선호 밖의 지적 등)은 Deep Agent가 원문을 읽고 내린다.
"""

from __future__ import annotations

from typing import Any

from .state import StateStore


def duplicate_reason(event: dict[str, Any], state: StateStore, pr_key: str) -> str | None:
    if state.is_processed(pr_key, event["id"]):
        return f"같은 이벤트({event['id']})가 다시 도착했습니다. 이미 처리했으므로 개입하지 않습니다."
    pr = state.pr(pr_key)
    if event.get("type") == "push" and event.get("head_sha") and event["head_sha"] == pr["last_head_sha"]:
        return f"head {event['head_sha']} 는 이미 처리한 커밋입니다. 새 변경이 없어 개입하지 않습니다."
    return None
