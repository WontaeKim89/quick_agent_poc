"""Ingestion stages: parse -> chunk -> embed -> index. Port: ingest(source) -> list[Chunk].

Each stage is a plain function with JSON-serialisable input/output, so the same code runs
in-process (`python -m wl.knowledge.ingest`) or as Durable Functions activities (indexer/),
where every stage gets its own retry and progress status.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

SEPARATORS = ["\n\n", "\n", ". ", " ", ""]


def parse(path: str) -> dict:
    """PDF -> pages. Scanned/table-heavy docs: swap for Document Intelligence prebuilt-layout."""
    import pymupdf

    p = Path(path)
    with pymupdf.open(p) as doc:
        pages = [{"page": i + 1, "text": pg.get_text("text")} for i, pg in enumerate(doc)]
    doc_id = hashlib.sha1(p.name.encode()).hexdigest()[:12]
    return {"doc_id": doc_id, "title": p.stem, "uri": p.name, "pages": pages}


def _split(text: str, size: int, seps: list[str]) -> list[str]:
    if len(text) <= size:
        return [text]
    sep, rest = seps[0], seps[1:]
    parts = text.split(sep) if sep else list(text)
    out, buf = [], ""
    for part in parts:
        cand = f"{buf}{sep}{part}" if buf else part
        if len(cand) <= size:
            buf = cand
            continue
        if buf:
            out.append(buf)
        buf = ""
        if len(part) > size:
            out += _split(part, size, rest)
        else:
            buf = part
    return out + ([buf] if buf else [])


def chunk(
    parsed: dict, size: int = 800, overlap: int = 100, metadata: dict | None = None
) -> list[dict]:
    """Recursive split per page so every chunk keeps an exact page number for citations."""
    chunks = []
    for pg in parsed["pages"]:
        pieces = _split(pg["text"].strip(), size, SEPARATORS)
        for j, piece in enumerate(pieces):
            if overlap and j:
                piece = pieces[j - 1][-overlap:] + piece
            if len(piece.strip()) < 30:
                continue
            chunks.append(
                {
                    "id": f"{parsed['doc_id']}-{pg['page']}-{j}",
                    "text": piece.strip(),
                    "title": parsed["title"],
                    "page": pg["page"],
                    "uri": parsed["uri"],
                    "metadata": dict(metadata or {}),
                }
            )
    return chunks


async def embed(chunks: list[dict], embedder) -> list[list[float]]:
    return await embedder.embed_documents([f"{c['title']}\n{c['text']}" for c in chunks])


async def index(chunks: list[dict], vectors: list[list[float]], store) -> int:
    return await store.upsert(chunks, vectors)


async def ingest_folder(
    folder: str, settings, metadata: dict | None = None, limit: int = 0, source: str | None = None
) -> int:
    from wl.embedding import build_embedder
    from wl.knowledge.stores import build_store
    from wl.obs.log import get_logger

    log = get_logger(__name__)
    embedder = build_embedder(settings.embedding)
    kcfg = next(k for k in settings.knowledge["sources"] if not source or k["name"] == source)
    store = build_store(kcfg, embedder)
    files = sorted(Path(folder).glob("*.pdf"))[: limit or None]
    total = 0
    for f in files:
        parsed = parse(str(f))
        chunks = chunk(
            parsed, kcfg.get("chunk_size", 800), kcfg.get("chunk_overlap", 100), metadata
        )
        vectors = await embed(chunks, embedder)
        total += await index(chunks, vectors, store)
        log.info("ingest.file", file=f.name, pages=len(parsed["pages"]), chunks=len(chunks))
    return total


if __name__ == "__main__":
    from wl.config import load_config
    from wl.obs.log import setup_logging

    ap = argparse.ArgumentParser(
        description="Index a folder of PDFs into the domain's knowledge store"
    )
    ap.add_argument("folder")
    ap.add_argument("--agent", default=None)
    ap.add_argument("--meta", default="{}", help="extra metadata per chunk, JSON")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--source", default=None, help="knowledge.sources[].name (default: first)")
    a = ap.parse_args()
    s = load_config(agent=a.agent)
    setup_logging({"level": "INFO", "format": "console"}, s.env, "ingest")
    print(
        asyncio.run(ingest_folder(a.folder, s, json.loads(a.meta), a.limit, a.source)),
        "chunks indexed",
    )
