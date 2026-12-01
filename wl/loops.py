"""Loop patterns. Port: build_graph(deps, checkpointer, store) -> CompiledStateGraph.

Every pattern is a subgraph over the same State, wrapped by the same guard nodes:
    guard_in -> <pattern> -> guard_out
so guardrails, PII masking, HITL and streaming work identically for all of them.
Pick one in agent.yaml: loop.pattern = react | plan_execute | router | workflow | reflexion | supervisor
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Literal

from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    trim_messages,
)
from langchain_core.messages.utils import count_tokens_approximately
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import interrupt
from pydantic import BaseModel, Field, create_model

from wl import pii
from wl.obs.log import get_logger

log = get_logger(__name__)


class State(MessagesState):
    sources: list[dict]
    plan: list[dict]
    pii: dict
    user: dict
    steps: int
    retries: int
    blocked: bool
    draft: str


# ---------------------------------------------------------------- helpers


def last_human(state: State) -> str:
    return next((m.content for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), "")


def _internal(config: dict) -> dict:
    # LLM calls tagged "internal" are not streamed to the user as answer text.
    return {**config, "tags": [*config.get("tags", []), "internal"]}


async def emit_state(state: dict, config: dict, **extra) -> None:
    await adispatch_custom_event(
        "state",
        {"plan": state.get("plan") or [], "sources": state.get("sources") or [], **extra},
        config=config,
    )


def _format_docs(docs: list[dict], start: int) -> str:
    return "\n\n".join(
        f"[{start + i}] {d.get('title', '')}"
        + (f" p.{d['page']}" if d.get("page") else "")
        + f"\n{d['text']}"
        for i, d in enumerate(docs)
    )


# ---------------------------------------------------------------- guard nodes (all patterns)


def guard_nodes(deps):
    async def guard_in(state: State, config) -> dict:
        msg = next(m for m in reversed(state["messages"]) if isinstance(m, HumanMessage))
        mapping = state.get("pii") or {}
        text = msg.content
        if deps.settings.guardrails.get("pii", "regex") == "regex":
            text, mapping = pii.mask(text, mapping)
        reset = {
            "pii": mapping,
            "steps": 0,
            "retries": 0,
            "plan": [],
            "sources": [],
            "draft": "",
            "blocked": False,
            "messages": [HumanMessage(id=msg.id, content=text)],
        }
        verdict = await deps.guard.check_input(text)
        if not verdict.ok:
            log.warning("guardrail.input_blocked", reason=verdict.reason)
            reset["messages"].append(AIMessage(content=deps.guard.refusal(verdict.reason)))
            reset["blocked"] = True
        return reset

    async def guard_out(state: State, config) -> dict:
        ai = state["messages"][-1]
        if not isinstance(ai, AIMessage) or ai.tool_calls:
            return {}
        text = str(ai.content)
        verdict = deps.guard.check_output(text)
        if not verdict.ok:
            log.warning("guardrail.output_blocked", reason=verdict.reason)
            text = deps.guard.refusal(verdict.reason)
        text = pii.unmask(text, state.get("pii") or {})
        return {"messages": [AIMessage(id=ai.id, content=text)]} if text != ai.content else {}

    return guard_in, guard_out


# ---------------------------------------------------------------- ReAct (also the sub-agent unit)


def build_react(deps, tool_names: list[str] | None = None, system: str | None = None):
    mem = deps.settings.memory
    max_steps = deps.settings.loop.get("max_steps", 6)

    def llm_messages(state: State, sys_text: str) -> list[AnyMessage]:
        mapping = state.get("pii") or {}
        msgs = trim_messages(
            state["messages"],
            max_tokens=mem.get("max_context_tokens", 6000),
            strategy="last",
            token_counter=count_tokens_approximately,
            start_on="human",
            include_system=False,
        )
        out = []
        for m in msgs:  # the model never sees raw PII, even from earlier turns
            if isinstance(m.content, str) and mapping:
                m = m.model_copy(update={"content": pii.mask(m.content, mapping)[0]})
            out.append(m)
        return [SystemMessage(sys_text), *out]

    async def agent(state: State, config) -> dict:
        query = last_human(state)
        tools = await deps.select_tools(query, (state.get("user") or {}).get("roles"), tool_names)
        steps = state.get("steps", 0)
        sys_text = system or deps.system_prompt()
        if steps >= max_steps:
            log.warning("loop.max_steps", steps=steps)
            tools = None
            sys_text += "\n도구 호출 한도에 도달했다. 지금까지 얻은 결과만으로 답한다."
        llm = deps.gateway.get_llm("default", tools=tools)
        resp = await llm.ainvoke(llm_messages(state, sys_text), config)
        return {"messages": [resp], "steps": steps + 1}

    def route(state: State) -> Literal["approve", "__end__"]:
        last = state["messages"][-1]
        return "approve" if isinstance(last, AIMessage) and last.tool_calls else END

    g = StateGraph(State)
    g.add_node("agent", agent)
    g.add_node("approve", approve_node(deps))
    g.add_node("tools", tools_node(deps))
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", route)
    g.add_edge("approve", "tools")
    g.add_edge("tools", "agent")
    return g.compile()


def approve_node(deps):
    """HITL: risky tool calls pause the run; the user approves, edits args, or rejects."""

    async def approve(state: State) -> dict:
        ai = next(m for m in reversed(state["messages"]) if isinstance(m, AIMessage))
        calls, rejected = [], []
        for tc in ai.tool_calls:
            if deps.is_risky(tc["name"]):
                ans = (
                    interrupt(
                        {
                            "type": "approval",
                            "tool": tc["name"],
                            "args": tc["args"],
                            "tool_call_id": tc["id"],
                            "message": f"'{tc['name']}' 실행 전에 확인이 필요합니다.",
                        }
                    )
                    or {}
                )
                action = ans.get("action", "approve")
                log.info("hitl.answer", tool=tc["name"], action=action)
                if action == "reject":
                    rejected.append(
                        ToolMessage(
                            content="사용자가 실행을 거절했습니다. 다른 방법을 안내하세요.",
                            tool_call_id=tc["id"],
                            name=tc["name"],
                            status="error",
                        )
                    )
                elif action == "edit":
                    tc = {**tc, "args": ans.get("args", tc["args"])}
            calls.append(tc)
        if calls == ai.tool_calls and not rejected:
            return {}
        return {"messages": [ai.model_copy(update={"tool_calls": calls}), *rejected]}

    return approve


def tools_node(deps):
    async def run_one(tc: dict, config) -> ToolMessage:
        t = deps.tool(tc["name"])
        if t is None:
            return ToolMessage(
                content=f"없는 도구입니다: {tc['name']}",
                tool_call_id=tc["id"],
                name=tc["name"],
                status="error",
            )
        timeout = (t.metadata or {}).get("timeout", deps.settings.tools.get("timeout", 30))
        cfg = {**config, "metadata": {**config.get("metadata", {}), "tool_call_id": tc["id"]}}
        try:
            return await asyncio.wait_for(t.ainvoke({**tc, "type": "tool_call"}, cfg), timeout)
        except Exception as e:  # handed back to the model so it can try another way
            log.warning("tool.failed", tool=tc["name"], error=repr(e)[:300])
            return ToolMessage(
                content=f"도구 실행 실패: {e!r}"[:500],
                tool_call_id=tc["id"],
                name=tc["name"],
                status="error",
            )

    async def tools(state: State, config) -> dict:
        ai = next(
            m for m in reversed(state["messages"]) if isinstance(m, AIMessage) and m.tool_calls
        )
        done = {m.tool_call_id for m in state["messages"] if isinstance(m, ToolMessage)}
        calls = [tc for tc in ai.tool_calls if tc["id"] not in done]
        results = await asyncio.gather(*(run_one(tc, config) for tc in calls))
        sources = list(state.get("sources") or [])
        out = []
        for tm in results:
            docs = tm.artifact if isinstance(tm.artifact, list) else None
            if docs:  # knowledge results get global citation numbers [n]
                tm = tm.model_copy(update={"content": _format_docs(docs, len(sources) + 1)})
                sources += [{**d, "n": len(sources) + i + 1} for i, d in enumerate(docs)]
            out.append(tm)
            await adispatch_custom_event(
                "tool_result",
                {"tool_call_id": tm.tool_call_id, "content": str(tm.content)},
                config=config,
            )
        update = {"messages": out, "sources": sources}
        await emit_state({**state, **update}, config)
        return update

    return tools


# ---------------------------------------------------------------- Plan & Execute


class Plan(BaseModel):
    steps: list[str] = Field(description="실행 순서대로 쓴 단계들")


def build_plan_execute(deps):
    react = build_react(deps)
    max_steps = deps.settings.loop.get("max_plan_steps", 5)

    async def planner(state: State, config) -> dict:
        names = ", ".join(deps.tool_names())
        llm = deps.gateway.get_llm("planner", schema=Plan)
        plan = await llm.ainvoke(
            [
                SystemMessage(deps.prompts.render("planner", max_steps=max_steps, tools=names)),
                HumanMessage(last_human(state)),
            ],
            _internal(config),
        )
        steps = [{"title": s, "status": "pending"} for s in plan.steps[:max_steps]]
        await emit_state({**state, "plan": steps}, config)
        return {"plan": steps}

    async def executor(state: State, config) -> dict:
        plan = [dict(p) for p in state["plan"]]
        i = next(i for i, p in enumerate(plan) if p["status"] != "done")
        plan[i]["status"] = "running"
        await emit_state({**state, "plan": plan}, config)
        prev = "\n".join(f"- {p['title']}: {p.get('result', '')}" for p in plan[:i]) or "(없음)"
        prompt = deps.prompts.render(
            "executor",
            request=last_human(state),
            index=i + 1,
            total=len(plan),
            step=plan[i]["title"],
            previous=prev,
        )
        sub = await react.ainvoke(
            {
                "messages": [HumanMessage(prompt)],
                "sources": state.get("sources") or [],
                "pii": state.get("pii") or {},
                "user": state.get("user") or {},
            },
            _internal(config),
        )
        plan[i] |= {"status": "done", "result": str(sub["messages"][-1].content)[:1500]}
        update = {"plan": plan, "sources": sub.get("sources") or []}
        await emit_state({**state, **update}, config)
        return update

    def more(state: State) -> Literal["executor", "synthesize"]:
        return "executor" if any(p["status"] != "done" for p in state["plan"]) else "synthesize"

    g = StateGraph(State)
    g.add_node("planner", planner)
    g.add_node("executor", executor)
    g.add_node("synthesize", synthesize_node(deps))
    g.add_edge(START, "planner")
    g.add_conditional_edges("planner", more)
    g.add_conditional_edges("executor", more)
    g.add_edge("synthesize", END)
    return g.compile()


def synthesize_node(deps):
    async def synthesize(state: State, config) -> dict:
        results = "\n".join(
            f"- {p['title']}: {p.get('result', '')}" for p in state.get("plan") or []
        )
        if state.get("sources"):
            results += "\n\n근거 문서:\n" + _format_docs(state["sources"], 1)
        prompt = deps.prompts.render("synthesize", request=last_human(state), results=results)
        resp = await deps.gateway.get_llm("default").ainvoke(
            [SystemMessage(deps.system_prompt()), HumanMessage(prompt)], config
        )
        return {"messages": [resp]}  # keep the streamed message id (no duplicate bubble)

    return synthesize


# ---------------------------------------------------------------- Router / Supervisor share `agents:`


def _sub_agents(deps) -> dict:
    return {
        a["name"]: (a, build_react(deps, a.get("tools"), deps.system_prompt(a)))
        for a in deps.settings.agents
    }


def build_router(deps):
    subs = _sub_agents(deps)
    min_conf = deps.settings.decision.get("min_confidence", 0.0)

    async def route(state: State, config) -> dict:
        d = await deps.decide(
            last_human(state), {n: a["description"] for n, (a, _) in subs.items()}
        )
        log.info("router.decision", label=d.label, confidence=round(d.confidence, 3))
        if d.confidence < min_conf:
            llm = deps.gateway.get_llm("default")
            resp = await llm.ainvoke(
                [
                    SystemMessage(deps.prompts.render("clarify", labels=", ".join(subs))),
                    HumanMessage(last_human(state)),
                ],
                config,
            )
            return {"messages": [resp]}  # keep the streamed message id (no duplicate bubble)
        _, graph = subs[d.label]
        run_id = str(uuid.uuid4())
        await adispatch_custom_event(
            "subagent",
            {"phase": "started", "id": run_id, "name": d.label, "confidence": d.confidence},
            config=config,
        )
        sub = await graph.ainvoke(state, config)
        await adispatch_custom_event(
            "subagent", {"phase": "finished", "id": run_id, "name": d.label}, config=config
        )
        new = sub["messages"][len(state["messages"]) :]
        return {"messages": new, "sources": sub.get("sources") or []}

    g = StateGraph(State)
    g.add_node("route", route)
    g.add_edge(START, "route")
    g.add_edge("route", END)
    return g.compile()


def build_supervisor(deps):
    subs = _sub_agents(deps)
    max_rounds = deps.settings.loop.get("max_rounds", 4)
    Route = create_model("Route", next=(Literal[(*subs, "FINISH")], ...), task=(str, ...))

    async def supervisor(state: State, config) -> dict:
        done = "\n".join(f"- {p['title']}: {p.get('result', '')}" for p in state.get("plan") or [])
        llm = deps.gateway.get_llm("planner", schema=Route)
        r = await llm.ainvoke(
            [
                SystemMessage(
                    deps.prompts.render("supervisor", agents=[a for a, _ in subs.values()])
                ),
                HumanMessage(f"요청: {last_human(state)}\n지금까지 결과:\n{done or '(없음)'}"),
            ],
            _internal(config),
        )
        if r.next == "FINISH" or len(state.get("plan") or []) >= max_rounds:
            return {"draft": "FINISH"}
        plan = [
            *(state.get("plan") or []),
            {"title": f"{r.next}: {r.task}", "agent": r.next, "task": r.task, "status": "running"},
        ]
        await emit_state({**state, "plan": plan}, config)
        return {"plan": plan, "draft": ""}

    async def worker(state: State, config) -> dict:
        plan = [dict(p) for p in state["plan"]]
        cur = plan[-1]
        run_id = str(uuid.uuid4())
        await adispatch_custom_event(
            "subagent", {"phase": "started", "id": run_id, "name": cur["agent"]}, config=config
        )
        _, graph = subs[cur["agent"]]
        sub = await graph.ainvoke(
            {
                "messages": [HumanMessage(cur["task"])],
                "sources": state.get("sources") or [],
                "pii": state.get("pii") or {},
                "user": state.get("user") or {},
            },
            _internal(config),
        )
        cur |= {"status": "done", "result": str(sub["messages"][-1].content)[:1500]}
        await adispatch_custom_event(
            "subagent", {"phase": "finished", "id": run_id, "name": cur["agent"]}, config=config
        )
        update = {"plan": plan, "sources": sub.get("sources") or []}
        await emit_state({**state, **update}, config)
        return update

    g = StateGraph(State)
    g.add_node("supervisor", supervisor)
    g.add_node("worker", worker)
    g.add_node("synthesize", synthesize_node(deps))
    g.add_edge(START, "supervisor")
    g.add_conditional_edges(
        "supervisor", lambda s: "synthesize" if s.get("draft") == "FINISH" else "worker"
    )
    g.add_edge("worker", "supervisor")
    g.add_edge("synthesize", END)
    return g.compile()


# ---------------------------------------------------------------- Workflow (fixed order)


def build_workflow(deps):
    """loop.steps: tool names run in this exact order with the user query, then one answer."""
    steps = deps.settings.loop["steps"]

    async def call_steps(state: State) -> dict:
        q = last_human(state)
        calls = [
            {
                "name": n,
                "args": {"query": q},
                "id": f"call_{uuid.uuid4().hex[:12]}",
                "type": "tool_call",
            }
            for n in steps
        ]
        return {"messages": [AIMessage(content="", tool_calls=calls)]}

    async def answer(state: State, config) -> dict:
        llm = deps.gateway.get_llm("default")
        resp = await llm.ainvoke(
            [SystemMessage(deps.system_prompt()), *state["messages"][-(len(steps) + 2) :]], config
        )
        return {"messages": [resp]}

    g = StateGraph(State)
    g.add_node("call_steps", call_steps)
    g.add_node("approve", approve_node(deps))
    g.add_node("tools", tools_node(deps))
    g.add_node("answer", answer)
    g.add_edge(START, "call_steps")
    g.add_edge("call_steps", "approve")
    g.add_edge("approve", "tools")
    g.add_edge("tools", "answer")
    g.add_edge("answer", END)
    return g.compile()


# ---------------------------------------------------------------- Reflexion


class Critique(BaseModel):
    ok: bool
    feedback: str


def build_reflexion(deps):
    react = build_react(deps)
    max_retries = deps.settings.loop.get("max_retries", 1)

    async def attempt(state: State, config) -> dict:
        msgs = list(state["messages"])
        if state.get("draft"):
            msgs.append(HumanMessage(f"이전 답변의 문제: {state['draft']}\n고쳐서 다시 답한다."))
        sub = await react.ainvoke({**state, "messages": msgs}, _internal(config))
        # Evidence for the critic = every tool result of this attempt (documents and API calls).
        evidence = [
            str(m.content) for m in sub["messages"][len(msgs) :] if isinstance(m, ToolMessage)
        ]
        return {
            "draft": "",
            "sources": sub.get("sources") or [],
            "plan": [
                {
                    "title": "답변 초안",
                    "status": "done",
                    "result": str(sub["messages"][-1].content),
                    "evidence": "\n\n".join(evidence),
                }
            ],
        }

    async def critic(state: State, config) -> dict:
        answer = state["plan"][-1]["result"]
        llm = deps.gateway.get_llm("judge", schema=Critique)
        c = await llm.ainvoke(
            [
                HumanMessage(
                    deps.prompts.render(
                        "critic",
                        question=last_human(state),
                        answer=answer,
                        sources=state["plan"][-1].get("evidence") or "(없음)",
                    )
                )
            ],
            _internal(config),
        )
        retries = state.get("retries", 0)
        if c.ok or retries >= max_retries:
            if not c.ok:
                log.warning("reflexion.retry_limit", feedback=c.feedback)
            return {"messages": [AIMessage(content=answer)], "draft": ""}
        log.info("reflexion.retry", feedback=c.feedback)
        return {"draft": c.feedback, "retries": retries + 1}

    g = StateGraph(State)
    g.add_node("attempt", attempt)
    g.add_node("critic", critic)
    g.add_edge(START, "attempt")
    g.add_edge("attempt", "critic")
    g.add_conditional_edges("critic", lambda s: "attempt" if s.get("draft") else END)
    return g.compile()


PATTERNS = {
    "react": build_react,
    "plan_execute": build_plan_execute,
    "router": build_router,
    "workflow": build_workflow,
    "reflexion": build_reflexion,
    "supervisor": build_supervisor,
}


def build_graph(deps, checkpointer=None, store=None):
    guard_in, guard_out = guard_nodes(deps)
    g = StateGraph(State)
    g.add_node("guard_in", guard_in)
    g.add_node("core", PATTERNS[deps.settings.loop.get("pattern", "react")](deps))
    g.add_node("guard_out", guard_out)
    g.add_edge(START, "guard_in")
    g.add_conditional_edges("guard_in", lambda s: END if s.get("blocked") else "core")
    g.add_edge("core", "guard_out")
    g.add_edge("guard_out", END)
    return g.compile(checkpointer=checkpointer, store=store)
