"""PR 리뷰 비서를 MCP 서버(stdio)로 내놓는다. Claude Code, Codex 같은 MCP 호스트에서 도구로 부른다.

review_pr 는 리뷰를 돌리되 아무것도 게시하지 않는다. 초안은 pending 으로 남고,
사람이 호스트에서 확인한 뒤 post_review_draft(게시) 또는 reject_review_draft(거절)를 부른다.
내 리뷰 스레드의 답글에 답하거나 스레드를 닫는 일은 review_pr 안에서 승인 없이 처리된다(CLI와 같다).

환경 변수
  GITHUB_TOKEN       GitHub 토큰. 없으면 `gh auth token` 을 쓴다.
  PR_AGENT_MODEL     provider:model (예: anthropic:claude-sonnet-4-5, upstage:solar-pro-4)
  PR_AGENT_HOME      상태 파일과 실행 기록을 둘 폴더 (기본 ~/.pr-review-agent)
  PR_AGENT_PROFILE   리뷰 성향 프로필 JSON 경로 (선택)
모델 키(ANTHROPIC_API_KEY, UPSTAGE_API_KEY 등)와 위 값은 PR_AGENT_HOME/.env 에 두어도 된다.
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv

from .github import GitHubPRSource
from .review import pending_drafts, post_draft, reject_draft, review_once

try:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
except ImportError:  # mcp 2.x 에서 FastMCP 가 MCPServer 로 이름이 바뀜
    from mcp.server.mcpserver import MCPServer as _Server

INSTRUCTIONS = (
    "GitHub PR 리뷰 비서입니다. review_pr 는 새 커밋이나 내 스레드의 새 답글을 보고 "
    "말할 가치가 있을 때만 리뷰 초안을 만들며, 아무것도 게시하지 않습니다. "
    "초안을 게시하려면 반드시 사용자에게 초안 내용을 보여 주고 승인을 받은 뒤 post_review_draft 를 부르세요. "
    "사용자가 원하지 않으면 reject_review_draft 로 거절을 기록하세요. 거절한 지적은 다음 리뷰에서 다시 내지 않습니다."
)


def _home() -> Path:
    home = Path(os.environ.get("PR_AGENT_HOME") or Path.home() / ".pr-review-agent").expanduser()
    home.mkdir(parents=True, exist_ok=True)
    return home


def _state_path() -> Path:
    return _home() / "github.state.json"


def _hold(event: dict[str, Any], req: dict[str, Any]) -> dict[str, Any]:
    return {"type": "hold"}


def _quiet(fn: Callable[[], Any]) -> Any:
    """stdout 은 MCP 통신 채널이라, 실행 중에 찍히는 출력은 모두 stderr 로 보낸다."""
    with contextlib.redirect_stdout(sys.stderr):
        return fn()


def _guard(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """잘못된 PR 주소, 없는 초안, 바뀐 head 같은 오류는 이유를 담아 돌려준다.
    (mcp 2.x 는 도구 예외의 메시지를 호스트에 보여 주지 않는다)"""
    try:
        return fn()
    except (ValueError, RuntimeError, OSError) as exc:
        return {"error": str(exc)}


def _draft_view(draft_id: str, d: dict[str, Any]) -> dict[str, Any]:
    keep = ("status", "summary", "comments", "verdict", "head_sha", "evidence", "note")
    return {"draft_id": draft_id, **{k: d[k] for k in keep if k in d}}


def do_review(pr: str, source_factory: Callable[..., Any] = GitHubPRSource, model: Any = None) -> dict[str, Any]:
    res = _quiet(lambda: review_once(pr, _hold, _state_path(), _home() / "runs",
                                     os.environ.get("PR_AGENT_PROFILE") or None, model, source_factory))
    if res is None:
        return {"pr": pr, "event": None, "decisions": [],
                "message": "새 커밋이나 내 리뷰 스레드의 새 답글이 없어 할 일이 없습니다."}
    decisions = [{k: d[k] for k in ("action", "reason", "draft_id", "evidence") if k in d} for d in res["decisions"]]
    drafts = [_draft_view(i, d) for i, d in res["drafts"].items() if d["status"] == "pending"]
    done = [{k: o[k] for k in o if k in ("kind", "in_reply_to", "comment_id", "url", "body")} for o in res["outbox"]]
    msg = ("게시 대기 중인 초안이 있습니다. 사용자에게 보여 주고 승인을 받은 뒤 post_review_draft 를 부르세요."
           if drafts else "게시할 초안은 없습니다.")
    return {"pr": res["pr"], "event": {k: res["event"].get(k) for k in ("id", "type", "head_sha")},
            "decisions": decisions, "pending_drafts": drafts, "done_without_approval": done,
            "record_path": res["record_path"], "message": msg}


def build_server(source_factory: Callable[..., Any] = GitHubPRSource, model: Any = None):
    server = _Server("pr-review-agent", instructions=INSTRUCTIONS)

    @server.tool()
    def review_pr(pr: str) -> dict[str, Any]:
        """PR 하나를 리뷰합니다. pr 은 owner/repo#123 또는 PR URL. 아무것도 게시하지 않고 초안만 남깁니다.
        리뷰는 모델 호출이 여러 번이라 몇 분 걸릴 수 있습니다."""
        return _guard(lambda: do_review(pr, source_factory, model))

    @server.tool()
    def list_review_drafts(pr: str) -> dict[str, Any]:
        """PR 의 게시 대기 중(pending) 초안 목록을 돌려줍니다."""
        def run() -> dict[str, Any]:
            res = _quiet(lambda: pending_drafts(pr, _state_path(), source_factory))
            return {"pr": res["pr"], "head_sha": res["head_sha"],
                    "pending_drafts": [_draft_view(i, d) for i, d in res["drafts"].items()]}
        return _guard(run)

    @server.tool()
    def post_review_draft(pr: str, draft_id: str) -> dict[str, Any]:
        """사용자가 승인한 초안을 PR 에 리뷰로 게시합니다. 반드시 사용자의 승인을 받은 뒤에만 부르세요.
        초안을 만든 뒤 새 커밋이 올라왔으면 게시하지 않고 review_pr 를 다시 돌리라고 알려 줍니다."""
        def run() -> dict[str, Any]:
            ref = _quiet(lambda: post_draft(pr, draft_id, _state_path(), source_factory))
            return {"pr": pr, "draft_id": draft_id, "status": "posted", "ref": ref}
        return _guard(run)

    @server.tool()
    def reject_review_draft(pr: str, draft_id: str, reason: str = "") -> dict[str, Any]:
        """초안을 게시하지 않기로 기록합니다. 거절한 지적은 다음 리뷰에서 다시 내지 않습니다."""
        def run() -> dict[str, Any]:
            _quiet(lambda: reject_draft(pr, draft_id, reason, _state_path(), source_factory))
            return {"pr": pr, "draft_id": draft_id, "status": "rejected"}
        return _guard(run)

    return server


def main() -> None:
    load_dotenv(_home() / ".env")  # 호스트 설정에 키를 적지 않으려면 여기에 둔다
    load_dotenv()
    build_server().run("stdio")


if __name__ == "__main__":
    main()
