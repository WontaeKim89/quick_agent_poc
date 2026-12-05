"""In-VNet data-plane tasks for staging, run by the ACA Job job-wlagent-ops (api image).

The GitHub runner only talks to Azure's control plane; anything that needs Postgres, AI Search,
Storage or Langfuse (all private) runs here.

    python ops.py all              migrate + langfuse + trace
    python ops.py migrate          checkpointer/store tables
    python ops.py langfuse         Langfuse health + project keys valid
    python ops.py trace            one agent turn, then find its trace_id in Langfuse
    python ops.py eval [domains/x ...]  golden set per domain, one JSON line per case (TTFT, latency, tokens)
    python ops.py retitle          dry run: recompute citation titles, log counts + samples
    python ops.py retitle-apply    same, then merge only {id, title} into AI Search (vectors untouched)

Env: the app env + LANGFUSE_HOST/PUBLIC_KEY/SECRET_KEY.
The indexer run is triggered by the workflow itself (function inbound allows the runner IP briefly).
"""

import asyncio
import json
import os
import re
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
        # Framing headers as Langfuse serves them (names/values only, no cookies). /healthz is the
        # one path the lf proxy (Easy Auth + Caddy) passes unauthenticated; the workflow fetches it
        # through the proxy to see what the proxy adds or drops.
        keep = (
            "cross-origin-opener-policy",
            "x-frame-options",
            "content-security-policy",
            "server",
            "via",
        )
        for path in ["/", "/project/wlagent-staging/traces/x", "/healthz"]:
            r = await c.get(f"{LF}{path}", follow_redirects=False)
            log(
                "langfuse.headers",
                path=path,
                status=r.status_code,
                **{k: r.headers.get_list(k) for k in keep if k in r.headers},
            )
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
    queries = [
        q
        for q in os.getenv(
            "PROBE_QUERIES", "보장 내용|납입면제?|이 상품의 해외 여행 중 휴대품 도난 보상 한도는?"
        ).split("|")
        if q
    ]
    for src in s.knowledge.get("sources", []):
        for q in queries:
            step, t0 = "embed", time.perf_counter()
            try:
                await embedder.embed_query(q)  # timed on its own: the embed app may be cold
                t_embed = round((time.perf_counter() - t0) * 1000)
                step, t0 = "search", time.perf_counter()
                docs = await build_store(dict(src), embedder).retrieve(q, k=3)
                log(
                    "search.probe",
                    source=src["name"],
                    query=q,
                    embed_ms=t_embed,
                    search_ms=round((time.perf_counter() - t0) * 1000),
                    hits=len(docs),
                    top=[round(d.score, 3) for d in docs],
                )
            except Exception as e:  # noqa: BLE001 - report, do not stop the eval
                log(
                    "search.probe",
                    source=src["name"],
                    query=q,
                    stage=step,
                    ms=round((time.perf_counter() - t0) * 1000),
                    error=repr(e)[:800],
                )


async def e2e() -> None:
    """API-level E2E inside the VNet: the web app's process (same image) on localhost, real
    Foundry / AI Search / Postgres. Scenarios: document question, tool question, HITL approve,
    cancel. Plus the static UI files. One log line per scenario."""
    import subprocess
    import time
    import uuid

    PORT = os.getenv("E2E_PORT", "8000")

    def inp(text: str, thread: str | None = None, resume: list | None = None) -> dict:
        return {
            "thread_id": thread or f"e2e-{uuid.uuid4()}",
            "run_id": str(uuid.uuid4()),
            "state": {},
            "messages": (
                [] if resume else [{"id": str(uuid.uuid4()), "role": "user", "content": text}]
            ),
            "tools": [],
            "context": [],
            "forwarded_props": {},
            **({"resume": resume} if resume else {}),
        }

    async def run(c, body: dict, cancel_after: str | None = None) -> dict:
        t0, events, text, sources, outcome, interrupts = time.perf_counter(), [], "", [], None, []
        async with c.stream("POST", "/agent/run", json=body) as r:
            status = r.status_code
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                ev = json.loads(line[5:])
                events.append(ev["type"])
                if ev["type"] == "TEXT_MESSAGE_CONTENT":
                    text += ev.get("delta", "")
                elif ev["type"] == "STATE_SNAPSHOT":
                    sources = (ev.get("snapshot") or {}).get("sources", [])
                elif ev["type"] == "RUN_FINISHED":
                    outcome = ev.get("outcome") or {}
                    interrupts = outcome.get("interrupts") or []
                if cancel_after and ev["type"] == cancel_after and len(events) < 50:
                    await c.post(f"/agent/runs/{body['run_id']}/cancel")
                    cancel_after = None
        return {
            "http": status,
            "ms": round((time.perf_counter() - t0) * 1000),
            "events": [e for i, e in enumerate(events) if i == 0 or e != events[i - 1]],
            "outcome": (outcome or {}).get("type"),
            "interrupts": [{"id": i["id"], "reason": i.get("reason")} for i in interrupts],
            "sources": [{"id": x.get("id"), "score": x.get("score")} for x in sources],
            "answer": text,
        }

    # The web container's process on localhost: real HTTP + SSE, so cancel/reconnect behave.
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "wl.api:app", "--host", "127.0.0.1", "--port", PORT]
    )
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=300) as c:
            for _ in range(180):
                try:
                    if (await c.get("/healthz")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(1)
            idx = await c.get("/")
            assets = re.findall(r'/assets/[^"]+', idx.text)
            codes = {a: (await c.get(a)).status_code for a in assets}
            log(
                "e2e.step",
                scenario="static UI",
                request="GET / + /assets/*",
                http=idx.status_code,
                assets=codes,
                info=(await c.get("/agent/info")).status_code,
            )

            body = inp("보험료 납입면제 조건 알려줘")
            log(
                "e2e.step",
                scenario="document question",
                request=body["messages"][0]["content"],
                **await run(c, body),
            )

            body = inp("1990년 5월 3일생 보험나이 계산해줘")
            log(
                "e2e.step",
                scenario="tool question",
                request=body["messages"][0]["content"],
                **await run(c, body),
            )

            body = inp("계약번호 P-1001 해지해줘")
            first = await run(c, body)
            log(
                "e2e.step", scenario="HITL request", request=body["messages"][0]["content"], **first
            )
            if first["interrupts"]:
                resume = [
                    {
                        "interrupt_id": first["interrupts"][0]["id"],
                        "status": "resolved",
                        "payload": {"action": "approve"},
                    }
                ]
                body2 = inp("", thread=body["thread_id"], resume=resume)
                log(
                    "e2e.step",
                    scenario="HITL approve",
                    request="resume: approve",
                    **await run(c, body2),
                )

            body = inp("암 진단비 지급 사유와 감액 기간을 자세히 설명해줘")
            log(
                "e2e.step",
                scenario="cancel",
                request=body["messages"][0]["content"] + " (cancel on first step)",
                **await run(c, body, cancel_after="STEP_STARTED"),
            )
    finally:
        server.terminate()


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


async def retitle(apply: bool = False) -> None:
    """Recompute each document's title from its first page-1 chunk with the configured
    TitleExtractor and merge only {id, title} (vectors keep the old title until a full re-index)."""
    from pathlib import Path

    from wl.config import load_config
    from wl.embedding import build_embedder
    from wl.knowledge.ingest import title_extractor
    from wl.knowledge.stores import AzureAISearchStore, _check, build_store

    s = load_config()
    titles = title_extractor(s.knowledge.get("title_extractor"))
    for src in s.knowledge.get("sources", []):
        store = build_store(dict(src), build_embedder(s.embedding))
        if not isinstance(store, AzureAISearchStore):
            continue
        base = f"{store.endpoint}/indexes/{store.index}/docs"
        async with make_http_client(headers=await store._headers(), timeout=60) as c:
            rows, skip = [], 0
            while True:
                r = await c.post(
                    f"{base}/search?api-version={store.API}",
                    json={
                        "search": "*",
                        "select": "id,title,uri,page,text",
                        "top": 1000,
                        "skip": skip,
                    },
                )
                _check(r)
                page = r.json()["value"]
                rows += page
                skip += len(page)
                if len(page) < 1000:
                    break
            docs: dict[str, list[dict]] = {}
            for d in rows:  # chunk id = <doc_id>-<page>-<j>
                docs.setdefault(d["id"].rsplit("-", 2)[0], []).append(d)
            merges, samples = [], []
            for chunks in docs.values():
                first = min(
                    chunks, key=lambda d: (d.get("page") or 0, int(d["id"].rsplit("-", 1)[1]))
                )
                text = first["text"] if first.get("page") == 1 else ""
                new = titles.extract(Path(first.get("uri") or ""), [{"page": 1, "text": text}], {})
                old = first.get("title", "")
                if new and new != old:
                    merges += [
                        {"@search.action": "merge", "id": d["id"], "title": new} for d in chunks
                    ]
                    samples.append({"old": old, "new": new})
            log(
                "retitle",
                source=src["name"],
                apply=apply,
                chunks=len(rows),
                docs=len(docs),
                docs_changed=len(samples),
                chunks_changed=len(merges),
                titles=samples,  # quotes document names: kept off the public log by the workflow
            )
            if not apply:
                continue
            failed = 0
            for i in range(0, len(merges), 500):
                r = await c.post(
                    f"{base}/index?api-version={store.API}", json={"value": merges[i : i + 500]}
                )
                _check(r)
                failed += sum(not v.get("status") for v in r.json()["value"])
            log("retitle.applied", source=src["name"], merged=len(merges) - failed, failed=failed)
            if failed:
                raise SystemExit(f"retitle: {failed} merges failed")


TASKS = {
    "migrate": migrate,
    "langfuse": langfuse,
    "trace": trace,
    "e2e": e2e,
    "retitle": retitle,
    "retitle-apply": lambda: retitle(apply=True),
}

if __name__ == "__main__":
    # tasks in order; "eval" takes the domains that follow it: eval domains/a domains/b e2e
    args = sys.argv[1:] or ["all"]
    if args == ["all"]:
        args = ["migrate", "langfuse", "trace"]
    i = 0
    while i < len(args):
        if args[i] == "eval":
            doms = []
            while i + 1 < len(args) and args[i + 1].startswith("domains/"):
                i += 1
                doms.append(args[i])
            for d in doms or [""]:
                asyncio.run(eval_(d))
        else:
            asyncio.run(TASKS[args[i]]())
        i += 1
