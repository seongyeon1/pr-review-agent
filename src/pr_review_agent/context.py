"""한 PR 이벤트를 처리하는 동안 도구들이 공유하는 상태."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .profile import UserProfile
from .recorder import RunRecorder
from .source import FixturePRSource
from .state import StateStore


@dataclass
class EventContext:
    profile: UserProfile
    source: FixturePRSource
    state: StateStore
    recorder: RunRecorder
    event: dict[str, Any] = field(default_factory=dict)
    # 이번 이벤트에서 에이전트가 내린 결정 (silent | draft | retract)
    decision: dict[str, Any] | None = None
    # 이전 pending 초안을 어떻게 할지 이번 이벤트에서 이미 되물었는지
    asked_old_drafts: bool = False
    # 다음 모델 호출 한 번은 이 도구들 중 하나를 반드시 호출하게 한다 (재요청용)
    force_tools: set[str] | None = None

    @property
    def pr_key(self) -> str:
        return self.source.key

    def can_post(self, draft_id: str | None) -> bool:
        """이번 이벤트에서 만든 pending 초안만 게시할 수 있다. 옛 초안은 이미 고쳐진 문제일 수 있다."""
        if not self.decision or self.decision["action"] != "draft" or self.decision["draft_id"] != draft_id:
            return False
        return self.state.get_draft(self.pr_key, draft_id)["status"] == "pending"
