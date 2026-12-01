"""LangChain/LangGraph callbacks -> OTel spans + per-run metrics.

Spans: one per graph node, model call and tool call, nested under the request span.
Metrics per run: first-token latency, total latency, tokens, tool errors, model errors.
"""

from __future__ import annotations

import time
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from opentelemetry import trace

from wl.obs.log import get_logger
from wl.obs.trace import tracer

log = get_logger(__name__)


class TraceCallback(AsyncCallbackHandler):
    def __init__(self, record_payload: bool = False):
        self.spans: dict[UUID, trace.Span] = {}
        self.t0 = time.perf_counter()
        self.first_token_ms: float | None = None
        self.input_tokens = self.output_tokens = 0
        self.tool_errors = self.model_errors = 0
        self.tools_called: list[str] = []
        self.models: set[str] = set()
        self.record_payload = record_payload

    def _start(self, run_id: UUID, parent: UUID | None, name: str, **attrs) -> None:
        ctx = trace.set_span_in_context(self.spans[parent]) if parent in self.spans else None
        span = tracer.start_span(name, context=ctx)
        for k, v in attrs.items():
            if v is not None:
                span.set_attribute(k, v)
        self.spans[run_id] = span

    def _end(self, run_id: UUID, error: BaseException | None = None) -> None:
        if span := self.spans.pop(run_id, None):
            if error is not None:
                span.record_exception(error)
                span.set_status(trace.StatusCode.ERROR)
            span.end()

    async def on_chain_start(
        self, serialized, inputs, *, run_id, parent_run_id=None, metadata=None, name=None, **kw
    ):
        node = (metadata or {}).get("langgraph_node")
        if node and node == name:
            self._start(run_id, parent_run_id, f"node {node}", **{"graph.node": node})

    async def on_chain_end(self, outputs, *, run_id, **kw):
        self._end(run_id)

    async def on_chain_error(self, error, *, run_id, **kw):
        self._end(run_id, error)

    async def on_chat_model_start(
        self, serialized, messages, *, run_id, parent_run_id=None, metadata=None, **kw
    ):
        alias = (metadata or {}).get("model_alias") or (metadata or {}).get("ls_model_name")
        self.models.add(str(alias))
        self._start(run_id, parent_run_id, "llm", **{"gen_ai.request.model": alias})

    async def on_llm_new_token(self, token, *, run_id, **kw):
        if token and self.first_token_ms is None:
            self.first_token_ms = round((time.perf_counter() - self.t0) * 1000)

    async def on_llm_end(self, response, *, run_id, **kw):
        for gens in response.generations:
            for g in gens:
                if u := getattr(getattr(g, "message", None), "usage_metadata", None):
                    self.input_tokens += u.get("input_tokens", 0)
                    self.output_tokens += u.get("output_tokens", 0)
        self._end(run_id)

    async def on_llm_error(self, error, *, run_id, **kw):
        self.model_errors += 1
        # WARNING not ERROR: a fallback model may still answer. The run wrapper alerts on failure.
        log.warning("llm.error", error=repr(error)[:300])
        self._end(run_id, error)

    async def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, **kw):
        name = (serialized or {}).get("name") or kw.get("name", "tool")
        self.tools_called.append(name)
        self._start(run_id, parent_run_id, f"tool {name}", **{"tool.name": name})

    async def on_tool_end(self, output, *, run_id, **kw):
        if getattr(output, "status", None) == "error":
            self.tool_errors += 1
        self._end(run_id)

    async def on_tool_error(self, error, *, run_id, **kw):
        self.tool_errors += 1
        self._end(run_id, error)

    def metrics(self) -> dict:
        return {
            "first_token_ms": self.first_token_ms,
            "total_ms": round((time.perf_counter() - self.t0) * 1000),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "tool_errors": self.tool_errors,
            "model_errors": self.model_errors,
            "tools": self.tools_called,
            "models": sorted(self.models),
        }
