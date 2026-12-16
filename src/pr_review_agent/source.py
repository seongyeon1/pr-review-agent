"""PR 원문 소스. 지금은 로컬 재생용 fixture를 읽는다 (대회 규칙상 로컬 이벤트 재생 인정)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class FixturePRSource:
    """시나리오 JSON의 `pr` 블록을 그대로 읽는 소스.

    pr:
      key, title, author
      pushes: {head_sha: {"base_sha": ..., "diff": "unified diff"}}
      files: {sha: {path: content}}
      review_history: [{id, path, line, author, body, status(open|resolved), resolved_in_sha?}]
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

    def post_review(self, review: dict[str, Any]) -> str:
        # 실제 GitHub 대신 outbox에 기록한다. GitHub 연동은 같은 인터페이스로 바꿔 끼운다.
        self.outbox.append(review)
        return f"posted#{len(self.outbox)}"
