"""사용자 프로필: 대상, 목표, 선호 한 가지."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

Focus = Literal["bugs_security", "include_style"]


@dataclass
class UserProfile:
    name: str = "성연"
    role: str = "백엔드 개발자"
    goal: str = "내 리뷰가 걸린 PR에서 장애와 보안 위험을 놓치지 않기"
    # 선호: bugs_security 는 스타일 지적을 하지 않고, include_style 은 스타일도 지적한다.
    focus: Focus = "bugs_security"

    def describe(self) -> str:
        focus_text = {
            "bugs_security": "버그, 장애, 보안 위험만 지적한다. 이름, 포맷, 주석 같은 스타일 문제는 지적하지 않는다.",
            "include_style": "버그와 보안 위험에 더해, 읽기 어려운 이름이나 빠진 docstring 같은 스타일 문제도 지적한다.",
        }[self.focus]
        return (
            f"사용자: {self.name} ({self.role})\n"
            f"목표: {self.goal}\n"
            f"선호: {focus_text}"
        )

    def to_dict(self) -> dict:
        return asdict(self)


def load_profile(path: str | Path | None) -> UserProfile:
    if path is None:
        return UserProfile()
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return UserProfile(**data)
