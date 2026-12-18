"""Deep Agent 구성."""

from __future__ import annotations

import os

from deepagents import ProviderProfile, create_deep_agent, register_provider_profile
from langchain.agents.middleware import wrap_model_call
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.memory import InMemorySaver

from .context import EventContext
from .tools import make_tools

DEFAULT_MODEL = "anthropic:claude-sonnet-4-6"

# 클라이언트 기본 타임아웃이 없어(None) 응답이 오지 않으면 재생이 영원히 멈춘다
for _provider in ("anthropic", "upstage"):
    register_provider_profile(_provider, ProviderProfile(init_kwargs={"timeout": 120, "max_retries": 2}))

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
  - summary 는 리뷰 본문이다. 무엇이 왜 문제이고 어떻게 고치는지 읽는 순서대로 짧게 쓴다.
  - 머지 전에 꼭 고쳐야 하는 장애·보안 문제면 verdict 를 REQUEST_CHANGES, 아니면 COMMENT 로 한다.
  - 고칠 코드가 분명하면 코멘트에 suggestion(그 줄을 대신할 코드)을 붙인다. 여러 줄을 바꾸면 start_line~line 으로 범위를 정하고, suggestion 에는 그 범위만 넣는다.
  - 사용자가 수정을 요청하면 revise_draft 로 요청대로 고친 뒤 post_review 를 다시 호출한다.
  - 그냥 거절되면 다시 게시를 시도하지 말고 끝낸다.

## 내 리뷰 스레드 관리 (승인 없이 해도 된다)
- get_review_history 의 review_comments 중 author 가 pr-review-agent 인 open 스레드는 내가 단 지적이다.
- 그 문제가 고쳐졌는지 diff 나 원문으로 확인하고, 고쳐졌으면 resolve_thread 로 닫는다. 작성자가 고쳤다고 말만 하면 닫지 않는다.
- 작성자가 내 스레드에 답글을 달았으면 reply_to_thread 로 확인 결과를 한두 문장으로 답한다.
- 내 스레드의 문제가 아직 남아 있으면 새 초안을 만들지 않고 그 스레드에 답글로 알린다.
- 다른 사람이 단 스레드에는 쓰지 않는다.
- 스레드를 정리했어도 결정 도구는 따로 하나 호출한다. 새 문제가 없으면 stay_silent.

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
