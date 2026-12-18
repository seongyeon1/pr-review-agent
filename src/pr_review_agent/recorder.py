"""실행 기록: 입력, 참조 근거, 도구 호출, 최종 행동 또는 보류 사유."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class RunRecorder:
    def __init__(self, scenario: str, profile: dict[str, Any]):
        self.record: dict[str, Any] = {
            "scenario": scenario,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "profile": profile,
            "events": [],
        }
        self._current: dict[str, Any] | None = None

    def start_event(self, event: dict[str, Any]) -> None:
        self._current = {"input": event, "tool_calls": [], "decision": None, "human": []}
        self.record["events"].append(self._current)

    def tool_call(self, name: str, args: dict[str, Any], result: Any) -> None:
        if self._current is not None:
            self._current["tool_calls"].append({"tool": name, "args": args, "result": _short(result)})

    def decide(self, action: str, reason: str, evidence: list[str] | None = None, **extra: Any) -> None:
        if self._current is not None:
            self._current["decision"] = {"action": action, "reason": reason, "evidence": evidence or [], **extra}

    def human(self, decision: str, message: str | None = None) -> None:
        if self._current is not None:
            # 수정 요청 뒤 다시 묻는 경우가 있어 결정을 차례로 남긴다
            self._current["human"].append({"decision": decision, "message": message})

    def set_trace(self, url: str | None) -> None:
        if self._current is not None and url:
            self._current["trace_url"] = url

    def write(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.record["finished_at"] = datetime.now(timezone.utc).isoformat()
        p.write_text(json.dumps(self.record, ensure_ascii=False, indent=2), encoding="utf-8")
        return p


def _short(value: Any, limit: int = 1500) -> Any:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + f"... (+{len(text) - limit} chars)"
