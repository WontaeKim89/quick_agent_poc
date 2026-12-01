"""Tool selector. Port: select_tools(query, k) -> list[BaseTool].

The catalog (domain tools + MCP tools + knowledge tool) lives inside the selector. Default
strategy: embed tool descriptions once, pick the top-k closest to the query, then add the
`always` tools. With k or fewer tools nothing is filtered.

Tool metadata (BaseTool.metadata) understood by the core:
  risk: "high"      -> HITL approval before it runs
  roles: [..]       -> only users with one of these roles get it
  timeout: seconds  -> per-call timeout
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
from langchain_core.tools import BaseTool

from wl.obs.log import get_logger
from wl.obs.trace import inject_headers, make_http_client

log = get_logger(__name__)


def with_meta(t: BaseTool, **meta) -> BaseTool:
    t.metadata = {**(t.metadata or {}), **meta}
    return t


def load_domain_tools(domain_dir: Path, modules: list[str]) -> list[BaseTool]:
    tools: list[BaseTool] = []
    for mod in modules:
        path = domain_dir / f"{mod}.py"
        spec = importlib.util.spec_from_file_location(f"domain_{domain_dir.name}_{mod}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        tools += [v for v in vars(module).values() if isinstance(v, BaseTool)]
    return tools


def _mcp_meta_traceparent() -> None:
    """Every MCP tools/call carries traceparent in params._meta, for all transports.

    HTTP transports also get the header from make_http_client, but stdio has no headers:
    _meta is the only place. langchain-mcp-adapters does not pass `meta`, so we wrap
    ClientSession.call_tool once.
    ponytail: patches a third-party method; drop it when the adapter exposes `meta`.
    """
    from mcp import ClientSession

    orig = ClientSession.call_tool
    if getattr(orig, "_wl_trace", False):
        return

    async def call_tool(
        self, name, arguments=None, read_timeout_seconds=None, progress_callback=None, *, meta=None
    ):
        return await orig(
            self,
            name,
            arguments,
            read_timeout_seconds,
            progress_callback,
            meta=inject_headers(meta),
        )

    call_tool._wl_trace = True
    ClientSession.call_tool = call_tool


async def load_mcp_tools(servers: dict) -> list[BaseTool]:
    """servers: {name: {transport: streamable_http, url: ..., headers: {...}}}"""
    if not servers:
        return []
    from langchain_mcp_adapters.client import MultiServerMCPClient

    _mcp_meta_traceparent()
    conns = {}
    for name, c in servers.items():
        c = dict(c)
        if c.get("transport") in ("streamable_http", "sse"):
            # Our factory adds traceparent so MCP server logs join the agent trace.
            c["httpx_client_factory"] = (
                lambda headers=None, timeout=None, auth=None: make_http_client(
                    headers=headers, timeout=timeout or 30, auth=auth
                )
            )
        conns[name] = c
    tools = await MultiServerMCPClient(conns).get_tools()
    log.info("mcp.loaded", servers=list(servers), tools=[t.name for t in tools])
    return tools


def _desc(t: BaseTool) -> str:
    return f"{t.name}: {t.description}"


class EmbeddingTopKSelector:
    def __init__(
        self, tools: list[BaseTool], embedder, k: int = 5, always: list[str] | None = None
    ):
        self.tools = {t.name: t for t in tools}
        self.embedder, self.k = embedder, k
        self.always = [n for n in (always or []) if n in self.tools]
        self._names: list[str] = []
        self._mat: np.ndarray | None = None

    async def index(self) -> None:
        self._names = [n for n in self.tools if n not in self.always]
        if len(self._names) > self.k:
            vecs = await self.embedder.embed_documents([_desc(self.tools[n]) for n in self._names])
            self._mat = _normalize(np.array(vecs, dtype=np.float32))

    def allowed(self, roles: list[str] | None) -> set[str]:
        out = set()
        for name, t in self.tools.items():
            need = (t.metadata or {}).get("roles")
            if not need or (roles and set(need) & set(roles)):
                out.add(name)
        return out

    async def select_tools(
        self, query: str, k: int | None = None, roles: list[str] | None = None
    ) -> list[BaseTool]:
        k = k or self.k
        ok = self.allowed(roles)
        names = [n for n in self._names if n in ok]
        if self._mat is not None and len(names) > k:
            q = _normalize(np.array([await self.embedder.embed_query(query)], dtype=np.float32))[0]
            scores = self._mat @ q
            ranked = [self._names[i] for i in np.argsort(-scores) if self._names[i] in ok]
            names = ranked[:k]
            log.debug(
                "tools.selected",
                picked=names,
                scores={
                    self._names[i]: round(float(scores[i]), 3) for i in np.argsort(-scores)[:k]
                },
            )
        return [self.tools[n] for n in [*names, *(a for a in self.always if a in ok)]]


class AllToolsSelector(EmbeddingTopKSelector):
    """Swap-proof adapter: no similarity filtering (tiny domains, debugging selection)."""

    def __init__(self, tools: list[BaseTool], embedder=None, always: list[str] | None = None, **_):
        super().__init__(tools, embedder, k=10**9, always=always)


def _normalize(m: np.ndarray) -> np.ndarray:
    return m / np.clip(np.linalg.norm(m, axis=1, keepdims=True), 1e-9, None)


SELECTORS = {"embedding_topk": EmbeddingTopKSelector, "all": AllToolsSelector}
