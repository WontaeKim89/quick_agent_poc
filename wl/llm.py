"""LLM gateway. Port: get_llm(role, tools=None, schema=None) -> Runnable.

Code asks for a role (default, planner, judge ...); yaml maps roles to named models, so the
provider can change without touching agent code. Fallback models are tried in order on
429/5xx/timeouts (the tracing callback logs each failure as WARNING llm.error).
"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable
from langchain_openai import AzureChatOpenAI, ChatOpenAI

from wl.obs.trace import make_http_client, make_sync_http_client


def _clients(timeout: float) -> dict:
    # SDK clients are built by us so traceparent is injected on every model call.
    return {
        "http_client": make_sync_http_client(timeout=timeout),
        "http_async_client": make_http_client(timeout=timeout),
    }


def _foundry(m: dict, timeout: float, retries: int) -> BaseChatModel:
    """Microsoft Foundry / Azure OpenAI deployment. Key if given, else Entra ID (Managed Identity)."""
    auth: dict[str, Any] = {"api_key": m["api_key"]} if m.get("api_key") else {}
    if not auth:
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider

        auth["azure_ad_token_provider"] = get_bearer_token_provider(
            DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default"
        )
    return AzureChatOpenAI(
        azure_endpoint=m["endpoint"],
        azure_deployment=m["deployment"],
        api_version=m.get("api_version", "2025-04-01-preview"),
        max_retries=retries,
        stream_usage=True,
        **auth,
        **_clients(timeout),
        **m.get("params", {}),
    )


def _openai_compat(m: dict, timeout: float, retries: int) -> BaseChatModel:
    """vLLM / LiteLLM / any OpenAI-compatible server."""
    return ChatOpenAI(
        base_url=m["base_url"],
        model=m["model"],
        api_key=m.get("api_key") or "none",
        max_retries=retries,
        stream_usage=True,
        extra_body=m.get("extra_body"),
        **_clients(timeout),
        **m.get("params", {}),
    )


PROVIDERS = {"foundry": _foundry, "openai_compat": _openai_compat}


class LLMGateway:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.timeout = cfg.get("timeout", 60)
        self.retries = cfg.get("max_retries", 2)
        self._models: dict[str, BaseChatModel] = {}

    def model(self, name: str) -> BaseChatModel:
        if name not in self._models:
            m = self.cfg["models"][name]
            self._models[name] = PROVIDERS[m["provider"]](m, self.timeout, self.retries)
        return self._models[name]

    def model_name(self, role: str = "default") -> str:
        return self.cfg.get("roles", {}).get(role, self.cfg.get("roles", {}).get("default", "main"))

    def get_llm(
        self, role: str = "default", tools: list | None = None, schema: Any = None
    ) -> Runnable:
        names = [self.model_name(role), *self.cfg.get("fallback", [])]
        chain = []
        for n in dict.fromkeys(names):  # keep order, drop duplicates
            r: Runnable = self.model(n)
            if tools:
                r = r.bind_tools(tools)
            if schema is not None:
                r = r.with_structured_output(schema, method="json_schema", strict=True)
            chain.append(r.with_config(metadata={"model_alias": n}))
        return chain[0].with_fallbacks(chain[1:]) if len(chain) > 1 else chain[0]
