"""PR별 이전 상태 저장소. 같은 이벤트를 두 번 처리하지 않고, 낸 초안의 상태를 기억한다."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

DRAFT_STATUSES = {"pending", "posted", "rejected", "retracted"}


class StateStore:
    def __init__(self, data: dict[str, Any] | None = None, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.data: dict[str, Any] = copy.deepcopy(data) if data else {"prs": {}}
        self.data.setdefault("prs", {})

    # ---- 로드/저장 -------------------------------------------------
    @classmethod
    def load(cls, path: str | Path, initial: dict[str, Any] | None = None) -> "StateStore":
        p = Path(path)
        if p.exists():
            return cls(json.loads(p.read_text(encoding="utf-8")), p)
        return cls(initial, p)

    def save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- PR 상태 ---------------------------------------------------
    def pr(self, pr_key: str) -> dict[str, Any]:
        pr = self.data["prs"].setdefault(pr_key, {})
        pr.setdefault("last_head_sha", None)
        pr.setdefault("processed_events", [])
        pr.setdefault("drafts", {})
        return pr

    def is_processed(self, pr_key: str, event_id: str) -> bool:
        return event_id in self.pr(pr_key)["processed_events"]

    def mark_processed(self, pr_key: str, event_id: str, head_sha: str | None) -> None:
        pr = self.pr(pr_key)
        if event_id not in pr["processed_events"]:
            pr["processed_events"].append(event_id)
        if head_sha:
            pr["last_head_sha"] = head_sha

    # ---- 초안 ------------------------------------------------------
    def add_draft(self, pr_key: str, draft: dict[str, Any]) -> str:
        drafts = self.pr(pr_key)["drafts"]
        draft_id = f"d{len(drafts) + 1}"
        while draft_id in drafts:
            draft_id += "x"
        drafts[draft_id] = {**draft, "status": "pending"}
        return draft_id

    def get_draft(self, pr_key: str, draft_id: str) -> dict[str, Any] | None:
        return self.pr(pr_key)["drafts"].get(draft_id)

    def set_draft_status(self, pr_key: str, draft_id: str, status: str, note: str | None = None) -> None:
        if status not in DRAFT_STATUSES:
            raise ValueError(f"unknown draft status: {status}")
        draft = self.pr(pr_key)["drafts"][draft_id]
        draft["status"] = status
        if note:
            draft.setdefault("history", []).append({"status": status, "note": note})
