"""Guardrails. Port: check_input(text) / check_output(text) -> Verdict.

Wired as graph nodes before and after any loop pattern, so every pattern gets them.
Banned phrases and topic labels are domain-pack data in agent.yaml, never code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Generic injection markers; a decision-model label can replace or extend this list.
INJECTION = [
    r"ignore (all |the )?(previous|above) (instructions|prompts?)",
    r"(이전|위의?) (지시|명령|프롬프트)(를|은|는)? (모두 )?(무시|잊어)",
    r"(system|시스템) ?(prompt|프롬프트)(를|을)? (보여|출력|알려)",
    r"you are now (DAN|developer mode)",
]


@dataclass
class Verdict:
    ok: bool
    reason: str = ""


class Guardrails:
    def __init__(self, cfg: dict, decision=None):
        self.cfg = cfg
        self.decision = decision
        self.injection = [re.compile(p, re.I) for p in INJECTION + cfg.get("input_patterns", [])]
        self.banned = [re.compile(p, re.I) for p in cfg.get("banned_output", [])]
        self.topic = cfg.get("topic")  # {labels: {..}, block: [..], min_confidence: 0.8}

    async def check_input(self, text: str) -> Verdict:
        if any(p.search(text) for p in self.injection):
            return Verdict(False, "prompt_injection")
        if self.topic and self.decision:
            d = await self.decision.decide(text, self.topic["labels"])
            if d.label in self.topic.get("block", []) and d.confidence >= self.topic.get(
                "min_confidence", 0.8
            ):
                return Verdict(False, f"topic:{d.label}")
        return Verdict(True)

    def check_output(self, text: str) -> Verdict:
        for p in self.banned:
            if p.search(text):
                return Verdict(False, f"banned:{p.pattern}")
        return Verdict(True)

    def refusal(self, reason: str) -> str:
        msgs = self.cfg.get("messages", {})
        if reason.startswith("banned"):
            return msgs.get(
                "output_blocked", "답변에 안내드릴 수 없는 표현이 포함되어 있어 다시 질문해 주세요."
            )
        return msgs.get(
            "input_blocked", "이 요청은 도와드릴 수 없습니다. 업무와 관련된 질문을 해 주세요."
        )
