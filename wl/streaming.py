"""Streaming. Port: stream(run_input) -> AsyncIterator[AG-UI event].

Format = AG-UI (ag-ui-protocol types; we don't invent an event schema).
Transport = SSE here; the encoder is the only transport-specific piece.
ag-ui-protocol is imported in this module only, so a breaking 0.x/1.x change stays local.

LangGraph astream_events -> AG-UI:
  node start/end            -> STEP_STARTED / STEP_FINISHED
  chat model tokens         -> TEXT_MESSAGE_START / CONTENT / END   (skips "internal" calls)
  tool start / tool_result  -> TOOL_CALL_START / ARGS / END / RESULT
  custom "state"            -> STATE_SNAPSHOT  {plan, sources}
  custom "subagent"         -> SUBAGENT_STARTED / SUBAGENT_FINISHED
  interrupt (HITL)          -> RUN_FINISHED outcome=interrupt (resume via RunAgentInput.resume)
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from ag_ui import core as ag
from ag_ui.encoder import EventEncoder
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Command

from wl.obs.log import bind_context, get_logger
from wl.obs.trace import current_trace_id, tracer
from wl.obs.tracing import TraceCallback

log = get_logger(__name__)
_encoder = EventEncoder()


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content if isinstance(p, dict))


def _user_text(m) -> str:
    return (
        m.content
        if isinstance(m.content, str)
        else "".join(getattr(p, "text", "") for p in m.content)
    )


async def run_events(
    agent, inp: ag.RunAgentInput, user: dict | None = None
) -> AsyncIterator[ag.BaseEvent]:
    thread, run = inp.thread_id, inp.run_id
    s = agent.settings
    cb = TraceCallback()
    config = {
        "configurable": {"thread_id": thread, "user_id": (user or {}).get("id", "anonymous")},
        "callbacks": [cb],
        "recursion_limit": s.loop.get("recursion_limit", 40),
        "run_id": uuid.UUID(run) if _is_uuid(run) else None,
    }
    bind_context(thread_id=thread, run_id=run)
    yield ag.RunStartedEvent(
        thread_id=thread, run_id=run, metadata={"trace_id": current_trace_id()}
    )

    if inp.resume:
        graph_input = Command(
            resume={
                r.interrupt_id: (r.payload if r.status == "resolved" else {"action": "reject"})
                for r in inp.resume
            }
        )
    else:
        last = next(m for m in reversed(inp.messages) if m.role == "user")
        graph_input = {
            "messages": [HumanMessage(id=last.id, content=_user_text(last))],
            "user": user or {},
        }
        log.info("run.start", query=_user_text(last))

    open_msgs: dict[str, str] = {}  # langchain run_id -> AG-UI message id (streaming now)
    streamed: dict[str, str] = {}  # AI message id -> text the client already has
    with tracer.start_as_current_span("agent.run", attributes={"thread_id": thread, "run_id": run}):
        # First event carries the trace id: one number to quote when reporting a problem.
        yield ag.RunStartedEvent(
            thread_id=thread, run_id=run, metadata={"trace_id": current_trace_id()}
        )
        try:
            async for ev in agent.graph.astream_events(graph_input, config, version="v2"):
                kind, meta = ev["event"], ev.get("metadata", {})
                rid = ev["run_id"]
                if kind == "on_chain_start" and ev["name"] == meta.get("langgraph_node"):
                    yield ag.StepStartedEvent(step_name=ev["name"])
                elif kind == "on_chain_end" and ev["name"] == meta.get("langgraph_node"):
                    yield ag.StepFinishedEvent(step_name=ev["name"])
                elif kind == "on_chat_model_stream" and "internal" not in ev.get("tags", []):
                    chunk = ev["data"]["chunk"]
                    if text := _text(chunk.content):
                        if rid not in open_msgs:
                            open_msgs[rid] = chunk.id or str(uuid.uuid4())
                            yield ag.TextMessageStartEvent(
                                message_id=open_msgs[rid], role="assistant"
                            )
                        streamed[open_msgs[rid]] = streamed.get(open_msgs[rid], "") + text
                        yield ag.TextMessageContentEvent(message_id=open_msgs[rid], delta=text)
                elif kind == "on_chat_model_end" and rid in open_msgs:
                    mid = open_msgs.pop(rid)
                    yield ag.TextMessageEndEvent(message_id=mid)
                elif kind == "on_tool_start" and (tcid := meta.get("tool_call_id")):
                    yield ag.ToolCallStartEvent(tool_call_id=tcid, tool_call_name=ev["name"])
                    args = ev["data"].get("input") or {}
                    args = {k: v for k, v in args.items() if k not in ("config", "runtime")}
                    yield ag.ToolCallArgsEvent(
                        tool_call_id=tcid, delta=json.dumps(args, ensure_ascii=False)
                    )
                    yield ag.ToolCallEndEvent(tool_call_id=tcid)
                elif kind == "on_custom_event" and ev["name"] == "tool_result":
                    # Emitted by the tools node after citation numbering, so the text matches [n].
                    yield ag.ToolCallResultEvent(
                        message_id=str(uuid.uuid4()),
                        role="tool",
                        tool_call_id=ev["data"]["tool_call_id"],
                        content=ev["data"]["content"][:4000],
                    )
                elif kind == "on_custom_event" and ev["name"] == "state":
                    yield ag.StateSnapshotEvent(snapshot=ev["data"])
                elif kind == "on_custom_event" and ev["name"] == "subagent":
                    d = ev["data"]
                    if d["phase"] == "started":
                        yield ag.SubagentStartedEvent(subagent_run_id=d["id"], name=d["name"])
                    else:
                        yield ag.SubagentFinishedEvent(subagent_run_id=d["id"])

            snap = await agent.graph.aget_state(config)
            interrupts = [i for t in snap.tasks for i in t.interrupts]
            # Deep subgraph interrupts surface on the parent task's state.
            if interrupts:
                log.info("run.interrupt", count=len(interrupts))
                yield ag.RunFinishedEvent(
                    thread_id=thread,
                    run_id=run,
                    outcome=ag.RunFinishedInterruptOutcome(
                        type="interrupt",
                        interrupts=[
                            ag.Interrupt(
                                id=i.id,
                                reason=i.value.get("type", "approval"),
                                message=i.value.get("message"),
                                tool_call_id=i.value.get("tool_call_id"),
                                metadata=i.value,
                            )
                            for i in interrupts
                        ],
                    ),
                )
                return
            vals = snap.values
            final = vals["messages"][-1] if vals.get("messages") else None
            if isinstance(final, AIMessage) and final.id not in streamed and final.content:
                # Not streamed (blocked input, reflexion, rewritten by guard_out): send whole.
                yield ag.TextMessageStartEvent(message_id=final.id, role="assistant")
                yield ag.TextMessageContentEvent(message_id=final.id, delta=_text(final.content))
                yield ag.TextMessageEndEvent(message_id=final.id)
            elif isinstance(final, AIMessage) and streamed.get(final.id) != _text(final.content):
                # guard_out may have unmasked PII / replaced text: client replaces the bubble.
                yield ag.MessagesSnapshotEvent(messages=to_agui_messages(vals["messages"]))
            yield ag.StateSnapshotEvent(
                snapshot={"plan": vals.get("plan") or [], "sources": vals.get("sources") or []}
            )
            m = cb.metrics()
            log.info("run.finish", **m)
            audit(user, vals, m)
            yield ag.RunFinishedEvent(
                thread_id=thread,
                run_id=run,
                outcome=ag.RunFinishedSuccessOutcome(type="success"),
                usage=[
                    ag.TokenUsage(
                        model=",".join(m["models"]),
                        input_tokens=m["input_tokens"],
                        output_tokens=m["output_tokens"],
                    )
                ],
            )
        except asyncio.CancelledError:
            log.info("run.cancelled")
            raise
        except Exception as e:
            log.exception("run.failed")
            yield ag.RunErrorEvent(
                message="처리 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.",
                code=type(e).__name__,
                metadata={"trace_id": current_trace_id()},
            )


def _is_uuid(s: str) -> bool:
    try:
        uuid.UUID(s)
        return True
    except ValueError:
        return False


def audit(user: dict | None, vals: dict, metrics: dict) -> None:
    """Who asked what, answered from which evidence, by which model and tools."""
    get_logger("audit").info(
        "audit.answer",
        user=(user or {}).get("id", "anonymous"),
        query=next(
            (m.content for m in reversed(vals.get("messages", [])) if isinstance(m, HumanMessage)),
            "",
        ),
        source_ids=[s["id"] for s in vals.get("sources") or []],
        models=metrics["models"],
        tools_called=metrics["tools"],
    )


def to_agui_messages(msgs) -> list:
    out = []
    for m in msgs:
        if isinstance(m, HumanMessage):
            out.append(ag.UserMessage(id=m.id, role="user", content=_text(m.content)))
        elif isinstance(m, AIMessage) and _text(m.content):
            out.append(ag.AssistantMessage(id=m.id, role="assistant", content=_text(m.content)))
    return out


# ---------------------------------------------------------------- run hub: cancel + reconnect


@dataclass
class RunBuffer:
    run_id: str
    events: list[str] = field(default_factory=list)
    done: bool = False
    task: asyncio.Task | None = None
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)
    listeners: int = 0
    finished_at: float = 0.0


class RunHub:
    """Runs execute as background tasks writing into a buffer; clients read with an offset.

    Reconnect = GET with Last-Event-ID. Disconnect with nobody re-attaching within
    `grace_sec` cancels the run (stops paying for tokens nobody reads).
    ponytail: in-process buffers; with >1 replica use sticky sessions or a Redis stream.
    """

    def __init__(self, heartbeat_sec: float = 15, grace_sec: float = 30, keep_sec: float = 600):
        self.runs: dict[str, RunBuffer] = {}
        self.heartbeat, self.grace, self.keep = heartbeat_sec, grace_sec, keep_sec

    def start(self, run_id: str, events: AsyncIterator[ag.BaseEvent]) -> RunBuffer:
        self._gc()
        buf = self.runs[run_id] = RunBuffer(run_id)

        async def pump():
            try:
                async for ev in events:
                    await self._push(buf, _encoder.encode(ev))
            except asyncio.CancelledError:
                ev = ag.RunFinishedEvent(
                    thread_id="",
                    run_id=run_id,
                    outcome=ag.RunFinishedCancelledOutcome(type="cancelled"),
                )
                await self._push(buf, _encoder.encode(ev))
            finally:
                buf.done, buf.finished_at = True, time.monotonic()
                async with buf.cond:
                    buf.cond.notify_all()

        buf.task = asyncio.create_task(pump())  # copies contextvars: trace + log context continue
        return buf

    async def _push(self, buf: RunBuffer, data: str) -> None:
        async with buf.cond:
            buf.events.append(data)
            buf.cond.notify_all()

    def cancel(self, run_id: str) -> bool:
        buf = self.runs.get(run_id)
        if buf and buf.task and not buf.done:
            buf.task.cancel()
            return True
        return False

    async def subscribe(self, run_id: str, after: int = -1) -> AsyncIterator[str]:
        buf = self.runs[run_id]
        buf.listeners += 1
        i = after + 1
        try:
            while True:
                idle = False
                async with buf.cond:
                    if i >= len(buf.events) and not buf.done:
                        try:
                            await asyncio.wait_for(buf.cond.wait(), self.heartbeat)
                        except TimeoutError:
                            idle = True
                    pending = buf.events[i:]
                    done = buf.done
                if idle and not pending:
                    yield ": ping\n\n"  # keeps proxies / Container Apps from idling out
                    continue
                for data in pending:
                    yield f"id: {i}\n{data}"
                    i += 1
                if done and i >= len(buf.events):
                    return
        finally:
            buf.listeners -= 1
            if not buf.done and buf.listeners == 0:
                asyncio.get_running_loop().call_later(self.grace, self._cancel_if_orphan, run_id)

    def _cancel_if_orphan(self, run_id: str) -> None:
        buf = self.runs.get(run_id)
        if buf and buf.listeners == 0 and not buf.done:
            log.info("run.orphan_cancel", run_id=run_id)
            self.cancel(run_id)

    def _gc(self) -> None:
        now = time.monotonic()
        for rid in [r for r, b in self.runs.items() if b.done and now - b.finished_at > self.keep]:
            del self.runs[rid]
