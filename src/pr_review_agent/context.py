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

    @property
    def pr_key(self) -> str:
        return self.source.key
