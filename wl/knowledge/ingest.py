"""Ingestion stages: parse -> chunk -> embed -> index. Port: ingest(source) -> list[Chunk].

Each stage is a plain function with JSON-serialisable input/output, so the same code runs
in-process (`python -m wl.knowledge.ingest`) or as Durable Functions activities (indexer/),
where every stage gets its own retry and progress status.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import json
import re
from pathlib import Path

SEPARATORS = ["\n\n", "\n", ". ", " ", ""]


class TitleExtractor:
    """Picks a document's display title (shown as the citation name). Swap via
    `knowledge.title_extractor` in agent.yaml: an alias, or {class: pkg.mod.Cls, args: {...}}."""

    def extract(self, path: Path, pages: list[dict], meta: dict) -> str:
        return path.stem


class FirstLineTitle(TitleExtractor):
    """First meaningful line of page 1; falls back to the file stem.

    PDF metadata titles are ignored: authoring tools often leave a template's title behind,
    which would show a confidently wrong name instead of an obviously raw file name.
    """

    # Page numbers ("- 1 -", "12"), punctuation-only, or bracket-only labels ("(Annex 1)").
    NOISE = re.compile(r"^[\W\d_]*$|^[(\[<].*[)\]>]$")

    def __init__(self, min_len: int = 6, max_len: int = 120):
        self.min_len, self.max_len = min_len, max_len

    def extract(self, path: Path, pages: list[dict], meta: dict) -> str:
        buf = ""
        for ln in (pages[0]["text"] if pages else "").splitlines():
            ln = " ".join(ln.split())
            if not ln or self.NOISE.match(ln):
                continue
            buf = f"{buf} {ln}".strip()  # a too-short line joins the next one
            if len(buf) >= self.min_len:
                return buf[: self.max_len]
        return buf[: self.max_len] or path.stem


TITLE_EXTRACTORS = {"first_line": FirstLineTitle, "stem": TitleExtractor}


def title_extractor(cfg: str | dict | None = None) -> TitleExtractor:
    """None/alias -> built-in; dotted path or {class, args} -> imported class."""
    cfg = cfg or "first_line"
    if isinstance(cfg, str):
        cfg = {"class": cfg}
    name, args = cfg["class"], cfg.get("args") or {}
    if name in TITLE_EXTRACTORS:
        return TITLE_EXTRACTORS[name](**args)
    mod, _, cls = name.rpartition(".")
    return getattr(importlib.import_module(mod), cls)(**args)


def parse(path: str, titles: TitleExtractor | None = None) -> dict:
    """PDF -> pages. Scanned/table-heavy docs: swap for Document Intelligence prebuilt-layout."""
    import pymupdf

    p = Path(path)
    with pymupdf.open(p) as doc:
        pages = [{"page": i + 1, "text": pg.get_text("text")} for i, pg in enumerate(doc)]
        meta = dict(doc.metadata or {})
    doc_id = hashlib.sha1(p.name.encode()).hexdigest()[:12]
    titles = titles or FirstLineTitle()
    try:
        title = titles.extract(p, pages, meta)
    except Exception as e:  # noqa: BLE001 - a custom extractor must never fail ingestion
        from wl.obs.log import get_logger

        get_logger(__name__).warning(
            "ingest.title_failed", path=p.name, extractor=type(titles).__name__, error=repr(e)
        )
        title = p.stem
    return {"doc_id": doc_id, "title": title, "uri": p.name, "pages": pages}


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
    titles = title_extractor(settings.knowledge.get("title_extractor"))
    files = sorted(Path(folder).glob("*.pdf"))[: limit or None]
    total = 0
    for f in files:
        parsed = parse(str(f), titles)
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
