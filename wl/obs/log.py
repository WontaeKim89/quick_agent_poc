"""Single logging factory. Port: get_logger(__name__).

Env presets live in config/{env}.yaml -> observability.logging:
  level, format (console|json), log_payload (bool), mask_pii (bool).
trace_id / span_id come from the active OTel span; session/tenant via bind_context().
ERROR and above are forwarded to the AlertHub.
"""

from __future__ import annotations

import logging
import sys
import traceback

import structlog
from structlog.contextvars import bind_contextvars, clear_contextvars

from wl.obs.trace import current_trace_id
from wl.pii import redact

# Fields that may carry user text. With log_payload=false only their length is kept.
PAYLOAD_KEYS = {"prompt", "query", "answer", "content", "messages", "args", "result", "text"}
NOISY = ("asyncio", "httpx", "httpcore", "openai", "uvicorn.access", "mcp", "urllib3", "azure")

_hub = None


def get_logger(name: str | None = None):
    return structlog.get_logger(name)


def bind_context(**kw) -> None:
    bind_contextvars(**kw)


def clear_context() -> None:
    clear_contextvars()


def _add_trace(_, __, ev: dict) -> dict:
    if tid := current_trace_id():
        ev.setdefault("trace_id", tid)
    return ev


def _payload_policy(log_payload: bool, mask_pii: bool):
    def proc(_, __, ev: dict) -> dict:
        for k, v in list(ev.items()):
            if k in PAYLOAD_KEYS and not log_payload:
                ev[k] = f"<{len(str(v))} chars>"
            elif mask_pii and isinstance(v, str):
                ev[k] = redact(v)
        return ev

    return proc


def _to_alerts(_, level: str, ev: dict) -> dict:
    if (
        _hub is not None
        and level.upper() in ("ERROR", "CRITICAL")
        and not ev.pop("_no_alert", False)
    ):
        exc = ev.get("exc_info")
        exc_type = ""
        detail = str(ev.get("error", ""))
        if exc:
            et, e, tb = sys.exc_info() if exc is True else (type(exc), exc, exc.__traceback__)
            if et:
                exc_type = et.__name__
                detail = "".join(traceback.format_exception(et, e, tb)[-3:])
        _hub.emit(
            level.upper(),
            title=str(ev.get("event")),
            message=detail or str(ev.get("event")),
            trace_id=ev.get("trace_id"),
            fingerprint=f"{ev.get('logger')}:{ev.get('event')}:{exc_type}",
        )
    ev.pop("_no_alert", None)
    return ev


def setup_logging(cfg: dict, env: str, service: str, hub=None) -> None:
    global _hub
    _hub = hub
    level = getattr(logging, str(cfg.get("level", "INFO")).upper())
    json_fmt = cfg.get("format", "json") == "json"
    shared = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _add_trace,
        lambda _, __, ev: {**ev, "env": env, "service": service},
        _payload_policy(cfg.get("log_payload", True), cfg.get("mask_pii", False)),
    ]
    structlog.configure(
        processors=[*shared, _to_alerts, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(level),
        cache_logger_on_first_use=False,
    )
    renderer = (
        structlog.processors.JSONRenderer(ensure_ascii=False)
        if json_fmt
        else structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty())
    )
    handler = logging.StreamHandler(sys.stdout)
    # Third-party stdlib loggers (uvicorn, httpx, langchain) get the same format and fields.
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[*shared, structlog.processors.format_exc_info],
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info if json_fmt else (lambda _, __, e: e),
                renderer,
            ],
        )
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in NOISY:
        logging.getLogger(name).setLevel(max(level, logging.WARNING))
