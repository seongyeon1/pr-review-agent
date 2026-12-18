"""실제 GitHub PR 하나를 처리하는 공통 동작. CLI(`review` 명령)와 MCP 서버가 함께 쓴다."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from langchain_core.language_models import BaseChatModel

from .github import GitHubPRSource, next_event, parse_pr_ref
from .profile import load_profile
from .recorder import RunRecorder
from .runner import DecideFn, run_events
from .state import StateStore

SourceFactory = Callable[[str, str, int], Any]


def open_pr(pr_ref: str, state_path: str | Path, source_factory: SourceFactory = GitHubPRSource):
    owner, repo, number = parse_pr_ref(pr_ref)
    source = source_factory(owner, repo, number)
    state = StateStore.load(state_path)
    return source, state


def review_once(
    pr_ref: str,
    decide: DecideFn,
    state_path: str | Path,
    out_dir: str | Path,
    profile_path: str | None = None,
    model: str | BaseChatModel | None = None,
    source_factory: SourceFactory = GitHubPRSource,
) -> dict[str, Any] | None:
    """마지막 실행 이후 새로 생긴 이벤트 하나(새 커밋, 없으면 내 스레드의 새 답글)를 처리한다. 없으면 None."""
    source, state = open_pr(pr_ref, state_path, source_factory)
    pr_state = state.pr(source.key)
    if pr_state["last_head_sha"]:
        source.compare_base = pr_state["last_head_sha"]
    event = next_event(source, pr_state)
    if event is None:
        return None
    profile = load_profile(profile_path)
    name = f"{source.key.replace('/', '_').replace('#', '_')}_{event['id']}"
    try:
        res = run_events(name, [event], source, state, RunRecorder(name, profile.to_dict()), profile,
                         decide, out_dir, model)
    finally:
        state.save()  # 중간에 실패해도 그때까지 만든 초안·처리 기록은 남긴다
    drafts = state.pr(source.key)["drafts"]
    return {**res, "pr": source.key, "event": event,
            "drafts": {d["draft_id"]: drafts[d["draft_id"]] for d in res["decisions"] if d.get("draft_id") in drafts}}


def pending_drafts(pr_ref: str, state_path: str | Path, source_factory: SourceFactory = GitHubPRSource) -> dict[str, Any]:
    source, state = open_pr(pr_ref, state_path, source_factory)
    drafts = state.pr(source.key)["drafts"]
    return {"pr": source.key, "head_sha": source.head_sha,
            "drafts": {i: d for i, d in drafts.items() if d["status"] == "pending"}}


def _pending(state: StateStore, key: str, draft_id: str) -> dict[str, Any]:
    draft = state.get_draft(key, draft_id)
    if draft is None:
        raise ValueError(f"{key} 에 {draft_id} 초안이 없습니다")
    if draft["status"] != "pending":
        raise ValueError(f"{draft_id} 는 이미 {draft['status']} 상태라 바꿀 수 없습니다")
    return draft


def post_draft(pr_ref: str, draft_id: str, state_path: str | Path,
               source_factory: SourceFactory = GitHubPRSource) -> str:
    """사람이 승인한 pending 초안을 PR에 게시한다. 초안을 만든 뒤 새 커밋이 있으면 게시하지 않는다."""
    source, state = open_pr(pr_ref, state_path, source_factory)
    draft = _pending(state, source.key, draft_id)
    if draft.get("head_sha") and draft["head_sha"] != source.head_sha:
        raise ValueError(
            f"{draft_id} 는 {draft['head_sha'][:7]} 기준 초안인데 PR head 가 {source.head_sha[:7]} 로 바뀌었습니다. "
            "이미 고쳐진 문제일 수 있으니 review_pr 를 다시 돌리세요.")
    ref = source.post_review({"pr": source.key, "draft_id": draft_id, **draft})
    state.set_draft_status(source.key, draft_id, "posted", f"approved, {ref}")
    state.save()
    return ref


def reject_draft(pr_ref: str, draft_id: str, reason: str, state_path: str | Path,
                 source_factory: SourceFactory = GitHubPRSource) -> None:
    """pending 초안을 거절로 기록한다. 거절한 지적은 다음 이벤트에서 다시 내지 않는다."""
    source, state = open_pr(pr_ref, state_path, source_factory)
    _pending(state, source.key, draft_id)
    state.set_draft_status(source.key, draft_id, "rejected", reason or "사용자가 게시를 거절했습니다.")
    state.save()
