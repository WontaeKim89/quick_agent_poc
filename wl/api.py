"""HTTP shell. Port: create_app(settings) -> FastAPI.

  POST /agent/run                      AG-UI RunAgentInput -> SSE stream of AG-UI events
  GET  /agent/runs/{run_id}/stream     reconnect (Last-Event-ID header)
  POST /agent/runs/{run_id}/cancel     stop a running run
  GET  /agent/threads/{thread_id}      history + pending approvals (page reload)
  GET  /agent/info                     white-label UI config (theme, greeting, suggestions)
  POST /agent/feedback                 thumbs up/down -> log event (eval data)
  GET  /healthz /readyz
Run:  APP_ENV=dev AGENT=domains/insurance-example uv run uvicorn wl.api:app --port 8000
"""

from __future__ import annotations

import contextlib

from ag_ui import core as ag
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from pydantic import BaseModel

from wl.agent import build_agent
from wl.config import ROOT, Settings, load_config
from wl.obs.alerts import AlertHub
from wl.obs.log import clear_context, get_logger, setup_logging
from wl.obs.trace import current_trace_id, setup_tracing
from wl.streaming import RunHub, run_events, to_agui_messages

log = get_logger(__name__)
SSE_HEADERS = {"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"}


def setup_observability(s: Settings) -> AlertHub:
    obs = s.observability
    service = s.app.get("service", f"agent-{s.domain_dir.name}")
    setup_tracing(obs.get("tracing", {}), service, s.env)
    hub = AlertHub.from_config(obs.get("alerts", {}), s.env, service)
    setup_logging(obs.get("logging", {}), s.env, service, hub)
    return hub


class Feedback(BaseModel):
    thread_id: str
    message_id: str
    score: int  # 1 | -1
    comment: str = ""


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or load_config()
    alert_hub = setup_observability(s)
    api_cfg = s.api

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        async with build_agent(s) as agent:
            app.state.agent = agent
            app.state.runs = RunHub(
                s.streaming.get("heartbeat_sec", 15), s.streaming.get("reconnect_grace_sec", 30)
            )
            yield
        await alert_hub.drain()

    app = FastAPI(title=s.app.get("name", "agent"), lifespan=lifespan)
    app.state.alerts = alert_hub
    app.add_middleware(
        CORSMiddleware,
        allow_origins=api_cfg.get("cors_origins", ["*"]),
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Trace-Id", "X-Run-Id"],
    )

    @app.middleware("http")
    async def trace_header(request: Request, call_next):
        clear_context()
        resp = await call_next(request)
        if tid := current_trace_id():
            resp.headers["X-Trace-Id"] = tid  # users quote this one id when they report a problem
        return resp

    @app.exception_handler(Exception)
    async def on_error(request: Request, exc: Exception):
        log.error("api.unhandled", path=request.url.path, exc_info=exc)
        tid = current_trace_id()
        return JSONResponse(
            {"error": "internal_error", "trace_id": tid},
            status_code=500,
            headers={"X-Trace-Id": tid or ""},
        )

    def auth(x_api_key: str = Header(default="")) -> None:
        keys = [k for k in api_cfg.get("api_keys", []) if k]  # an unset key must never match ""
        if api_cfg.get("auth", "none") == "api_key" and x_api_key not in keys:
            raise HTTPException(401, "invalid api key")

    def user_of(request: Request, inp: ag.RunAgentInput) -> dict:
        # ponytail: trusted header / forwardedProps. Swap for Entra ID JWT claims in prod.
        fp = inp.forwarded_props or {}
        roles = request.headers.get("X-User-Roles")
        return {
            "id": request.headers.get("X-User-Id") or (fp.get("user") or {}).get("id", "anonymous"),
            "roles": roles.split(",") if roles else (fp.get("user") or {}).get("roles", []),
        }

    @app.post("/agent/run", dependencies=[Depends(auth)])
    async def run(request: Request):
        inp = ag.RunAgentInput.model_validate(await request.json())
        runs: RunHub = request.app.state.runs
        runs.start(
            inp.run_id,
            run_events(request.app.state.agent, inp, user_of(request, inp)),
            inp.thread_id,
        )
        return StreamingResponse(
            runs.subscribe(inp.run_id),
            media_type="text/event-stream",
            headers={**SSE_HEADERS, "X-Run-Id": inp.run_id},
        )

    @app.get("/agent/runs/{run_id}/stream", dependencies=[Depends(auth)])
    async def reconnect(run_id: str, request: Request, last_event_id: int = Header(default=-1)):
        runs: RunHub = request.app.state.runs
        if run_id not in runs.runs:
            raise HTTPException(404, "run not found or expired")
        log.info("run.reconnect", run_id=run_id, after=last_event_id)
        return StreamingResponse(
            runs.subscribe(run_id, last_event_id),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )

    @app.post("/agent/runs/{run_id}/cancel", dependencies=[Depends(auth)])
    async def cancel(run_id: str, request: Request):
        return {"cancelled": request.app.state.runs.cancel(run_id)}

    @app.get("/agent/threads/{thread_id}", dependencies=[Depends(auth)])
    async def thread(thread_id: str, request: Request):
        snap = await request.app.state.agent.graph.aget_state(
            {"configurable": {"thread_id": thread_id}}
        )
        vals = snap.values or {}
        return {
            "messages": [
                m.model_dump(by_alias=True) for m in to_agui_messages(vals.get("messages", []))
            ],
            "state": {"plan": vals.get("plan") or [], "sources": vals.get("sources") or []},
            "interrupts": [{"id": i.id, **i.value} for t in snap.tasks for i in t.interrupts],
        }

    @app.get("/agent/info")
    async def info(request: Request):
        deps = request.app.state.agent.deps
        return {
            "name": s.app.get("name"),
            "description": s.app.get("description"),
            "ui": s.ui,
            "pattern": s.loop.get("pattern"),
            "env": s.env,
            # lets the UI describe only what this domain actually does
            "features": {
                "knowledge": bool(s.knowledge.get("sources")),
                "approval": any(deps.is_risky(n) for n in deps.tool_names()),
                "pii": s.guardrails.get("pii") == "regex",
            },
        }

    @app.post("/agent/feedback", dependencies=[Depends(auth)])
    async def feedback(fb: Feedback):
        log.info("feedback", **fb.model_dump())
        return {"ok": True}

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/readyz")
    async def readyz(request: Request):
        agent = getattr(request.app.state, "agent", None)
        return {"ok": agent is not None, "tools": len(agent.deps.tool_names()) if agent else 0}

    if api_cfg.get("debug_routes"):

        @app.post("/agent/_debug/error")
        async def boom():
            raise RuntimeError("intentional error for alert pipeline check")

    # The debug window page exists in every build; it is reachable only where ui.debug_window is on.
    if not s.ui.get("debug_window"):

        @app.get("/debug", include_in_schema=False)
        @app.get("/debug/{rest:path}", include_in_schema=False)
        async def no_debug(rest: str = ""):
            raise HTTPException(404)

    # Built chat UI (ui/dist) served from the same origin in containers: no CORS, one ingress.
    if (dist := ROOT / "ui" / "dist").is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="ui")

    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz")
    return app


def __getattr__(name: str):
    # `uvicorn wl.api:app` builds the app lazily so importing wl.api has no side effects.
    if name == "app":
        return create_app()
    raise AttributeError(name)
