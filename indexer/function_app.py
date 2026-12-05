"""Azure Durable Functions indexer.

    POST /api/ingest            {"prefix": "docs/", "source": "search_documents", "metadata": {...}}
    GET  /api/ingest/{id}       runtime status + per-document stage progress (custom_status)

    ingest_orchestrator                  lists blobs, fans out one sub-orchestration per document
      └ document_orchestrator            parse → chunk → embed → index, each an activity with retry
            └ *_activity                 thin wrappers over wl.knowledge.ingest stage functions

Stage outputs go to blob (`<work container>/<instance>/<doc>/<stage>.json`) and only paths
travel through the orchestration history, which keeps history small and replays cheap.
The HTTP starter's traceparent rides along in the input ("carrier"), so every activity log and
outbound call joins the trace of the request that started the run.

Env: AGENT (domain folder), DOCS_CONTAINER, WORK_CONTAINER, AzureWebJobsStorage / STORAGE_ACCOUNT_URL
"""

import asyncio
import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path

import azure.durable_functions as df
import azure.functions as func

from azure.core.settings import settings as azure_settings

from wl.obs.trace import continue_trace, inject_headers

# Blob SDK uses azure-core's own HTTP pipeline (not make_http_client); this plugin makes it
# emit spans and send traceparent from the active context.
azure_settings.tracing_implementation = "opentelemetry"

app = df.DFApp(http_auth_level=func.AuthLevel.FUNCTION)

RETRY = df.RetryOptions(first_retry_interval_in_milliseconds=5000, max_number_of_attempts=3)
RETRY.backoff_coefficient = 2.0
RETRY.max_retry_interval = timedelta(minutes=1)
STAGES = ["parse", "chunk", "embed", "index"]


# ---------------------------------------------------------------- HTTP


@app.route(route="ingest", methods=["POST"])
@app.durable_client_input(client_name="client")
async def start_ingest(req: func.HttpRequest, client) -> func.HttpResponse:
    body = req.get_json()
    body["carrier"] = inject_headers()
    instance_id = await client.start_new("ingest_orchestrator", client_input=body)
    return client.create_check_status_response(req, instance_id)


@app.route(route="ingest/{instance_id}", methods=["GET"])
@app.durable_client_input(client_name="client")
async def ingest_status(req: func.HttpRequest, client) -> func.HttpResponse:
    st = await client.get_status(req.route_params["instance_id"], show_input=False)
    return func.HttpResponse(
        json.dumps(
            {
                "status": st.runtime_status.name if st.runtime_status else None,
                "progress": st.custom_status,
                "output": st.output,
            },
            ensure_ascii=False,
        ),
        mimetype="application/json",
    )


# ---------------------------------------------------------------- orchestrators


@app.orchestration_trigger(context_name="context")
def ingest_orchestrator(context: df.DurableOrchestrationContext):
    return (yield from run_ingest(context))


@app.orchestration_trigger(context_name="context")
def document_orchestrator(context: df.DurableOrchestrationContext):
    return (yield from run_document(context))


def run_ingest(context):
    inp = context.get_input()
    blobs = yield context.call_activity_with_retry("list_activity", RETRY, inp)
    tasks = [
        context.call_sub_orchestrator(
            "document_orchestrator",
            {**inp, "blob": b},
            # deterministic child id: a replay or re-run of the same doc never duplicates work
            instance_id=f"{context.instance_id}:{i}",
        )
        for i, b in enumerate(blobs)
    ]
    results = yield context.task_all(tasks)
    failed = [r for r in results if r["status"] != "succeeded"]
    return {
        "documents": len(results),
        "failed": failed,
        "chunks": sum(r.get("chunks", 0) for r in results),
    }


def run_document(context):
    inp = context.get_input()
    work = f"{context.parent_instance_id or context.instance_id}/{Path(inp['blob']).stem}"
    status = {"blob": inp["blob"], "stages": {s: "pending" for s in STAGES}}
    payload = {**inp, "work": work}
    out = {}
    for stage in STAGES:
        status["stages"][stage] = "running"
        context.set_custom_status(status)
        try:
            out = yield context.call_activity_with_retry(
                f"{stage}_activity", RETRY, {**payload, **out}
            )
        except (
            Exception
        ) as e:  # retries exhausted: report which stage failed, keep the other docs going
            status["stages"][stage] = "failed"
            context.set_custom_status(status)
            return {"blob": inp["blob"], "status": "failed", "stage": stage, "error": str(e)[:500]}
        status["stages"][stage] = "succeeded"
    context.set_custom_status(status)
    return {"blob": inp["blob"], "status": "succeeded", "chunks": out.get("chunks", 0)}


# ---------------------------------------------------------------- activities


def _settings():
    from wl.config import load_config

    return load_config(agent=os.getenv("AGENT"))


def _source(s, name: str | None) -> dict:
    return next(k for k in s.knowledge["sources"] if not name or k["name"] == name)


def _container(name_env: str):
    from azure.identity import DefaultAzureCredential
    from azure.storage.blob import BlobServiceClient

    if conn := os.getenv("AzureWebJobsStorage"):
        svc = BlobServiceClient.from_connection_string(conn)
    else:
        svc = BlobServiceClient(
            os.environ["STORAGE_ACCOUNT_URL"], credential=DefaultAzureCredential()
        )
    return svc.get_container_client(os.environ[name_env])


def _put(path: str, data) -> str:
    _container("WORK_CONTAINER").upload_blob(
        path, json.dumps(data, ensure_ascii=False), overwrite=True
    )
    return path


def _get(path: str):
    return json.loads(_container("WORK_CONTAINER").download_blob(path).readall())


@app.activity_trigger(input_name="inp")
def list_activity(inp: dict) -> list[str]:
    with continue_trace(inp.get("carrier", {})):
        docs = _container("DOCS_CONTAINER")
        return [
            b.name
            for b in docs.list_blobs(name_starts_with=inp.get("prefix", ""))
            if b.name.lower().endswith(".pdf")
        ]


@app.activity_trigger(input_name="inp")
def parse_activity(inp: dict) -> dict:
    from wl.knowledge.ingest import parse, title_extractor

    with continue_trace(inp.get("carrier", {})), tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / Path(inp["blob"]).name
        local.write_bytes(_container("DOCS_CONTAINER").download_blob(inp["blob"]).readall())
        parsed = parse(str(local), title_extractor(_settings().knowledge.get("title_extractor")))
        parsed["uri"] = inp["blob"]
        return {"parsed": _put(f"{inp['work']}/parse.json", parsed)}


@app.activity_trigger(input_name="inp")
def chunk_activity(inp: dict) -> dict:
    from wl.knowledge.ingest import chunk

    with continue_trace(inp.get("carrier", {})):
        k = _source(_settings(), inp.get("source"))
        chunks = chunk(
            _get(inp["parsed"]),
            k.get("chunk_size", 800),
            k.get("chunk_overlap", 100),
            inp.get("metadata"),
        )
        return {"chunks_path": _put(f"{inp['work']}/chunk.json", chunks), "chunks": len(chunks)}


@app.activity_trigger(input_name="inp")
def embed_activity(inp: dict) -> dict:
    from wl.embedding import build_embedder
    from wl.knowledge.ingest import embed

    with continue_trace(inp.get("carrier", {})):
        vectors = asyncio.run(
            embed(_get(inp["chunks_path"]), build_embedder(_settings().embedding))
        )
        return {**inp, "vectors_path": _put(f"{inp['work']}/embed.json", vectors)}


@app.activity_trigger(input_name="inp")
def index_activity(inp: dict) -> dict:
    from wl.embedding import build_embedder
    from wl.knowledge.ingest import index
    from wl.knowledge.stores import build_store

    with continue_trace(inp.get("carrier", {})):
        s = _settings()
        store = build_store(_source(s, inp.get("source")), build_embedder(s.embedding))
        n = asyncio.run(index(_get(inp["chunks_path"]), _get(inp["vectors_path"]), store))
        return {"chunks": n}
