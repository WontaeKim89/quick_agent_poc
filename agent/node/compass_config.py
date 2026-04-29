"""Compass 노드 동작 파라미터.

프로젝트별 차이(언어 컨벤션, 질문 개수 등)는 이 설정으로 흡수한다.
디폴트는 한국어 명령형 컨벤션(40자, '줘' 종료, 3개)이다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class CompassConfig:
    max_length: int = 40
    required_count: int = 3
    required_suffix: str = "줘"
    max_attempts: int = 2
    llm_timeout_seconds: int = 15
    system_prompt_override: Optional[str] = None


def get_compass_config() -> CompassConfig:
    """env 우선, 없으면 디폴트. 프로젝트 단위 override 진입점."""
    return CompassConfig(
        max_length=int(os.getenv("COMPASS_MAX_LENGTH", "40")),
        required_count=int(os.getenv("COMPASS_REQUIRED_COUNT", "3")),
        required_suffix=os.getenv("COMPASS_REQUIRED_SUFFIX", "줘"),
        max_attempts=int(os.getenv("COMPASS_MAX_ATTEMPTS", "2")),
        llm_timeout_seconds=int(os.getenv("COMPASS_LLM_TIMEOUT", "15")),
        system_prompt_override=os.getenv("COMPASS_SYSTEM_PROMPT") or None,
    )
