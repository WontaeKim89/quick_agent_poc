"""Embedding. Port: embed_documents(texts) / embed_query(text), model_id, dimension.

Query vs passage is chosen by *model name alias* (e.g. wt-e5-query / wt-e5-passage), not by an
extra body field: gateways in between may drop unknown fields, but always keep `model`.
"""

from __future__ import annotations

from typing import Protocol

from wl.obs.trace import make_http_client


class Embedder(Protocol):
    model_id: str
    dimension: int

    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    async def embed_query(self, text: str) -> list[float]: ...


class OpenAICompatEmbedder:
    """Any /v1/embeddings server: the bundled wt-e5 server, vLLM, Azure OpenAI v1, LiteLLM."""

    def __init__(
        self,
        base_url: str,
        model_id: str,
        dimension: int,
        query_model: str,
        passage_model: str,
        api_key: str = "",
        batch_size: int = 64,
        timeout: float = 30,
    ):
        self.base_url, self.model_id, self.dimension = base_url.rstrip("/"), model_id, dimension
        self.query_model, self.passage_model = query_model, passage_model
        self.batch_size = batch_size
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._timeout = timeout

    async def _embed(self, model: str, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        async with make_http_client(timeout=self._timeout, headers=self._headers) as c:
            for i in range(0, len(texts), self.batch_size):
                r = await c.post(
                    f"{self.base_url}/embeddings",
                    json={"model": model, "input": texts[i : i + self.batch_size]},
                )
                r.raise_for_status()
                out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
        return out

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(self.passage_model, texts)

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed(self.query_model, [text]))[0]


PROVIDERS = {"openai_compat": OpenAICompatEmbedder}


def build_embedder(cfg: dict) -> Embedder:
    cfg = dict(cfg)
    return PROVIDERS[cfg.pop("provider")](**cfg)
