"""OpenAI-compatible /v1/embeddings server for wt-e5 (LoRA on multilingual-e5-small-ko-v2).

e5 needs "query: " / "passage: " prefixes. Callers pick them through the model alias, so the
agent side stays a plain OpenAI client:
  wt-e5-query   -> "query: " + text
  wt-e5-passage -> "passage: " + text

Run:  uv run --extra serving uvicorn serving.embedding_server:app --port 8090
Env:  EMBED_BASE_MODEL, EMBED_ADAPTER (set EMBED_ADAPTER="" to serve the base model), EMBED_API_KEY
"""

import os

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

BASE = os.getenv("EMBED_BASE_MODEL", "dragonkue/multilingual-e5-small-ko-v2")
ADAPTER = os.getenv("EMBED_ADAPTER", "1T/wt-e5-small-ko-insurance-v1")
API_KEY = os.getenv("EMBED_API_KEY", "")
PREFIX = {"query": "query: ", "passage": "passage: "}

app = FastAPI(title="wt-e5 embeddings")
_model = None


def model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer

        _model = SentenceTransformer(BASE, device="cpu")
        if ADAPTER:
            from peft import PeftModel

            # Merge once so inference runs at base-model speed.
            peft = PeftModel.from_pretrained(_model[0].auto_model, ADAPTER)
            _model[0].auto_model = peft.merge_and_unload()
    return _model


class EmbeddingRequest(BaseModel):
    model: str
    input: str | list[str]


@app.post("/v1/embeddings")
def embeddings(req: EmbeddingRequest, authorization: str = Header(default="")):
    if API_KEY and authorization != f"Bearer {API_KEY}":
        raise HTTPException(401, "invalid api key")
    kind = req.model.rsplit("-", 1)[-1]
    if kind not in PREFIX:
        raise HTTPException(400, "model must end with -query or -passage")
    texts = [req.input] if isinstance(req.input, str) else req.input
    vecs = model().encode(
        [PREFIX[kind] + t for t in texts], normalize_embeddings=True, batch_size=32
    )
    return {
        "object": "list",
        "model": req.model,
        "data": [
            {"object": "embedding", "index": i, "embedding": v.tolist()} for i, v in enumerate(vecs)
        ],
        "usage": {"prompt_tokens": 0, "total_tokens": 0},
    }


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [{"id": f"wt-e5-{k}", "object": "model"} for k in PREFIX]}


@app.get("/healthz")
def healthz():
    return {"ok": True}
