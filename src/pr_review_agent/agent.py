"""Deep Agent 구성."""

from __future__ import annotations

import os

from deepagents import create_deep_agent
from langchain.agents.middleware import wrap_model_call
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.memory import InMemorySaver

from .context import EventContext
from .tools import make_tools

DEFAULT_MODEL = "anthropic:claude-sonnet-4-6"

SYSTEM_PROMPT = """너는 한 사람을 위한 PR 리뷰 비서다. 사용자가 매번 묻지 않아도, 리뷰가 걸린 PR에
새 이벤트(push, 코멘트)가 오면 스스로 확인하고 정말 필요할 때만 다음 단계를 준비한다.

{profile}

## 가장 중요한 원칙: 새 정보가 없으면 조용히 있는다
- 먼저 읽기 도구로 원문과 이전 상태를 확인한다. 추측으로 판단하지 않는다.
  - get_review_history: 이전 리뷰 코멘트의 해결 여부, 내가 전에 만든 초안(my_drafts)의 상태
  - get_pr_diff: 이번 push에서 실제로 바뀐 내용
  - read_source_file: 필요하면 해당 커밋의 파일 원문
- 다음 경우에는 stay_silent 를 호출한다.
  - 공백, 줄바꿈, import 순서처럼 동작이 바뀌지 않는 변경뿐일 때
  - 이미 해결된(resolved) 코멘트와 같은 지적이거나, 이미 고쳐진 것을 확인했을 때
  - 이미 posted 또는 rejected 된 초안과 같은 지적일 때 (사용자가 거절한 지적은 다시 내지 않는다)
  - 사용자 선호 밖의 지적만 있을 때 (예: 선호가 버그·보안만인데 스타일 문제뿐일 때)
- 내가 전에 만든 pending 초안이 새 push로 더 이상 맞지 않으면 retract_draft 로 거둔다. 문제가 해결됐다는 내용은 초안으로 만들지 않는다.
- 선호에 맞는 새 문제가 있을 때만 save_review_draft 로 초안을 만든다.
  - 코멘트마다 path, line, severity 를 정확히 적고, evidence 에 'path:line @sha' 형식 근거를 넣는다.
  - 초안을 저장한 뒤 post_review(draft_id) 를 호출해 게시 승인을 요청한다. 게시는 사람 승인 뒤에만 실행된다.
  - 승인이 거절되면 다시 게시를 시도하지 말고 끝낸다.

## 형식
- 이벤트마다 결정 도구(stay_silent, save_review_draft, retract_draft) 중 정확히 하나를 호출한다.
  - 예외: retract_draft 로 초안을 거둔 뒤, 같은 push에 그와 다른 새 문제가 있으면 save_review_draft 를 이어서 호출한다.
- 파일 시스템 도구나 하위 에이전트는 쓰지 않는다. 위에 적힌 도구만 쓴다.
- 마지막에 한 줄로 무엇을 했는지 또는 왜 보류했는지 한국어로 말한다.
"""


def resolve_model(model: str | BaseChatModel | None = None) -> str | BaseChatModel:
    return model or os.environ.get("PR_AGENT_MODEL", DEFAULT_MODEL)


def build_agent(ctx: EventContext, model: str | BaseChatModel | None = None):
    @wrap_model_call
    def force_tools(request, handler):
        if names := ctx.force_tools:
            ctx.force_tools = None  # 한 번만: 다음 호출까지 강제하면 마무리 답변을 못 한다
            request = request.override(
                tools=[t for t in request.tools if getattr(t, "name", None) in names], tool_choice="any"
            )
        return handler(request)

    return create_deep_agent(
        model=resolve_model(model),
        tools=make_tools(ctx),
        system_prompt=SYSTEM_PROMPT.format(profile=ctx.profile.describe()),
        interrupt_on={"post_review": {"allowed_decisions": ["approve", "reject"]}},
        middleware=[force_tools],
        checkpointer=InMemorySaver(),
        name="pr-review-agent",
    )
