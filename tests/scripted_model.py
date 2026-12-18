"""API 키 없이 에이전트 배선을 시험하는 스크립트형 채팅 모델.

각 호출마다 미리 정한 AIMessage(도구 호출 포함)를 차례로 돌려준다.
판단 품질이 아니라 도구, 상태, 승인 흐름, 기록이 맞게 이어지는지를 본다.
"""

from __future__ import annotations

import itertools
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

_ids = itertools.count(1)


def call(name: str, **args: Any) -> dict:
    return {"name": name, "args": args, "id": f"call_{next(_ids)}", "type": "tool_call"}


def say(text: str = "", *tool_calls: dict) -> AIMessage:
    return AIMessage(content=text, tool_calls=list(tool_calls))


class ScriptedChatModel(BaseChatModel):
    script: list[AIMessage]
    calls: int = 0
    # bind_tools 호출마다 (도구 이름들, tool_choice)
    bound: list = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, tool_choice=None, **kwargs):  # noqa: D401
        self.bound.append(({getattr(t, "name", None) for t in tools}, tool_choice))
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        if self.calls >= len(self.script):
            msg = AIMessage(content="(스크립트 끝)")
        else:
            msg = self.script[self.calls]
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=msg)])
