"""In-VNet data-plane tasks for staging, run by the ACA Job job-wlagent-ops (api image).

The GitHub runner only talks to Azure's control plane; anything that needs Postgres, AI Search,
Storage or Langfuse (all private) runs here.

    python ops.py all              migrate + langfuse + trace
    python ops.py migrate          checkpointer/store tables
    python ops.py langfuse         Langfuse health + project keys valid
    python ops.py trace            one agent turn, then find its trace_id in Langfuse
    python ops.py eval [domains/x ...]  golden set per domain, one JSON line per case (TTFT, latency, tokens)

Env: the app env + LANGFUSE_HOST/PUBLIC_KEY/SECRET_KEY.
The indexer run is triggered by the workflow itself (function inbound allows the runner IP briefly).
"""

import asyncio
import json
import os
import sys

import httpx

from wl.obs.trace import make_http_client

LF = os.getenv("LANGFUSE_HOST", "")
LF_AUTH = (os.getenv("LANGFUSE_PUBLIC_KEY", ""), os.getenv("LANGFUSE_SECRET_KEY", ""))


def log(step: str, **kw) -> None:
    print(json.dumps({"ops": step, **kw}, ensure_ascii=False), flush=True)


async def migrate() -> None:
    from wl.config import load_config
    from wl.memory import open_memory

    async with open_memory(load_config().memory):  # setup() creates/upgrades the tables
        pass
    log("migrate", ok=True)


async def langfuse() -> None:
    async with make_http_client(auth=LF_AUTH) as c:
        for _ in range(60):  # first boot pulls images and runs migrations
            try:
                if (await c.get(f"{LF}/api/public/health")).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(10)
        r = await c.get(f"{LF}/api/public/projects")
        r.raise_for_status()
        projects = r.json()["data"]
        # Framing/cookie headers as Langfuse serves them (read-only; for embedding decisions)
        keep = (
            "x-frame-options",
            "content-security-policy",
            "set-cookie",
            "location",
            "server",
            "via",
        )
        for path in ["/", f"/project/{projects[0]['id']}/traces/x"]:
            h = (await c.get(f"{LF}{path}", follow_redirects=False)).headers
            log("langfuse.headers", path=path, **{k: h.get_list(k) for k in keep if k in h})
    log(
        "langfuse", ok=True, projects=[p["name"] for p in projects], ids=[p["id"] for p in projects]
    )


async def trace() -> None:
    from opentelemetry import trace as otel

    from wl.agent import build_agent
    from wl.api import setup_observability
    from wl.config import load_config
    from wl.eval import run_case
    from wl.obs.trace import current_trace_id, tracer

    s = load_config()
    setup_observability(s)
    async with build_agent(s) as agent:
        with tracer.start_as_current_span("ops.trace-check"):
            tid = current_trace_id()
            res = await run_case(agent, {"question": "가입 가능한 나이를 알려줘"})
    otel.get_tracer_provider().force_flush()
    async with make_http_client(auth=LF_AUTH) as c:
        for _ in range(30):  # ingestion is async (worker -> ClickHouse)
            await asyncio.sleep(10)
            r = await c.get(f"{LF}/api/public/traces/{tid}")
            if r.status_code == 200:
                break
    log("trace", trace_id=tid, found=r.status_code == 200, answer=res["answer"][:200])
    if r.status_code != 200:
        raise SystemExit(f"trace {tid} not found in Langfuse ({r.status_code})")


async def search_probe(s) -> None:
    """One direct retrieval per knowledge source: hit count or the error (no document text)."""
    from wl.embedding import build_embedder
    from wl.knowledge.stores import build_store

    import time

    embedder = build_embedder(s.embedding)
    for src in s.knowledge.get("sources", []):
        step, t0 = "embed", time.perf_counter()
        try:
            await embedder.embed_query("보장 내용")  # timed on its own: the embed app may be cold
            t_embed = round((time.perf_counter() - t0) * 1000)
            step, t0 = "search", time.perf_counter()
            docs = await build_store(dict(src), embedder).retrieve("보장 내용", k=3)
            log(
                "search.probe",
                source=src["name"],
                embed_ms=t_embed,
                search_ms=round((time.perf_counter() - t0) * 1000),
                hits=len(docs),
                top=[round(d.score, 3) for d in docs],
            )
        except Exception as e:  # noqa: BLE001 - report, do not stop the eval
            log(
                "search.probe",
                source=src["name"],
                stage=step,
                ms=round((time.perf_counter() - t0) * 1000),
                error=repr(e)[:800],
            )


async def eval_(domain: str = "") -> None:
    """Golden set; one log line per case (answer, checks, TTFT, latency, tokens) + a summary line."""
    import subprocess

    from wl.agent import build_agent
    from wl.api import setup_observability
    from wl.config import load_config
    from wl.eval import run_eval

    s = load_config(agent=domain or None)
    setup_observability(s)
    await search_probe(s)
    mcp = None
    if (s.domain_dir / "mcp_server.py").exists():  # example domains ship their MCP server
        mcp = subprocess.Popen([sys.executable, str(s.domain_dir / "mcp_server.py")])
        await asyncio.sleep(5)
    try:
        async with build_agent(s) as agent:
            report = await run_eval(s.domain_dir, agent)
    finally:
        if mcp:
            mcp.terminate()
    for r in report["results"]:
        log("eval.case", domain=report["domain"], **r)
    log(
        "eval",
        domain=report["domain"],
        score=report["score"],
        passed=report["passed"],
        total=report["total"],
    )


TASKS = {"migrate": migrate, "langfuse": langfuse, "trace": trace, "eval": eval_}

if __name__ == "__main__":
    names = sys.argv[1:] or ["all"]
    if names[0] == "eval":  # eval [domains/<name> ...]
        for d in names[1:] or [""]:
            asyncio.run(eval_(d))
        sys.exit(0)
    if names == ["all"]:
        names = ["migrate", "langfuse", "trace"]
    for n in names:
        asyncio.run(TASKS[n]())
