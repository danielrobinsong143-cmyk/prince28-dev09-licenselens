"""One object the API asks for chunks: it embeds the question and searches."""

from licenselens.config import Settings
from licenselens.ingest.embed import Embedder
from licenselens.retrieval.vector import Hit, vector_search

MAX_REMEMBERED = 256  # question vectors kept in memory: asking twice costs one model call


class Retriever:
    def __init__(self, session, embedder: Embedder, settings: Settings, memory: dict) -> None:
        self.session, self.embedder, self.settings = session, embedder, settings
        self._memory = memory  # lives on app.state, so it survives between requests

    async def embed_query(self, query: str) -> list[float]:
        key = (self.embedder.model, self.embedder.dims, " ".join(query.lower().split()))
        if key not in self._memory:
            if len(self._memory) >= MAX_REMEMBERED:
                self._memory.pop(next(iter(self._memory)))  # forget the oldest
            self._memory[key] = (await self.embedder.embed([query], query=True))[0]
        return self._memory[key]

    async def search(
        self, query: str, *, k: int = 5, filters: dict[str, str] | None = None
    ) -> list[Hit]:
        vector = await self.embed_query(query)
        return await vector_search(
            self.session,
            vector,
            strategy=self.settings.chunk_strategy,
            k=k,
            filters=filters,
        )
