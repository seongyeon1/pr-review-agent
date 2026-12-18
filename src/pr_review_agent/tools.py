"""에이전트 도구.

읽기 도구 (원문과 이전 상태 확인):
  - get_pr_diff, read_source_file, get_review_history
결정 도구 (이벤트마다 정확히 하나):
  - stay_silent, save_review_draft, retract_draft
외부에 영향을 주는 도구 (사람 승인 후에만 실행):
  - post_review
"""

from __future__ import annotations

import re
from typing import Literal

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from .context import EventContext


class ReviewComment(BaseModel):
    path: str = Field(description="파일 경로")
    line: int = Field(description="새 코드 기준 라인 번호")
    severity: Literal["bug", "security", "style"] = Field(description="문제 종류")
    body: str = Field(description="리뷰 코멘트 본문. 왜 문제인지와 고치는 방법을 짧게.")


def number_diff(diff: str) -> str:
    """unified diff의 각 줄 앞에 새 코드 기준 라인 번호를 붙인다. 삭제된 줄은 번호를 비운다."""
    out = []
    old_left = new_left = new_line = 0
    for line in diff.splitlines():
        if old_left <= 0 and new_left <= 0:
            if m := re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line):
                old_left, new_line, new_left = int(m[1] or 1), int(m[2]), int(m[3] or 1)
            out.append(line)
        elif line.startswith(("-", "\\")):
            old_left -= line.startswith("-")
            out.append(f"{'':5} {line}")
        else:
            out.append(f"{new_line:5d} {line}")
            new_line += 1
            new_left -= 1
            old_left -= not line.startswith("+")
    return "\n".join(out)


def make_tools(ctx: EventContext) -> list[BaseTool]:
    def _log(name: str, args: dict, result):
        ctx.recorder.tool_call(name, args, result)
        return result

    def _already_decided() -> str | None:
        if ctx.decision is not None:
            return f"이미 이번 이벤트의 결정을 내렸습니다: {ctx.decision['action']}. 더 결정하지 마세요."
        return None

    def _old_drafts_unchecked() -> str | None:
        """이전 pending 초안이 있으면 침묵이나 새 초안을 받기 전에 한 번만 되묻는다."""
        old = [
            f"{draft_id}: {c['path']}:{c['line']} {c['body']}"
            for draft_id, d in ctx.state.pr(ctx.pr_key)["drafts"].items()
            if d["status"] == "pending"
            for c in d["comments"]
        ]
        if not old or ctx.asked_old_drafts:
            return None
        ctx.asked_old_drafts = True
        return (
            "아직 기록하지 않았습니다. 전에 만든 pending 초안이 있습니다.\n" + "\n".join(old) + "\n"
            "이번 push로 이 문제가 고쳐졌으면 retract_draft 를 호출하세요. 해결됐다는 내용은 새 초안으로 만들지 않습니다. "
            "문제가 그대로 남아 있으면 방금 호출한 도구를 다시 호출하세요."
        )

    # ---------------- 읽기 도구 ----------------
    @tool
    def get_pr_diff(head_sha: str) -> str:
        """이번 push(head_sha)에서 바뀐 내용을 unified diff로 돌려준다. 줄 앞의 숫자는 새 코드 기준 라인 번호다."""
        return _log("get_pr_diff", {"head_sha": head_sha}, number_diff(ctx.source.diff(head_sha)))

    @tool
    def read_source_file(path: str, sha: str) -> str:
        """특정 커밋(sha) 시점의 파일 원문을 라인 번호와 함께 돌려준다."""
        return _log("read_source_file", {"path": path, "sha": sha}, ctx.source.file_at(path, sha))

    @tool
    def get_review_history() -> dict:
        """이 PR의 이전 리뷰 코멘트(해결 여부 포함)와 내가 전에 만든 초안의 상태를 돌려준다."""
        pr_state = ctx.state.pr(ctx.pr_key)
        result = {
            "review_comments": ctx.source.review_history(),
            "my_drafts": pr_state["drafts"],
            "last_processed_head_sha": pr_state["last_head_sha"],
        }
        return _log("get_review_history", {}, result)

    # ---------------- 결정 도구 ----------------
    @tool
    def stay_silent(reason: str, evidence: list[str]) -> str:
        """개입할 이유가 없을 때 호출한다. 아무것도 게시하지 않고 보류 사유와 근거만 기록한다.

        evidence 에는 확인한 근거를 적는다 (예: 'diff: 공백만 변경', 'review c1: resolved in abc123').
        """
        if msg := _already_decided() or _old_drafts_unchecked():
            return _log("stay_silent", {"reason": reason}, msg)
        ctx.decision = {"action": "silent", "reason": reason, "evidence": evidence}
        ctx.recorder.decide("silent", reason, evidence)
        return _log("stay_silent", {"reason": reason, "evidence": evidence}, "기록했습니다. 아무것도 게시하지 않습니다.")

    @tool
    def save_review_draft(summary: str, comments: list[ReviewComment], evidence: list[str]) -> str:
        """근거가 붙은 리뷰 초안을 저장하고 draft_id를 돌려준다. 저장만 하고 게시하지 않는다.

        저장한 뒤 게시하려면 post_review(draft_id)를 호출해 사람 승인을 받는다.
        """
        # 초안을 거둔 뒤에는 이번 push의 다른 새 문제를 이어서 낼 수 있다
        retracted = ctx.decision is not None and ctx.decision["action"] == "retract"
        if msg := (None if retracted else _already_decided()) or _old_drafts_unchecked():
            return _log("save_review_draft", {"summary": summary}, msg)
        head = ctx.event.get("head_sha")
        draft = {
            "summary": summary,
            "comments": [c.model_dump() if isinstance(c, BaseModel) else dict(c) for c in comments],
            "evidence": evidence,
            "head_sha": head,
            "event_id": ctx.event.get("id"),
        }
        draft_id = ctx.state.add_draft(ctx.pr_key, draft)
        ctx.decision = {"action": "draft", "draft_id": draft_id, "reason": summary, "evidence": evidence}
        ctx.recorder.decide("draft", summary, evidence, draft_id=draft_id, draft=draft)
        return _log("save_review_draft", {"summary": summary, "n_comments": len(comments)}, f"초안 {draft_id} 저장")

    @tool
    def retract_draft(draft_id: str, reason: str, evidence: list[str]) -> str:
        """전에 만든 pending 초안이 새 push로 더 이상 맞지 않을 때 거둔다 (정정)."""
        if msg := _already_decided():
            return msg
        draft = ctx.state.get_draft(ctx.pr_key, draft_id)
        if draft is None:
            return _log("retract_draft", {"draft_id": draft_id}, f"{draft_id} 초안이 없습니다")
        if draft["status"] != "pending":
            return _log("retract_draft", {"draft_id": draft_id}, f"{draft_id} 는 이미 {draft['status']} 상태라 거둘 수 없습니다")
        # shortcut: 지적한 파일만 비교한다, 다른 파일에서 고친 경우까지 거두려면 판단 근거를 더 받아야 한다
        head = ctx.event.get("head_sha")
        paths = {c["path"] for c in draft["comments"]}
        if paths and all(ctx.source.file_at(p, head) == ctx.source.file_at(p, draft["head_sha"]) for p in paths):
            return _log("retract_draft", {"draft_id": draft_id, "reason": reason}, (
                f"거두지 않았습니다. {', '.join(sorted(paths))} 는 초안을 만든 뒤 바뀌지 않아 문제가 그대로 남아 있습니다. "
                f"{draft_id} 는 그대로 두고, 다른 새 문제가 없으면 stay_silent 를 호출하세요."))
        ctx.state.set_draft_status(ctx.pr_key, draft_id, "retracted", reason)
        ctx.decision = {"action": "retract", "draft_id": draft_id, "reason": reason, "evidence": evidence}
        ctx.recorder.decide("retract", reason, evidence, draft_id=draft_id)
        return _log("retract_draft", {"draft_id": draft_id, "reason": reason}, f"{draft_id} 거둠")

    # ---------------- 외부 영향 (승인 필요) ----------------
    @tool
    def post_review(draft_id: str) -> str:
        """저장한 초안을 PR에 게시한다. 사람 승인 뒤에만 실제로 실행된다."""
        draft = ctx.state.get_draft(ctx.pr_key, draft_id)
        if not ctx.can_post(draft_id):
            return _log("post_review", {"draft_id": draft_id}, f"{draft_id} 는 게시할 수 없는 상태입니다")
        ref = ctx.source.post_review({"pr": ctx.pr_key, "draft_id": draft_id, **draft})
        ctx.state.set_draft_status(ctx.pr_key, draft_id, "posted", f"approved, {ref}")
        return _log("post_review", {"draft_id": draft_id}, f"게시 완료 ({ref})")

    return [
        get_pr_diff,
        read_source_file,
        get_review_history,
        stay_silent,
        save_review_draft,
        retract_draft,
        post_review,
    ]


READ_TOOLS = {"get_pr_diff", "read_source_file", "get_review_history"}
DECISION_TOOLS = {"stay_silent", "save_review_draft", "retract_draft"}
APPROVAL_TOOLS = {"post_review"}
