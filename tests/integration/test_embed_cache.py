"""The embedding cache in a real Postgres: every text is embedded once per model, never twice."""

import pytest
from sqlalchemy import func, select

from licenselens.config import Settings
from licenselens.db.chunks import ChunkRepository
from licenselens.db.models import Chunk, Document, EmbeddingCache, Page
from licenselens.db.session import make_engine, make_sessionmaker
from licenselens.ingest.chunk import Piece
from licenselens.ingest.embed import FakeEmbedder, cache_counts, embed_chunks


@pytest.fixture
async def session(database_url):
    settings = Settings(app_env="ci", database_url=database_url, _env_file=None)
    engine = make_engine(settings)
    async with make_sessionmaker(engine)() as session:
        for table in (Document, EmbeddingCache):
            await session.execute(table.__table__.delete())
        await session.commit()
        yield session
    await engine.dispose()


async def chunked(session, key: str, texts: list[str]) -> Document:
    document = Document(
        external_id=f"f-{key * 20}",
        title=f"Doc {key}",
        doc_type="text",
        sha256=key * 64,
        metadata_={},
        pages=[Page(page_no=1, text="\n\n".join(texts), headings=[])],
    )
    session.add(document)
    await session.commit()
    pieces = [Piece(i, "text", text, 1, 1) for i, text in enumerate(texts)]
    await ChunkRepository(session).replace(document, "fixed", pieces)
    return document


async def cached(session) -> int:
    return await session.scalar(select(func.count()).select_from(EmbeddingCache))


async def test_every_text_is_embedded_once_and_a_second_run_sends_nothing(session):
    await chunked(session, "a", ["alpha text", "beta text", "gamma text"])
    await chunked(session, "b", ["alpha text", "delta text"])  # "alpha text" is a repeat
    fake = FakeEmbedder()
    first = await embed_chunks(session, fake, "fixed", batch=2)
    assert first == {"embedded": 4, "tokens": 8, "batches": 2} and fake.calls == 2
    assert sorted(fake.texts) == ["alpha text", "beta text", "delta text", "gamma text"]
    second = await embed_chunks(session, fake, "fixed", batch=2)
    assert second["embedded"] == 0 and fake.calls == 2  # the cache hit
    assert await cache_counts(session, fake, "fixed") == {"texts": 4, "cached": 4, "missing": 0}
    row = await session.scalar(select(EmbeddingCache).limit(1))
    assert len(row.vector) == 64 and row.model == "fake-embed"


async def test_another_model_or_size_is_another_set_of_vectors(session):
    await chunked(session, "a", ["alpha text", "beta text"])
    await embed_chunks(session, FakeEmbedder(), "fixed")
    other = FakeEmbedder(model="fake-2", dims=16)
    assert (await cache_counts(session, other, "fixed"))["missing"] == 2
    await embed_chunks(session, other, "fixed")
    assert await cached(session) == 4


async def test_a_limit_and_a_single_document_are_respected_and_parents_are_skipped(session):
    one = await chunked(session, "a", ["alpha text", "beta text", "gamma text"])
    two = await chunked(session, "b", ["delta text"])
    session.add(
        Chunk(
            document_id=two.id,
            strategy="fixed",
            ordinal=99,
            kind="parent",
            page_no=1,
            page_end=1,
            tokens=5,
            sha256="p" * 64,
            text="a parent is context, not a search target",
        )
    )
    await session.commit()
    fake = FakeEmbedder()
    assert (await embed_chunks(session, fake, "fixed", limit=2))["embedded"] == 2
    assert (await embed_chunks(session, fake, "fixed", document_id=two.id))["embedded"] == 1
    assert (await embed_chunks(session, fake, "fixed", document_id=one.id))["embedded"] == 1
    assert await cached(session) == 4 and "a parent is context" not in " ".join(fake.texts)
