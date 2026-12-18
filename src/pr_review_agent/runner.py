"""이벤트 재생 실행기: 시나리오 JSON의 이벤트를 차례로 에이전트에 넣고 기록을 남긴다."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from langchain_core.language_models import BaseChatModel
from langgraph.types import Command

from .agent import build_agent
from .context import EventContext
from .gate import duplicate_reason
from .profile import UserProfile, load_profile
from .recorder import RunRecorder
from .source import FixturePRSource
from .state import StateStore
from .tools import DECISION_TOOLS, THREAD_TOOLS

# (event, action_request) -> {"type": "approve" | "hold"} | {"type": "reject" | "revise", "message": "..."}
# hold: 지금은 게시하지 않고 초안을 pending 으로 남긴다. 사람이 나중에 게시하거나 거절한다 (MCP 서버)
DecideFn = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]


def load_scenario(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def scenario_profile(scenario: dict[str, Any], base_dir: Path, override: str | None) -> UserProfile:
    if override:
        return load_profile(override)
    prof = scenario.get("profile")
    if isinstance(prof, dict):
        return UserProfile(**prof)
    if isinstance(prof, str):
        return load_profile(base_dir / prof)
    return UserProfile()


def event_message(event: dict[str, Any], source: FixturePRSource) -> str:
    payload = {"pr": source.meta(), "event": {k: v for k, v in event.items() if k != "human_decision"}}
    return "새 PR 이벤트가 도착했습니다. 확인하고 결정하세요.\n" + json.dumps(payload, ensure_ascii=False, indent=2)


def _interrupts(result: Any) -> list[Any]:
    if isinstance(result, dict):
        return list(result.get("__interrupt__", []) or [])
    return list(getattr(result, "interrupts", []) or [])


def _missing_step(ctx: EventContext) -> tuple[str, set[str]] | None:
    """모델이 말로만 끝낸 경우, 아직 호출하지 않은 도구와 그 안내를 돌려준다."""
    if ctx.decision is None:
        return ("아직 결정 도구를 호출하지 않아 아무것도 기록되지 않았습니다. "
                "stay_silent, save_review_draft, retract_draft 중 하나를 지금 호출하세요."), DECISION_TOOLS
    if ctx.revision_request is not None:
        return (f"사용자가 초안 수정을 요청했습니다: {ctx.revision_request}\n"
                f"revise_draft(draft_id=\"{ctx.decision['draft_id']}\") 로 고치세요."), {"revise_draft"}
    if threads := ctx.unsettled_threads():
        ids = ", ".join(t["id"] for t in threads)
        return (f"내 스레드 {ids} 의 파일이 바뀌었는데 아직 정리하지 않았습니다. 원문으로 고쳐졌으면 resolve_thread 로 닫고, "
                "아직 남아 있으면 reply_to_thread 로 무엇이 남았는지 답하세요."), THREAD_TOOLS
    if ctx.can_post(ctx.decision.get("draft_id")) and ctx.decision.get("draft_id") not in ctx.held_drafts:
        return (f"초안 {ctx.decision['draft_id']} 의 게시 승인이 아직 요청되지 않았습니다. "
                f"post_review(draft_id=\"{ctx.decision['draft_id']}\") 를 지금 호출하세요."), {"post_review"}
    return None


def process_event(
    ctx: EventContext,
    event: dict[str, Any],
    decide: DecideFn,
    model: str | BaseChatModel | None = None,
    run_name: str | None = None,
) -> dict[str, Any]:
    ctx.event = event
    ctx.decision = None
    ctx.asked_old_drafts = False
    ctx.revision_request = None
    ctx.touched_threads = set()
    ctx.held_drafts = set()
    ctx.recorder.start_event(event)

    # 1) 같은 이벤트가 다시 온 경우: LLM 없이 침묵
    if reason := duplicate_reason(event, ctx.state, ctx.pr_key):
        ctx.decision = {"action": "silent", "reason": reason, "evidence": ["state: processed_events"], "by": "gate"}
        ctx.recorder.decide("silent", reason, ["state: processed_events"], by="gate")
        return ctx.decision

    # 2) Deep Agent 판단
    agent = build_agent(ctx, model)
    config = {
        "configurable": {"thread_id": f"{ctx.pr_key}:{event['id']}"},
        "run_name": run_name or f"pr-review:{event['id']}",
        "tags": ["pr-review-agent", ctx.profile.focus],
        "metadata": {"pr": ctx.pr_key, "event_id": event["id"], "event_type": event.get("type")},
    }
    result = agent.invoke({"messages": [{"role": "user", "content": event_message(event, ctx.source)}]}, config)

    # 3) 외부 영향 도구(post_review)는 사람 승인 뒤에만. 빠뜨린 단계는 최대 2번 다시 요청한다
    nudges = 0
    for _ in range(8):
        pending = _interrupts(result)
        if not pending:
            missing = _missing_step(ctx)
            if missing is None or nudges == 2:
                break
            nudges += 1
            text, ctx.force_tools = missing
            result = agent.invoke({"messages": [{"role": "user", "content": text}]}, config)
            continue
        value = pending[0].value
        decisions = []
        for req in value.get("action_requests", []):
            draft_id = req.get("args", {}).get("draft_id")
            if not ctx.can_post(draft_id):
                # 사람에게 묻지 않고 돌려보낸다. 사람의 거절이 아니므로 초안 상태도 바꾸지 않는다
                decisions.append({"type": "reject", "message": (
                    f"{draft_id} 는 이번 이벤트에서 저장한 초안이 아니라 게시할 수 없습니다. "
                    "새 문제면 save_review_draft 를 먼저 호출하고, 더 이상 맞지 않는 초안이면 retract_draft 로 거두세요.")})
                continue
            answer = decide(event, req)
            decisions.append(answer)
            ctx.recorder.human(answer["type"], answer.get("message"))
            if answer["type"] == "revise":
                # HITL 에는 거절로 돌려보내고, 초안은 pending 으로 둔 채 고치게 한다
                ctx.revision_request = answer.get("message") or "초안을 고쳐 주세요."
                decisions[-1] = {"type": "reject", "message": f"게시하지 않았습니다. 사용자의 수정 요청: {ctx.revision_request}"}
            elif answer["type"] == "hold":
                # 사람의 거절이 아니므로 초안은 pending 그대로 두고, 다시 게시를 요청하지 않게 한다
                ctx.held_drafts.add(draft_id)
                decisions[-1] = {"type": "reject", "message": (
                    "지금은 게시하지 않습니다. 초안은 그대로 두었고 사람이 나중에 게시할지 정합니다. "
                    "post_review 를 다시 호출하지 말고 끝내세요.")}
            elif answer["type"] == "reject":
                ctx.state.set_draft_status(ctx.pr_key, draft_id, "rejected", answer.get("message"))
        result = agent.invoke(Command(resume={"decisions": decisions}), config)

    if ctx.decision is None:
        ctx.decision = {"action": "none", "reason": "에이전트가 결정 도구를 호출하지 않았습니다", "evidence": []}
        ctx.recorder.decide("none", ctx.decision["reason"], [])

    final = result.get("messages", [])[-1].content if isinstance(result, dict) and result.get("messages") else ""
    ctx.decision["final_message"] = final if isinstance(final, str) else json.dumps(final, ensure_ascii=False)
    if ctx.decision["action"] != "none":  # 결정이 없으면 같은 이벤트가 다시 왔을 때 재검토한다
        ctx.state.mark_processed(ctx.pr_key, event["id"], event.get("head_sha"))
    return ctx.decision


def scenario_decider(mode: str) -> DecideFn:
    asked: dict[str, int] = {}

    def decide(event: dict[str, Any], req: dict[str, Any]) -> dict[str, Any]:
        if mode == "approve":
            return {"type": "approve"}
        if mode == "reject":
            return {"type": "reject", "message": "사용자가 게시를 거절했습니다."}
        if mode == "ask":
            print("\n--- 게시 승인 요청 ---")
            print(json.dumps(req.get("args", {}), ensure_ascii=False, indent=2))
            ans = input("게시할까요? [y=게시 / r=수정 요청 / N=거절] ").strip().lower()
            if ans == "y":
                return {"type": "approve"}
            if ans == "r":
                return {"type": "revise", "message": input("무엇을 고칠까요? ").strip()}
            msg = input("거절 사유(선택): ").strip() or "사용자가 게시를 거절했습니다."
            return {"type": "reject", "message": msg}
        # scenario: 시나리오에 적힌 사람의 결정을 재생. 승인 요청이 여러 번이면 human_decisions 를 차례로
        n = asked[event["id"]] = asked.get(event["id"], 0) + 1
        answers = event.get("human_decisions") or [event.get("human_decision")]
        answer = answers[n - 1] if n <= len(answers) else None
        return answer or {"type": "reject", "message": "시나리오에 결정이 없어 보류합니다."}

    return decide


def run_scenario(
    path: str | Path,
    decision_mode: str = "scenario",
    profile_path: str | None = None,
    out_dir: str | Path = "runs",
    model: str | BaseChatModel | None = None,
) -> dict[str, Any]:
    path = Path(path)
    scenario = load_scenario(path)
    profile = scenario_profile(scenario, path.parent, profile_path)
    name = scenario.get("name", path.stem) + ("" if not profile_path else f"__{Path(profile_path).stem}")
    source = FixturePRSource(scenario["pr"])
    state = StateStore(scenario.get("initial_state"))
    recorder = RunRecorder(name, profile.to_dict())
    recorder.record["title"] = scenario.get("title")
    recorder.record["expect"] = scenario.get("expect")
    return run_events(name, scenario["events"], source, state, recorder, profile,
                      scenario_decider(decision_mode), out_dir, model)


def run_events(
    name: str,
    events: list[dict[str, Any]],
    source: Any,
    state: StateStore,
    recorder: RunRecorder,
    profile: UserProfile,
    decide: DecideFn,
    out_dir: str | Path,
    model: str | BaseChatModel | None = None,
) -> dict[str, Any]:
    """이벤트를 차례로 처리하고 실행 기록을 쓴다. source 는 FixturePRSource 또는 GitHubPRSource."""
    ctx = EventContext(profile=profile, source=source, state=state, recorder=recorder)
    decisions = [process_event(ctx, ev, decide, model=model, run_name=f"{name}:{ev['id']}") for ev in events]

    recorder.record["final_state"] = state.data
    recorder.record["outbox"] = source.outbox
    recorder.record["final_review_history"] = source.review_history()
    out = recorder.write(Path(out_dir) / f"{name}.json")
    return {"name": name, "decisions": decisions, "record_path": str(out), "outbox": source.outbox}
