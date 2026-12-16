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

# (event, action_request) -> {"type": "approve"} | {"type": "reject", "message": "..."}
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


def process_event(
    ctx: EventContext,
    event: dict[str, Any],
    decide: DecideFn,
    model: str | BaseChatModel | None = None,
    run_name: str | None = None,
) -> dict[str, Any]:
    ctx.event = event
    ctx.decision = None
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

    # 3) 외부 영향 도구(post_review)는 사람 승인 뒤에만
    for _ in range(5):
        pending = _interrupts(result)
        if not pending:
            break
        value = pending[0].value
        decisions = []
        for req in value.get("action_requests", []):
            answer = decide(event, req)
            decisions.append(answer)
            ctx.recorder.human(answer["type"], answer.get("message"))
            if answer["type"] == "reject":
                draft_id = req.get("args", {}).get("draft_id")
                if draft_id and ctx.state.get_draft(ctx.pr_key, draft_id):
                    ctx.state.set_draft_status(ctx.pr_key, draft_id, "rejected", answer.get("message"))
        result = agent.invoke(Command(resume={"decisions": decisions}), config)

    if ctx.decision is None:
        ctx.decision = {"action": "none", "reason": "에이전트가 결정 도구를 호출하지 않았습니다", "evidence": []}
        ctx.recorder.decide("none", ctx.decision["reason"], [])

    final = result.get("messages", [])[-1].content if isinstance(result, dict) and result.get("messages") else ""
    ctx.decision["final_message"] = final if isinstance(final, str) else json.dumps(final, ensure_ascii=False)
    ctx.state.mark_processed(ctx.pr_key, event["id"], event.get("head_sha"))
    return ctx.decision


def scenario_decider(mode: str) -> DecideFn:
    def decide(event: dict[str, Any], req: dict[str, Any]) -> dict[str, Any]:
        if mode == "approve":
            return {"type": "approve"}
        if mode == "reject":
            return {"type": "reject", "message": "사용자가 게시를 거절했습니다."}
        if mode == "ask":
            print("\n--- 게시 승인 요청 ---")
            print(json.dumps(req.get("args", {}), ensure_ascii=False, indent=2))
            ans = input("게시할까요? [y/N] ").strip().lower()
            if ans == "y":
                return {"type": "approve"}
            msg = input("거절 사유(선택): ").strip() or "사용자가 게시를 거절했습니다."
            return {"type": "reject", "message": msg}
        # scenario: 시나리오에 적힌 사람의 결정을 재생
        return event.get("human_decision") or {"type": "reject", "message": "시나리오에 결정이 없어 보류합니다."}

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
    ctx = EventContext(profile=profile, source=source, state=state, recorder=recorder)

    decide = scenario_decider(decision_mode)
    decisions = [process_event(ctx, ev, decide, model=model, run_name=f"{name}:{ev['id']}") for ev in scenario["events"]]

    recorder.record["final_state"] = state.data
    recorder.record["outbox"] = source.outbox
    out = recorder.write(Path(out_dir) / f"{name}.json")
    return {"name": name, "decisions": decisions, "record_path": str(out), "outbox": source.outbox}
