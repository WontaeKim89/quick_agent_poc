"""Compass 노드: 응답 생성 후 꼬리질문 N개를 LLM 으로 만들어 state 에 저장한다.

요구 규격:
- 디폴트: 정확히 3개, 각 40자 이내, 모두 '줘'로 끝나는 한국어 명령형
- 규격은 CompassConfig 로 프로젝트별 override 가능
- final_response 가 비어있으면 skip (graceful)
- LLM/검증 실패 시 graceful degrade — 빈 dict 반환, answer stream 영향 없음

LLM 호출은 OpenAI structured output(`with_structured_output`) 으로 형식 강제.
schema 가 list 길이/원소 타입을 보장하므로 regex 파싱 불필요.
"""

from __future__ import annotations

import asyncio
from typing import Callable, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field

from agent.main import llm
from agent.node.compass_config import CompassConfig, get_compass_config
from agent.prompts.compass_prompts import (
    COMPASS_SYSTEM_PROMPT,
    COMPASS_USER_PROMPT_TEMPLATE,
)
from agent.schema.state import AgentState
from api.core.logger import APILogger

try:
    from langfuse.decorators import observe as _langfuse_observe
except ImportError:  # langfuse 미설치 환경에서 데코레이터 no-op 폴백.

    def _langfuse_observe(name=None, **kwargs):  # type: ignore[misc]
        def decorator(fn):
            return fn

        return decorator


logger = APILogger()


class FollowupQuestions(BaseModel):
    """꼬리질문 N개 (구조화 출력 schema)."""

    questions: list[str] = Field(
        description=(
            "지정된 개수의 한국어 꼬리질문. 각 질문은 길이 제한 이내이며, "
            "지정된 접미사로 끝나는 명령형. 의미상 우선순위가 높은 질문이 1번."
        ),
    )


def should_run_compass(state: AgentState) -> bool:
    """trigger 게이트. final_response 가 의미 있게 채워졌을 때만 동작.

    프로젝트별로 다른 게이트가 필요하면 이 함수를 monkeypatch 또는
    별도 함수로 교체해 주입한다.
    """
    final = state.final_response or ""
    return bool(final.strip())


def validate_questions(
    questions: list[str], cfg: Optional[CompassConfig] = None
) -> Optional[list[str]]:
    """안전망 검증. 통과 시 정확히 required_count 개 반환, 실패 시 None.

    structured output 이 list 길이/타입을 1차 보장하므로
    여기서는 길이·접미사·개수만 마지막으로 확인한다.
    """
    cfg = cfg or get_compass_config()
    if len(questions) < cfg.required_count:
        return None
    candidate = [q.strip() for q in questions[: cfg.required_count] if q and q.strip()]
    if len(candidate) < cfg.required_count:
        return None
    for q in candidate:
        if len(q) > cfg.max_length:
            return None
        if not q.endswith(cfg.required_suffix):
            return None
    return candidate


def _diagnose_failure(parsed: list[str], cfg: CompassConfig) -> str:
    """validate 실패 시 사유 문자열 (regen prompt 에 inject 용)."""
    if len(parsed) < cfg.required_count:
        return (
            f"질문 개수가 {len(parsed)}개로 {cfg.required_count}개 미만입니다. "
            f"정확히 {cfg.required_count}개 생성하세요."
        )
    candidate = parsed[: cfg.required_count]
    too_long = [q for q in candidate if len(q) > cfg.max_length]
    if too_long:
        return (
            f"앞 {cfg.required_count}개 중 {len(too_long)}개가 "
            f"{cfg.max_length}자 초과입니다. 각 질문을 {cfg.max_length}자 이내로 줄이세요."
        )
    bad_suffix = [q for q in candidate if not q.endswith(cfg.required_suffix)]
    if bad_suffix:
        return (
            f"앞 {cfg.required_count}개 중 {len(bad_suffix)}개가 "
            f"'{cfg.required_suffix}'로 끝나지 않습니다. "
            f"모든 질문을 '{cfg.required_suffix}'로 끝내세요."
        )
    return "알 수 없는 검증 실패."


def _resolve_system_prompt(cfg: CompassConfig) -> str:
    return cfg.system_prompt_override or COMPASS_SYSTEM_PROMPT


async def _generate_once(
    state: AgentState,
    cfg: CompassConfig,
    prev_failure: Optional[tuple[list[str], str]] = None,
) -> list[str]:
    """LLM 1회 호출. structured output 으로 list[str] 반환."""
    user_msg = COMPASS_USER_PROMPT_TEMPLATE.format(
        user_query=state.user_query or "",
        final_response=state.final_response or "",
        required_count=cfg.required_count,
        max_length=cfg.max_length,
        required_suffix=cfg.required_suffix,
    )
    if prev_failure is not None:
        prev_questions, reason = prev_failure
        user_msg += (
            "\n\n[직전 시도 실패]\n"
            f"이전 출력: {prev_questions}\n"
            f"실패 사유: {reason}\n"
            "위 사유를 고려해 다시 생성하세요."
        )
    messages = [
        SystemMessage(content=_resolve_system_prompt(cfg)),
        HumanMessage(content=user_msg),
    ]
    structured = llm.with_structured_output(
        FollowupQuestions, method="json_schema", strict=True
    )
    result: FollowupQuestions = await asyncio.wait_for(
        structured.ainvoke(messages), timeout=cfg.llm_timeout_seconds
    )
    return list(result.questions or [])


@_langfuse_observe(name="compass_node")
async def compass_node(
    state: AgentState,
    config: Optional[RunnableConfig] = None,
    *,
    cfg: Optional[CompassConfig] = None,
    gate: Optional[Callable[[AgentState], bool]] = None,
) -> dict:
    """꼬리질문 N개 생성 → state 에 저장.

    실패 시 graceful degrade — 빈 dict 반환으로 통과한다.
    `cfg` / `gate` 인자는 테스트·확장점 주입용 (프로덕션은 디폴트 사용).
    """
    cfg = cfg or get_compass_config()
    gate = gate or should_run_compass

    if not gate(state):
        return {}

    questions: Optional[list[str]] = None
    prev_failure: Optional[tuple[list[str], str]] = None
    try:
        for _attempt in range(cfg.max_attempts):
            parsed = await _generate_once(state, cfg, prev_failure=prev_failure)
            validated = validate_questions(parsed, cfg)
            if validated is not None:
                questions = validated
                break
            prev_failure = (parsed, _diagnose_failure(parsed, cfg))
    except Exception as e:
        logger.warning(
            f"[compass_node] LLM 호출/검증 실패 — skip: {type(e).__name__}: {e}"
        )
        return {}

    if questions is None:
        logger.warning("[compass_node] all attempts failed — skip")
        return {}

    return {"followup_questions": questions}
