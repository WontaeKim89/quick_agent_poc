"""Decision model: classify without generating. Port: decide(text, labels) -> Decision.

`labels` maps label -> one-line criterion. Thresholds live in yaml (min_confidence), never in
code, because every model swap shifts the probability distribution.
"""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, create_model

from wl.obs.trace import make_http_client


class Decision(BaseModel):
    label: str
    probabilities: dict[str, float]

    @property
    def confidence(self) -> float:
        return self.probabilities.get(self.label, 0.0)


class DecisionModel(Protocol):
    async def decide(self, text: str, labels: dict[str, str]) -> Decision: ...


class DecisionServer:
    """Dedicated decision model over HTTP (choice question -> label + per-label probabilities)."""

    def __init__(
        self,
        base_url: str,
        model: str,
        path: str = "/decide",
        api_key: str = "",
        timeout: float = 10,
    ):
        self.url = base_url.rstrip("/") + path
        self.model = model
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._timeout = timeout

    async def decide(self, text: str, labels: dict[str, str]) -> Decision:
        body = {
            "model": self.model,
            "state": text,
            "questions": {"q": {"type": "choice", "criteria": labels}},
        }
        async with make_http_client(timeout=self._timeout, headers=self._headers) as c:
            r = await c.post(self.url, json=body)
            r.raise_for_status()
        a = r.json()["answers"]["q"]
        return Decision(label=a["choice"], probabilities=a["probabilities"])


class LLMDecision:
    """No dedicated model yet: one structured-output call. Probability is 1.0 for the pick."""

    def __init__(self, gateway, role: str = "default"):
        self.gateway, self.role = gateway, role

    async def decide(self, text: str, labels: dict[str, str]) -> Decision:
        Pick = create_model("Pick", label=(Literal[tuple(labels)], ...))
        crit = "\n".join(f"- {k}: {v}" for k, v in labels.items())
        llm = self.gateway.get_llm(self.role, schema=Pick).with_config(tags=["internal"])
        out = await llm.ainvoke(
            [("system", f"Classify the input into exactly one label.\n{crit}"), ("user", text)]
        )
        return Decision(label=out.label, probabilities={k: float(k == out.label) for k in labels})


def build_decision(cfg: dict, gateway) -> DecisionModel | None:
    if cfg.get("provider") == "decision_server":
        return DecisionServer(
            **{k: cfg[k] for k in ("base_url", "model", "path", "api_key") if k in cfg}
        )
    return LLMDecision(gateway, cfg.get("role", "default"))
