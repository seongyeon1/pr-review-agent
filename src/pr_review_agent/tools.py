"""에이전트 도구.

읽기 도구 (원문과 이전 상태 확인):
  - get_pr_diff, read_source_file, get_review_history
결정 도구 (이벤트마다 정확히 하나):
  - stay_silent, save_review_draft, retract_draft
  - revise_draft: 사람이 수정을 요청했을 때 이번 초안을 고친다
내 스레드 관리 (승인 없이 실행, 내가 단 스레드만):
  - reply_to_thread, resolve_thread
외부에 영향을 주는 도구 (사람 승인 후에만 실행):
  - post_review
"""

from __future__ import annotations

import re
from typing import Literal

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from .context import EventContext
from .source import AGENT_AUTHOR

Verdict = Literal["COMMENT", "REQUEST_CHANGES"]


class ReviewComment(BaseModel):
    path: str = Field(description="파일 경로")
    line: int = Field(description="새 코드 기준 라인 번호")
    severity: Literal["bug", "security", "style"] = Field(description="문제 종류")
    body: str = Field(description="리뷰 코멘트 본문. 왜 문제인지와 고치는 방법을 짧게.")
    suggestion: str | None = Field(
        default=None,
        description="line 한 줄(start_line 이 있으면 start_line~line 범위)을 통째로 대신할 코드. "
        "GitHub 수정 제안으로 붙어 그대로 적용되므로, 범위 밖의 줄을 넣지 않는다. 고칠 코드가 분명할 때만 쓴다.",
    )
    start_line: int | None = Field(
        default=None, description="suggestion 이 여러 줄을 바꿀 때 바꿀 범위의 첫 줄 번호. 이때 line 은 범위의 마지막 줄."
    )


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

    def _comments(comments: list) -> list[dict]:
        return [c.model_dump() if isinstance(c, BaseModel) else dict(c) for c in comments]

    def _duplicates(comments: list[dict]) -> list[str]:
        """이미 낸 지적(내 open 스레드, 게시·거절된 초안)과 같은 자리의 코멘트."""
        # shortcut: 같은 파일 ±2줄이면 같은 지적으로 본다, 줄이 크게 밀리는 push 에서는 놓친다
        prior = [(f"스레드 {t['id']}", t) for t in ctx.source.review_history()
                 if t["author"] == AGENT_AUTHOR and t["status"] == "open"]
        prior += [(f"{d['status']} 초안 {i}", c) for i, d in ctx.state.pr(ctx.pr_key)["drafts"].items()
                  if d["status"] in ("posted", "rejected") for c in d["comments"]]
        return [f"{c['path']}:{c['line']} -> 이미 {label} ({p['path']}:{p['line']})"
                for c in comments for label, p in prior
                if c["path"] == p["path"] and abs(c["line"] - p["line"]) <= 2]

    def _old_drafts_unchecked() -> str | None:
        """이전 pending 초안이나, 파일이 바뀐 내 open 스레드가 있으면 침묵이나 새 초안을 받기 전에 한 번만 되묻는다."""
        old = [
            f"초안 {draft_id}: {c['path']}:{c['line']} {c['body']}"
            for draft_id, d in ctx.state.pr(ctx.pr_key)["drafts"].items()
            if d["status"] == "pending"
            for c in d["comments"]
        ]
        threads = [f"스레드 {t['id']}: {t['path']}:{t['line']} {t['body']}" for t in ctx.unsettled_threads()]
        if not (old or threads) or ctx.asked_old_drafts:
            return None
        ctx.asked_old_drafts = True
        return (
            "아직 기록하지 않았습니다. 먼저 정리할 것이 있습니다.\n" + "\n".join(old + threads) + "\n"
            "초안의 문제가 이번 push로 고쳐졌으면 retract_draft 를 호출하세요. 해결됐다는 내용은 새 초안으로 만들지 않습니다. "
            "스레드는 파일이 바뀌었으니, 원문으로 고쳐진 것을 확인했으면 resolve_thread 로 닫으세요. "
            "그대로 남아 있으면 방금 호출한 도구를 다시 호출하세요."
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
    def save_review_draft(
        summary: str, comments: list[ReviewComment], evidence: list[str], verdict: Verdict = "COMMENT"
    ) -> str:
        """근거가 붙은 리뷰 초안을 저장하고 draft_id를 돌려준다. 저장만 하고 게시하지 않는다.

        summary 는 리뷰 본문이다. 무엇이 왜 문제이고 어떻게 고치면 되는지 읽는 순서대로 2~4문장으로 쓴다.
        verdict 는 머지 전에 꼭 고쳐야 하는 장애·보안 문제면 REQUEST_CHANGES, 아니면 COMMENT.
        저장한 뒤 게시하려면 post_review(draft_id)를 호출해 사람 승인을 받는다.
        """
        # 초안을 거둔 뒤에는 이번 push의 다른 새 문제를 이어서 낼 수 있다
        retracted = ctx.decision is not None and ctx.decision["action"] == "retract"
        if msg := (None if retracted else _already_decided()) or _old_drafts_unchecked():
            return _log("save_review_draft", {"summary": summary}, msg)
        if dup := _duplicates(_comments(comments)):
            return _log("save_review_draft", {"summary": summary}, (
                "저장하지 않았습니다. 이미 낸 지적과 같은 자리입니다.\n" + "\n".join(dup) + "\n"
                "내 open 스레드의 문제가 그대로면 reply_to_thread 로 아직 남아 있다고 답하세요. "
                "거절된 지적은 다시 내지 않습니다. 다른 새 문제가 없으면 stay_silent 를 호출하세요."))
        head = ctx.event.get("head_sha")
        draft = {
            "summary": summary,
            "comments": _comments(comments),
            "evidence": evidence,
            "verdict": verdict,
            "head_sha": head,
            "event_id": ctx.event.get("id"),
        }
        draft_id = ctx.state.add_draft(ctx.pr_key, draft)
        ctx.decision = {"action": "draft", "draft_id": draft_id, "reason": summary, "evidence": evidence}
        ctx.recorder.decide("draft", summary, evidence, draft_id=draft_id, draft=draft)
        return _log("save_review_draft", {"summary": summary, "n_comments": len(comments)}, f"초안 {draft_id} 저장")

    @tool
    def revise_draft(
        draft_id: str, summary: str, comments: list[ReviewComment], evidence: list[str], verdict: Verdict = "COMMENT"
    ) -> str:
        """사람이 게시 대신 수정을 요청했을 때, 이번 이벤트의 초안을 요청대로 고친다. 고친 뒤 post_review 를 다시 호출한다."""
        if ctx.revision_request is None or not ctx.can_post(draft_id):
            return _log("revise_draft", {"draft_id": draft_id}, "사람이 이번 초안의 수정을 요청했을 때만 고칠 수 있습니다")
        draft = ctx.state.get_draft(ctx.pr_key, draft_id)
        draft.update(summary=summary, comments=_comments(comments), evidence=evidence, verdict=verdict)
        draft.setdefault("history", []).append({"status": "revised", "note": ctx.revision_request})
        ctx.revision_request = None
        ctx.decision.update(reason=summary, evidence=evidence)
        ctx.recorder.decide("draft", summary, evidence, draft_id=draft_id, draft=draft)
        return _log("revise_draft", {"draft_id": draft_id, "n_comments": len(comments)}, f"{draft_id} 수정. 이제 post_review 를 다시 호출하세요.")

    # ---------------- 내 스레드 관리 (승인 없이) ----------------
    def _own_thread(comment_id: str) -> dict | str:
        thread = ctx.source.thread(comment_id)
        if thread is None:
            return f"{comment_id} 스레드가 없습니다"
        if thread["author"] != AGENT_AUTHOR:
            return f"{comment_id} 는 내가 단 스레드가 아니라 건드릴 수 없습니다"
        return thread

    @tool
    def reply_to_thread(comment_id: str, body: str) -> str:
        """내가 단 리뷰 스레드에 짧은 답글을 단다 (예: 작성자의 '수정했어요'에 확인 답장). 사람 승인 없이 바로 게시된다."""
        thread = _own_thread(comment_id)
        if isinstance(thread, str):
            return _log("reply_to_thread", {"comment_id": comment_id}, thread)
        ctx.touched_threads.add(comment_id)
        return _log("reply_to_thread", {"comment_id": comment_id, "body": body}, ctx.source.reply(comment_id, body))

    @tool
    def resolve_thread(comment_id: str, reason: str, evidence: list[str]) -> str:
        """내가 단 리뷰 스레드의 문제가 고쳐진 것을 원문으로 확인했을 때 스레드를 닫는다. 사람 승인 없이 바로 반영된다."""
        thread = _own_thread(comment_id)
        if isinstance(thread, str):
            return _log("resolve_thread", {"comment_id": comment_id}, thread)
        if thread["status"] != "open":
            return _log("resolve_thread", {"comment_id": comment_id}, f"{comment_id} 는 이미 {thread['status']} 입니다")
        if ctx.unchanged({thread["path"]}, thread.get("sha")):
            return _log("resolve_thread", {"comment_id": comment_id, "reason": reason}, (
                f"닫지 않았습니다. {thread['path']} 는 코멘트를 단 뒤 바뀌지 않아 문제가 그대로 남아 있습니다."))
        ctx.touched_threads.add(comment_id)
        ref = ctx.source.resolve(comment_id, ctx.event.get("head_sha"))
        return _log("resolve_thread", {"comment_id": comment_id, "reason": reason, "evidence": evidence}, ref)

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
        paths = {c["path"] for c in draft["comments"]}
        if ctx.unchanged(paths, draft["head_sha"]):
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
        revise_draft,
        reply_to_thread,
        resolve_thread,
        post_review,
    ]


READ_TOOLS = {"get_pr_diff", "read_source_file", "get_review_history"}
DECISION_TOOLS = {"stay_silent", "save_review_draft", "retract_draft"}
THREAD_TOOLS = {"reply_to_thread", "resolve_thread"}
APPROVAL_TOOLS = {"post_review"}
