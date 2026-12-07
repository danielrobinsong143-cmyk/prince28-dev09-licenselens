"""Turn text into vectors: in batches, at a polite pace, and never twice for the same text.

ApiEmbedder    any OpenAI-compatible /embeddings endpoint (Gemini by default)
LocalEmbedder  a small model on your own CPU (optional package: fastembed)
FakeEmbedder   for tests and CI: no network, no bill

The table embedding_cache holds one row per (text, model, size). Run it again and nothing is
sent: that is the "cache hit". Vectors from two models are never mixed: they are different maps.
"""

import asyncio
import hashlib
import math
import re
import time
from collections.abc import Awaitable, Callable
from typing import Protocol

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from licenselens.config import Settings
from licenselens.db.models import Chunk, EmbeddingCache

RETRYABLE = {408, 425, 429, 500, 502, 503, 504}
MAX_INPUT_CHARS = 8000  # about 2,000 tokens: the input limit of the smallest model we use
# Some models want to be told what a text is for. The words become part of the input.
TEMPLATES = {
    "gemini-embedding-2": ("title: none | text: {text}", "task: search result | query: {text}"),
}


class EmbeddingError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class Embedder(Protocol):
    model: str
    dims: int

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]: ...


def fit(vector: list[float], dims: int) -> list[float]:
    """Keep the first `dims` numbers and stretch the vector back to length 1.

    Matryoshka models pack the most important information into the first numbers, so a
    shorter vector still works. Length 1 makes cosine similarity a plain dot product.
    """
    if len(vector) < dims:
        raise EmbeddingError(f"the model returned {len(vector)} numbers, EMBED_DIMS wants {dims}")
    cut = [float(x) for x in vector[:dims]]
    norm = math.sqrt(math.sumprod(cut, cut)) or 1.0
    return [x / norm for x in cut]


def cosine(a: list[float], b: list[float]) -> float:
    """For vectors of length 1, cosine similarity is the dot product."""
    return math.sumprod(a, b)


class ApiEmbedder:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        dims: int,
        *,
        batch: int = 16,
        timeout: float = 30.0,
        max_attempts: int = 4,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.model, self.dims, self.batch = model, dims, max(1, batch)
        self.requests = 0
        self._max_attempts, self._sleep = max_attempts, sleep
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )

    def _prepare(self, text: str, query: bool) -> str:
        document, question = TEMPLATES.get(self.model, ("{text}", "{text}"))
        return (question if query else document).format(text=text[:MAX_INPUT_CHARS])

    async def _post(self, inputs: list[str]) -> list[list[float]]:
        body = {"model": self.model, "input": inputs, "dimensions": self.dims}
        for attempt in range(1, self._max_attempts + 1):
            self.requests += 1
            try:
                response = await self._client.post("/embeddings", json=body)
            except httpx.TransportError as exc:
                problem, status, wait = f"network: {type(exc).__name__}", None, 0.0
            else:
                if response.status_code == 200:
                    data = sorted(response.json()["data"], key=lambda item: item.get("index", 0))
                    return [item["embedding"] for item in data]
                status = response.status_code
                problem = f"HTTP {status}: {response.text[:200]}"
                wait = float(response.headers.get("retry-after") or 0)
            if attempt == self._max_attempts or (status and status not in RETRYABLE):
                raise EmbeddingError(problem, status)
            await self._sleep(min(30.0, wait or 2.0**attempt))  # 2, 4, 8 s, or what it asked
        raise EmbeddingError("unreachable")  # pragma: no cover

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        prepared = [self._prepare(text, query) for text in texts]
        vectors: list[list[float]] = []
        while len(vectors) < len(prepared):
            group = prepared[len(vectors) : len(vectors) + self.batch]
            try:
                found = await self._post(group)
            except EmbeddingError as error:
                if error.status == 400 and self.batch > 1:
                    self.batch = 1  # this endpoint wants one text per request: slower, same result
                    continue
                raise
            if len(found) != len(group):
                if self.batch > 1:
                    self.batch = 1
                    continue
                raise EmbeddingError(f"asked for {len(group)} vectors, got {len(found)}")
            vectors += [fit(vector, self.dims) for vector in found]
        return vectors

    async def aclose(self) -> None:
        await self._client.aclose()


class LocalEmbedder:
    """A small open model on your own CPU: no key, no quota (uv add --group local fastembed)."""

    def __init__(self, name: str, dims: int | None = None) -> None:
        from fastembed import TextEmbedding  # imported late: an optional install

        self._engine = TextEmbedding(model_name=name)
        self.model = f"local:{name}"
        self.dims = dims or len(next(iter(self._engine.embed(["size"]))))

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        run = self._engine.query_embed if query else self._engine.embed
        found = await asyncio.to_thread(lambda: [vector.tolist() for vector in run(texts)])
        return [fit(vector, self.dims) for vector in found]


class FakeEmbedder:
    """Each word is hashed into one of `dims` slots, so texts that share words are close."""

    def __init__(self, model: str = "fake-embed", dims: int = 64) -> None:
        self.model, self.dims = model, dims
        self.calls, self.texts = 0, []

    def one(self, text: str) -> list[float]:
        vector = [0.0] * self.dims
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            slot = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=4).digest())
            vector[slot % self.dims] += 1.0
        return fit(vector, self.dims) if any(vector) else [1.0] + [0.0] * (self.dims - 1)

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        self.calls += 1
        self.texts += texts
        return [self.one(text) for text in texts]


def build_embedder(
    settings: Settings, model: str | None = None, dims: int | None = None
) -> Embedder | None:
    """The embedder for a model name. None when there is no key: the caller decides what then."""
    name = model or settings.embed_model
    if name.startswith("local:"):
        return LocalEmbedder(name.removeprefix("local:"), dims)
    key = settings.embed_api_key or settings.gemini_api_key
    if not key:
        return None
    size = dims or settings.embed_dims
    return ApiEmbedder(settings.embed_base_url, key, name, size, batch=settings.embed_batch)


class TokenPace:
    """At most `per_minute` tokens a minute: providers limit tokens, not only requests."""

    def __init__(self, per_minute: float, clock=time.monotonic, sleep=asyncio.sleep) -> None:
        self._per_second, self._clock, self._sleep = per_minute / 60, clock, sleep
        self._next = 0.0

    async def wait(self, tokens: int) -> None:
        now = self._clock()
        delay = max(0.0, self._next - now)
        self._next = max(now, self._next) + tokens / self._per_second
        if delay:
            await self._sleep(delay)


async def missing(
    session: AsyncSession, embedder: Embedder, strategy: str, document_id: int | None = None
) -> list[tuple[str, str]]:
    """(sha256, text) of every chunk text this model has not seen. The same text counts once."""
    cached = select(EmbeddingCache.sha256).where(
        EmbeddingCache.model == embedder.model, EmbeddingCache.dims == embedder.dims
    )
    stmt = (
        select(Chunk.sha256, func.min(Chunk.text))
        .where(Chunk.strategy == strategy, Chunk.kind != "parent", Chunk.sha256.not_in(cached))
        .group_by(Chunk.sha256)
        .order_by(func.min(Chunk.id))
    )
    if document_id is not None:
        stmt = stmt.where(Chunk.document_id == document_id)
    return [(sha, text) for sha, text in await session.execute(stmt)]


async def embed_chunks(
    session: AsyncSession,
    embedder: Embedder,
    strategy: str,
    *,
    batch: int = 16,
    pace: TokenPace | None = None,
    limit: int = 0,
    document_id: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, int]:
    """Embed what is missing, batch by batch. Each batch is saved at once: a crash loses one."""
    todo = await missing(session, embedder, strategy, document_id)
    todo = todo[:limit] if limit else todo
    counts = {"embedded": 0, "tokens": 0, "batches": 0}
    for start in range(0, len(todo), batch):
        group = todo[start : start + batch]
        size = sum(max(1, len(text) // 4) for _, text in group)
        if pace:
            await pace.wait(size)
        vectors = await embedder.embed([text for _, text in group])
        rows = [
            {"sha256": sha, "model": embedder.model, "dims": embedder.dims, "vector": vector}
            for (sha, _), vector in zip(group, vectors, strict=True)
        ]
        await session.execute(insert(EmbeddingCache).values(rows).on_conflict_do_nothing())
        await session.commit()
        counts["embedded"] += len(group)
        counts["tokens"] += size
        counts["batches"] += 1
        if progress:
            progress(counts["embedded"], len(todo))
    return counts


async def cache_counts(session: AsyncSession, embedder: Embedder, strategy: str) -> dict[str, int]:
    """How many different chunk texts there are, and how many of them have a vector."""
    texts = await session.scalar(
        select(func.count(func.distinct(Chunk.sha256))).where(
            Chunk.strategy == strategy, Chunk.kind != "parent"
        )
    )
    todo = len(await missing(session, embedder, strategy))
    return {"texts": texts or 0, "cached": (texts or 0) - todo, "missing": todo}
