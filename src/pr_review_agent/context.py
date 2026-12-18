"""한 PR 이벤트를 처리하는 동안 도구들이 공유하는 상태."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .profile import UserProfile
from .recorder import RunRecorder
from .source import AGENT_AUTHOR, FixturePRSource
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
    # 사람이 게시 대신 수정을 요청했을 때 그 내용 (revise_draft 로 반영하면 비운다)
    revision_request: str | None = None
    # 이번 이벤트에서 답글을 달거나 닫은 내 스레드
    touched_threads: set[str] = field(default_factory=set)
    # 사람이 지금은 게시하지 않고 나중에 정하겠다고 한 초안 (pending 으로 남긴다)
    held_drafts: set[str] = field(default_factory=set)

    @property
    def pr_key(self) -> str:
        return self.source.key

    def unchanged(self, paths: set[str], old_sha: str | None) -> bool:
        """지적한 파일이 old_sha 이후 지금 head 까지 그대로인지."""
        head = self.event.get("head_sha")
        return bool(paths) and all(self.source.file_at(p, head) == self.source.file_at(p, old_sha) for p in paths)

    def unsettled_threads(self) -> list[dict[str, Any]]:
        """파일이 바뀌었는데 이번 이벤트에서 아직 손대지 않은 내 open 스레드."""
        return [t for t in self.source.review_history()
                if t["author"] == AGENT_AUTHOR and t["status"] == "open" and t["id"] not in self.touched_threads
                and not self.unchanged({t["path"]}, t.get("sha"))]

    def can_post(self, draft_id: str | None) -> bool:
        """이번 이벤트에서 만든 pending 초안만 게시할 수 있다. 옛 초안은 이미 고쳐진 문제일 수 있다."""
        if not self.decision or self.decision["action"] != "draft" or self.decision["draft_id"] != draft_id:
            return False
        return self.state.get_draft(self.pr_key, draft_id)["status"] == "pending"
