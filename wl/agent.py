"""Assemble an agent from Settings: build_agent(settings) -> Agent.

This is the only place that knows which adapter backs which port.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field

from langchain_core.tools import BaseTool, tool

from wl.config import Settings
from wl.decision import Decision, build_decision
from wl.embedding import build_embedder
from wl.guardrails import Guardrails
from wl.knowledge.stores import build_store
from wl.llm import LLMGateway
from wl.loops import build_graph
from wl.memory import memory_tools, open_memory
from wl.obs.log import get_logger
from wl.prompts import Prompts
from wl.tools import SELECTORS, load_domain_tools, load_mcp_tools

log = get_logger(__name__)


def knowledge_tool(name: str, description: str, retriever, k: int, min_score: float) -> BaseTool:
    @tool(name, description=description, response_format="content_and_artifact")
    async def search(query: str) -> tuple[str, list[dict]]:
        """search"""
        docs = [d for d in await retriever.retrieve(query, None, k) if d.score >= min_score]
        if not docs:
            # Grounding: no evidence -> the model is told to say so instead of guessing.
            return (
                "관련 근거 문서를 찾지 못했습니다. 문서에 없는 내용은 답하지 말고 모른다고 안내하세요.",
                [],
            )
        return "", [d.to_dict() for d in docs]

    return search


@dataclass
class Deps:
    settings: Settings
    gateway: LLMGateway
    prompts: Prompts
    guard: Guardrails
    selector: object
    decision: object | None
    extra: dict = field(default_factory=dict)

    def system_prompt(self, agent: dict | None = None) -> str:
        app = self.settings.app
        name = (agent or {}).get("prompt") or "system"
        return self.prompts.render(
            name,
            agent_name=(agent or app).get("name", ""),
            agent_description=(agent or app).get("description", ""),
            has_knowledge=bool(self.settings.knowledge),
        )

    async def select_tools(
        self, query: str, roles: list[str] | None, only: list[str] | None = None
    ):
        if only is not None:  # sub-agent with a fixed tool set
            ok = self.selector.allowed(roles)
            return [self.selector.tools[n] for n in only if n in ok]
        return await self.selector.select_tools(query, roles=roles)

    def tool(self, name: str) -> BaseTool | None:
        return self.selector.tools.get(name)

    def tool_names(self) -> list[str]:
        return list(self.selector.tools)

    def is_risky(self, name: str) -> bool:
        t = self.tool(name)
        return bool(
            t
            and (
                (t.metadata or {}).get("risk") == "high"
                or name in self.settings.hitl.get("approve_tools", [])
            )
        )

    async def decide(self, text: str, labels: dict[str, str]) -> Decision:
        return await self.decision.decide(text, labels)


@dataclass
class Agent:
    settings: Settings
    deps: Deps
    graph: object


@contextlib.asynccontextmanager
async def build_agent(settings: Settings):
    gateway = LLMGateway(settings.llm)
    embedder = build_embedder(settings.embedding) if settings.embedding else None
    decision = build_decision(settings.decision, gateway)
    tcfg = settings.tools

    async with open_memory(settings.memory) as (checkpointer, store):
        tools = load_domain_tools(settings.domain_dir, tcfg.get("modules", []))
        tools += await load_mcp_tools(tcfg.get("mcp") or {})
        for k in settings.knowledge.get("sources", []):
            tools.append(
                knowledge_tool(
                    k["name"],
                    k["description"],
                    build_store(k, embedder),
                    k.get("top_k", 5),
                    k.get("min_score", 0.0),
                )
            )
        if settings.memory.get("long_term"):
            tools += memory_tools(store)

        selector = SELECTORS[tcfg.get("selector", "embedding_topk")](
            tools, embedder=embedder, k=tcfg.get("k", 5), always=tcfg.get("always", [])
        )
        await selector.index()
        deps = Deps(
            settings,
            gateway,
            Prompts(settings.domain_dir, settings.prompts.get("vars")),
            Guardrails(settings.guardrails, decision),
            selector,
            decision,
        )
        graph = build_graph(deps, checkpointer, store)
        log.info(
            "agent.ready",
            domain=settings.domain_dir.name,
            pattern=settings.loop.get("pattern"),
            tools=deps.tool_names(),
            checkpointer=settings.memory.get("checkpointer", "memory"),
        )
        yield Agent(settings, deps, graph)
