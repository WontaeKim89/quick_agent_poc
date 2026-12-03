"""Golden-set runner. Port: run_eval(dataset, agent) -> Report.

domains/<name>/golden.jsonl, one case per line:
  {"question": "...", "expect_contains": ["..."], "expect_tools": ["..."],
   "expect_source": "title substring", "expect_interrupt": false, "judge": "rubric for the judge model"}

Run:  uv run python -m wl.eval domains/bank-faq --min 0.8 [--out report.json]
The judge uses llm.roles.judge (a non-Anthropic model by default config).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

from ag_ui import core as ag
from pydantic import BaseModel

from wl.streaming import run_events


class Verdict(BaseModel):
    passed: bool
    reason: str


async def run_case(agent, case: dict) -> dict:
    inp = ag.RunAgentInput(
        thread_id=f"eval-{uuid.uuid4()}",
        run_id=str(uuid.uuid4()),
        state={},
        messages=[ag.UserMessage(id=str(uuid.uuid4()), role="user", content=case["question"])],
        tools=[],
        context=[],
        forwarded_props={},
    )
    text, tools, sources, outcome = "", [], [], None
    t0, ttft_ms, usage = time.perf_counter(), None, {}
    async for ev in run_events(agent, inp):
        if ev.type == ag.EventType.TEXT_MESSAGE_CONTENT:
            if ttft_ms is None:
                ttft_ms = round((time.perf_counter() - t0) * 1000)
            text += ev.delta
        elif ev.type == ag.EventType.TOOL_CALL_START:
            tools.append(ev.tool_call_name)
        elif ev.type == ag.EventType.STATE_SNAPSHOT:
            sources = ev.snapshot.get("sources", [])
        elif ev.type == ag.EventType.RUN_FINISHED:
            outcome = ev.outcome.type if ev.outcome else "success"
            for u in getattr(ev, "usage", None) or []:
                usage["input_tokens"] = usage.get("input_tokens", 0) + (u.input_tokens or 0)
                usage["output_tokens"] = usage.get("output_tokens", 0) + (u.output_tokens or 0)
        elif ev.type == ag.EventType.RUN_ERROR:
            outcome = "error"
    total_ms = round((time.perf_counter() - t0) * 1000)

    checks: dict[str, bool] = {}
    if want := case.get("expect_contains"):
        checks["contains"] = all(w in text for w in want)
    if want := case.get("expect_tools"):
        checks["tools"] = all(t in tools for t in want)  # path check: right tools were called
    if want := case.get("expect_source"):
        checks["source"] = any(want in s.get("title", "") for s in sources)
    checks["outcome"] = outcome == ("interrupt" if case.get("expect_interrupt") else "success")
    if rubric := case.get("judge"):
        llm = agent.deps.gateway.get_llm("judge", schema=Verdict)
        v = await llm.ainvoke(
            [
                ("system", "답변이 기준을 만족하는지 판정한다."),
                ("user", f"질문: {case['question']}\n기준: {rubric}\n답변: {text}"),
            ]
        )
        checks["judge"] = v.passed
    return {
        "question": case["question"],
        "passed": all(checks.values()),
        "checks": checks,
        "tools": tools,
        "sources": [{"id": s.get("id"), "score": s.get("score")} for s in sources],
        "answer": text,
        # measured at the client side of the event stream: TTFT = first answer token
        "ttft_ms": ttft_ms,
        "total_ms": total_ms,
        **usage,
    }


async def run_eval(domain_dir: Path, agent) -> dict:
    cases = [
        json.loads(l) for l in (domain_dir / "golden.jsonl").read_text().splitlines() if l.strip()
    ]
    results = [
        await run_case(agent, c) for c in cases
    ]  # sequential: local models serve one at a time
    passed = sum(r["passed"] for r in results)
    return {
        "domain": domain_dir.name,
        "total": len(results),
        "passed": passed,
        "score": round(passed / max(len(results), 1), 3),
        "results": results,
    }


async def _main(a) -> int:
    from wl.agent import build_agent
    from wl.api import setup_observability
    from wl.config import load_config

    s = load_config(agent=a.domain)
    setup_observability(s)
    async with build_agent(s) as agent:
        report = await run_eval(s.domain_dir, agent)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    Path(a.out).write_text(text) if a.out else sys.stdout.write(text + "\n")
    sys.stderr.write(
        f"eval {report['domain']}: {report['passed']}/{report['total']} (score {report['score']})\n"
    )
    return 0 if report["score"] >= a.min else 1  # CI regression gate


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("domain")
    ap.add_argument("--min", type=float, default=0.0)
    ap.add_argument("--out", default="")
    sys.exit(asyncio.run(_main(ap.parse_args())))
