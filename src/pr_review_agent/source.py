"""PR 원문 소스. 지금은 로컬 재생용 fixture를 읽는다 (대회 규칙상 로컬 이벤트 재생 인정)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

AGENT_AUTHOR = "pr-review-agent"


@dataclass
class FixturePRSource:
    """시나리오 JSON의 `pr` 블록을 그대로 읽는 소스.

    pr:
      key, title, author
      pushes: {head_sha: {"base_sha": ..., "diff": "unified diff"}}
      files: {sha: {path: content}}
      review_history: [{id, path, line, sha, author, body, status(open|resolved), resolved_in_sha?, replies?}]
    """

    data: dict[str, Any]
    outbox: list[dict[str, Any]] = field(default_factory=list)

    @property
    def key(self) -> str:
        return self.data["key"]

    def meta(self) -> dict[str, Any]:
        return {k: self.data.get(k) for k in ("key", "title", "author")}

    def diff(self, head_sha: str) -> str:
        push = self.data.get("pushes", {}).get(head_sha)
        if not push:
            return f"(head {head_sha} 에 해당하는 push가 없습니다)"
        return f"base {push.get('base_sha')} -> head {head_sha}\n{push['diff']}"

    def file_at(self, path: str, sha: str) -> str:
        files = self.data.get("files", {}).get(sha, {})
        if path not in files:
            return f"({sha} 에 {path} 파일이 없습니다)"
        lines = files[path].splitlines()
        return "\n".join(f"{i + 1:4d}| {line}" for i, line in enumerate(lines))

    def review_history(self) -> list[dict[str, Any]]:
        return list(self.data.get("review_history", []))

    def thread(self, comment_id: str) -> dict[str, Any] | None:
        return next((c for c in self.data.get("review_history", []) if c["id"] == comment_id), None)

    # 실제 GitHub 대신 outbox에 기록한다. GitHub 연동은 같은 인터페이스로 바꿔 끼운다.
    def post_review(self, review: dict[str, Any]) -> str:
        self.outbox.append({"kind": "review", **review})
        history = self.data.setdefault("review_history", [])
        for c in review.get("comments", []):
            history.append({"id": f"r{len(history) + 1}", "path": c["path"], "line": c["line"],
                            "sha": review.get("head_sha"), "author": AGENT_AUTHOR, "body": c["body"],
                            "status": "open"})
        return f"posted#{len(self.outbox)}"

    def reply(self, comment_id: str, body: str) -> str:
        self.thread(comment_id).setdefault("replies", []).append({"author": AGENT_AUTHOR, "body": body})
        self.outbox.append({"kind": "reply", "in_reply_to": comment_id, "body": body})
        return f"replied#{len(self.outbox)}"

    def resolve(self, comment_id: str, sha: str | None) -> str:
        thread = self.thread(comment_id)
        thread["status"], thread["resolved_in_sha"] = "resolved", sha
        self.outbox.append({"kind": "resolve", "comment_id": comment_id, "sha": sha})
        return f"resolved#{len(self.outbox)}"
