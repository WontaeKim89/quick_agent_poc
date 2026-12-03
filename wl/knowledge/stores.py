"""Knowledge access. Port: retrieve(query, filters, k) -> list[Doc]  (+ upsert for indexing).

RAG stores are the first adapters. Anything that can answer "give me evidence for this query"
(an ontology/graph lookup, a SQL view, a web search) can implement the same port and be
listed under `knowledge.sources` in agent.yaml; the agent and UI only ever see Doc.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np

from wl.config import ROOT
from wl.obs.trace import make_http_client


@dataclass
class Doc:
    id: str
    text: str
    score: float = 0.0
    title: str = ""
    page: int | None = None
    uri: str = ""
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


class Retriever(Protocol):
    async def retrieve(self, query: str, filters: dict | None = None, k: int = 5) -> list[Doc]: ...


def _tokens(text: str) -> list[str]:
    # Char bigrams work for Korean without a morphological analyzer; words keep codes/numbers.
    words = re.findall(r"[\w]+", text.lower())
    grams = [w[i : i + 2] for w in words for i in range(max(1, len(w) - 1))]
    return words + grams


def _match(meta: dict, filters: dict | None) -> bool:
    return all(
        meta.get(k) == v or (isinstance(v, list) and meta.get(k) in v)
        for k, v in (filters or {}).items()
    )


class LocalHybridStore:
    """Files under data/index/<name>__<model_id>/. Vector cosine + BM25, fused with RRF.

    Good up to ~100k chunks on one box; beyond that use azure_ai_search or pgvector.
    """

    def __init__(self, index: str, embedder, path: str = "data/index", rrf_k: int = 60, **_):
        # **_: the same yaml block may also carry azure_ai_search params (store switched by env).
        self.embedder = embedder
        # model_id in the folder name: a different embedding model can never read this index.
        self.dir = ROOT / path / f"{index}__{embedder.model_id}"
        self.rrf_k = rrf_k
        self._load()

    def _load(self) -> None:
        f = self.dir / "chunks.jsonl"
        self.docs = [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []
        v = self.dir / "vectors.npy"
        self.vecs = np.load(v) if v.exists() else np.zeros((0, self.embedder.dimension), np.float32)
        self._bm25()

    def _bm25(self) -> None:
        self.tf = [Counter(_tokens(d["text"])) for d in self.docs]
        self.len = np.array([sum(c.values()) for c in self.tf], dtype=np.float32)
        df = Counter(t for c in self.tf for t in c)
        n = max(len(self.docs), 1)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def _bm25_scores(self, query: str, k1=1.5, b=0.75) -> np.ndarray:
        avg = float(self.len.mean()) if len(self.len) else 1.0
        q = _tokens(query)
        out = np.zeros(len(self.docs), dtype=np.float32)
        for i, tf in enumerate(self.tf):
            s = 0.0
            for t in q:
                if f := tf.get(t):
                    s += self.idf[t] * f * (k1 + 1) / (f + k1 * (1 - b + b * self.len[i] / avg))
            out[i] = s
        return out

    async def retrieve(self, query: str, filters: dict | None = None, k: int = 5) -> list[Doc]:
        if not self.docs:
            return []
        qv = np.array(await self.embedder.embed_query(query), dtype=np.float32)
        vec = self.vecs @ (qv / np.linalg.norm(qv))
        kw = self._bm25_scores(query)
        ok = [i for i, d in enumerate(self.docs) if _match(d.get("metadata", {}), filters)]
        rank_v = {i: r for r, i in enumerate(sorted(ok, key=lambda i: -vec[i]))}
        rank_k = {i: r for r, i in enumerate(sorted(ok, key=lambda i: -kw[i]))}
        fused = {i: 1 / (self.rrf_k + rank_v[i]) + 1 / (self.rrf_k + rank_k[i]) for i in ok}
        top = sorted(fused, key=lambda i: -fused[i])[:k]
        return [Doc(**{**self.docs[i], "score": round(float(vec[i]), 4)}) for i in top]

    async def upsert(self, chunks: list[dict], vectors: list[list[float]]) -> int:
        self.dir.mkdir(parents=True, exist_ok=True)
        ids = {c["id"] for c in chunks}
        keep = [i for i, d in enumerate(self.docs) if d["id"] not in ids]
        docs = [self.docs[i] for i in keep] + chunks
        vecs = (
            np.vstack([self.vecs[keep], np.array(vectors, dtype=np.float32)])
            if keep
            else np.array(vectors, dtype=np.float32)
        )
        vecs = vecs / np.clip(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9, None)
        (self.dir / "chunks.jsonl").write_text(
            "\n".join(json.dumps(d, ensure_ascii=False) for d in docs) + "\n"
        )
        np.save(self.dir / "vectors.npy", vecs)
        self._load()
        return len(chunks)


class AzureAISearchStore:
    """Azure AI Search over REST (hybrid: BM25 + vector, optional semantic reranker).

    REST instead of the SDK so the call goes through make_http_client (traceparent).
    """

    API = "2024-07-01"

    def __init__(
        self,
        index: str,
        embedder,
        endpoint: str,
        api_key: str = "",
        semantic_config: str | None = None,
    ):
        self.embedder, self.endpoint = embedder, endpoint.rstrip("/")
        # Azure index names: lowercase letters, digits, single dashes (no "--", no leading/trailing dash)
        self.index = re.sub(r"[^a-z0-9]+", "-", f"{index}-{embedder.model_id}".lower()).strip("-")
        self.semantic_config = semantic_config
        self._api_key = api_key
        self._cred = None

    def _token(self) -> str:
        # sync credential (cached, refreshes itself): the aio variant needs aiohttp in every image
        if self._cred is None:
            from azure.identity import DefaultAzureCredential

            self._cred = DefaultAzureCredential()
        return self._cred.get_token("https://search.azure.com/.default").token

    async def _headers(self) -> dict:
        if self._api_key:
            return {"api-key": self._api_key}
        return {"Authorization": f"Bearer {await asyncio.to_thread(self._token)}"}

    def _filter(self, filters: dict | None) -> str | None:
        parts = []
        for k, v in (filters or {}).items():
            vals = v if isinstance(v, list) else [v]
            parts.append("(" + " or ".join(f"metadata/{k} eq '{x}'" for x in vals) + ")")
        return " and ".join(parts) or None

    async def retrieve(self, query: str, filters: dict | None = None, k: int = 5) -> list[Doc]:
        qv = np.array(await self.embedder.embed_query(query), dtype=np.float32)
        qv /= np.linalg.norm(qv)
        body = {
            "search": query,
            "top": k,
            "vectorQueries": [
                {
                    "kind": "vector",
                    "vector": qv.tolist(),
                    "fields": "vector",
                    "k": max(k * 5, 50),
                }
            ],
        }
        if f := self._filter(filters):
            body["filter"] = f
        if self.semantic_config:
            body |= {"queryType": "semantic", "semanticConfiguration": self.semantic_config}
        async with make_http_client(headers=await self._headers()) as c:
            r = await c.post(
                f"{self.endpoint}/indexes/{self.index}/docs/search?api-version={self.API}",
                json=body,
            )
            r.raise_for_status()

        # Order = Azure hybrid (RRF). Score = cosine(query, chunk), the same meaning as
        # LocalHybridStore, so min_score in agent.yaml works for both. Needs the vector field
        # retrievable (top-k vectors only); older indexes without it fall back to the RRF score.
        def cosine(d: dict) -> float:
            if not (v := d.get("vector")):
                return d["@search.score"]
            v = np.array(v, dtype=np.float32)
            return float(qv @ (v / np.linalg.norm(v)))

        return [
            Doc(
                id=d["id"],
                text=d["text"],
                score=round(cosine(d), 4),
                title=d.get("title", ""),
                page=d.get("page"),
                uri=d.get("uri", ""),
                metadata=d.get("metadata") or {},
            )
            for d in r.json()["value"]
        ]

    def _schema(self, meta_keys: list[str]) -> dict:
        # metadata only when chunks carry some: an empty complex field is invalid, and unused
        # fields stay out of the schema
        metadata = (
            [
                {
                    "name": "metadata",
                    "type": "Edm.ComplexType",
                    "fields": [
                        {"name": m, "type": "Edm.String", "filterable": True} for m in meta_keys
                    ],
                }
            ]
            if meta_keys
            else []
        )
        return {
            "name": self.index,
            "fields": [
                {"name": "id", "type": "Edm.String", "key": True, "filterable": True},
                {
                    "name": "text",
                    "type": "Edm.String",
                    "searchable": True,
                    "analyzer": "ko.microsoft",
                },
                {"name": "title", "type": "Edm.String", "searchable": True},
                {"name": "page", "type": "Edm.Int32", "filterable": True},
                {"name": "uri", "type": "Edm.String"},
                *metadata,
                {
                    "name": "vector",
                    "type": "Collection(Edm.Single)",
                    "searchable": True,
                    "retrievable": True,  # top-k vectors come back for the cosine score
                    "dimensions": self.embedder.dimension,
                    "vectorSearchProfile": "default",
                },
            ],
            "vectorSearch": {
                "algorithms": [{"name": "hnsw", "kind": "hnsw"}],
                "profiles": [{"name": "default", "algorithm": "hnsw"}],
            },
            "semantic": {
                "configurations": [
                    {
                        "name": "default",
                        "prioritizedFields": {
                            "titleField": {"fieldName": "title"},
                            "prioritizedContentFields": [{"fieldName": "text"}],
                        },
                    }
                ]
            },
        }

    async def upsert(self, chunks: list[dict], vectors: list[list[float]]) -> int:
        meta_keys = sorted({k for c in chunks for k in c.get("metadata", {})})
        async with make_http_client(headers=await self._headers(), timeout=120) as c:
            # Create once. An existing index keeps its schema (fields cannot be removed; a new
            # schema means a new index name). 409: a parallel indexer activity created it first.
            url = f"{self.endpoint}/indexes/{self.index}?api-version={self.API}"
            got = await c.get(url)
            if got.status_code == 404:
                r = await c.put(url, json=self._schema(meta_keys))
                if r.status_code != 409:
                    _check(r)
            else:
                # older indexes made the vector non-retrievable; flipping it needs no reindex
                current = {k: v for k, v in got.json().items() if k != "@odata.context"}
                vec = next(f for f in current["fields"] if f["name"] == "vector")
                if not vec.get("retrievable"):
                    vec["retrievable"] = True
                    _check(
                        await c.put(url, json=current, headers={"If-Match": current["@odata.etag"]})
                    )
            docs = [
                {
                    "@search.action": "mergeOrUpload",
                    **{k: v for k, v in ch.items() if k != "metadata"},
                    **(
                        {"metadata": {k: str(x) for k, x in ch["metadata"].items()}}
                        if ch.get("metadata")
                        else {}
                    ),
                    "vector": v,
                }
                for ch, v in zip(chunks, vectors)
            ]
            for i in range(0, len(docs), 500):
                r = await c.post(
                    f"{self.endpoint}/indexes/{self.index}/docs/index?api-version={self.API}",
                    json={"value": docs[i : i + 500]},
                )
                _check(r)
        return len(chunks)


def _check(r) -> None:
    """raise_for_status, but keep the service's error message (Azure explains the 400 in the body)."""
    if r.is_error:
        raise RuntimeError(
            f"{r.request.method} {r.request.url.path} -> {r.status_code}: {r.text[:500]}"
        )


STORES = {"local": LocalHybridStore, "azure_ai_search": AzureAISearchStore}


def build_store(cfg: dict, embedder):
    cfg = {k: v for k, v in cfg.items() if k not in ("top_k", "min_score", "description", "name")}
    return STORES[cfg.pop("store")](embedder=embedder, **cfg)
