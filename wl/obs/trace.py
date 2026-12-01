"""Trace propagation and tracing setup.

Rule: every outbound HTTP call goes through `make_http_client()` / `make_sync_http_client()`.
The request hook injects W3C `traceparent` explicitly, so propagation does not depend on
whether an SDK's internal client happened to be auto-instrumented. tests/test_traceparent.py
both exercises every adapter against a fake server and greps the code for stray clients.
"""

from __future__ import annotations

import contextlib
from typing import Any

import httpx
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.propagate import extract, inject
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

tracer = trace.get_tracer("wl")


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def inject_headers(headers: dict[str, str] | None = None) -> dict[str, str]:
    headers = dict(headers or {})
    inject(headers)
    return headers


async def _inject_async(request: httpx.Request) -> None:
    inject(request.headers)


def _inject_sync(request: httpx.Request) -> None:
    inject(request.headers)


def make_http_client(**kw: Any) -> httpx.AsyncClient:
    hooks = kw.pop("event_hooks", {})
    hooks.setdefault("request", []).append(_inject_async)
    return httpx.AsyncClient(timeout=kw.pop("timeout", 30), event_hooks=hooks, **kw)


def make_sync_http_client(**kw: Any) -> httpx.Client:
    hooks = kw.pop("event_hooks", {})
    hooks.setdefault("request", []).append(_inject_sync)
    return httpx.Client(timeout=kw.pop("timeout", 30), event_hooks=hooks, **kw)


@contextlib.contextmanager
def continue_trace(carrier: dict[str, str]):
    """Resume a trace from a carrier (queue message, durable activity input, MCP _meta)."""
    token = otel_context.attach(extract(carrier))
    try:
        yield
    finally:
        otel_context.detach(token)


def instrument_db() -> None:
    """psycopg (checkpointer, store, pgvector): every SQL statement gets a trailing
    /*traceparent='00-...'*/ comment, so slow-query logs map back to the request."""
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

    if not PsycopgInstrumentor().is_instrumented_by_opentelemetry:
        off = ("db_driver", "dbapi_threadsafety", "dbapi_level", "libpq_version", "driver_paramstyle")
        PsycopgInstrumentor().instrument(enable_commenter=True,
                                         commenter_options={k: False for k in off})


def setup_tracing(cfg: dict, service: str, env: str) -> None:
    """Exporters: none | console | otlp (Langfuse, App Insights via collector, Jaeger ...)."""
    provider = TracerProvider(
        resource=Resource.create({"service.name": service, "deployment.environment": env})
    )
    exporter = cfg.get("exporter", "none")
    if exporter == "console":
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    elif exporter == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(endpoint=cfg["endpoint"], headers=cfg.get("headers") or {})
            )
        )
    instrument_db()
    # Even with exporter=none we keep a real provider: trace ids must exist for logs and
    # traceparent propagation regardless of where spans are shipped.
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(provider)
