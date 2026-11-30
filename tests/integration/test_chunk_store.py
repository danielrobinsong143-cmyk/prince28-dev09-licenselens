"""Chunks in a real Postgres: stored once, linked to parents, filterable, gone with the document."""

import pytest
from sqlalchemy import func, select

from licenselens.config import Settings
from licenselens.db.chunks import ChunkRepository, chunk_metadata
from licenselens.db.models import Chunk, Document, Page
from licenselens.db.session import make_engine, make_sessionmaker
from licenselens.ingest.chunk import chunk_pages

TEXT = "# Fees\n\n" + "\n\n".join(f"Rule {i}. " + "the fee is fixed " * 40 for i in range(5))


@pytest.fixture
async def session(database_url):
    settings = Settings(app_env="ci", database_url=database_url, _env_file=None)
    engine = make_engine(settings)
    async with make_sessionmaker(engine)() as session:
        await session.execute(Document.__table__.delete())
        await session.commit()
        yield session
    await engine.dispose()


async def a_document(session, **metadata) -> Document:
    document = Document(
        external_id="f-" + "c" * 20,
        title="Fee rules 2024",
        doc_type="text",
        sha256="c" * 64,
        metadata_={"source": "x", "pages": 1, "extract": {"prompt": "extract_v1"}, **metadata},
        pages=[Page(page_no=1, text=TEXT, headings=[])],
    )
    session.add(document)
    await session.commit()
    return document


async def test_chunks_are_stored_with_page_parent_and_a_copy_of_the_record(session):
    document = await a_document(session, year=2024, topics=["fees"])
    repo = ChunkRepository(session)
    pieces = chunk_pages(await repo.pages(document.id), "structure", 200, 0)
    stored = await repo.replace(document, "structure", pieces)
    rows = list(await session.scalars(select(Chunk).order_by(Chunk.ordinal)))
    parents = [row for row in rows if row.kind == "parent"]
    assert stored == len(rows) - len(parents) and parents
    assert all(row.page_no == 1 and row.headings == ["Fees"] for row in rows)
    assert all(row.parent_id == parents[0].id for row in rows if row.kind != "parent")
    assert rows[0].metadata_ == {
        "source": "x",
        "year": 2024,
        "topics": ["fees"],
        "doc_type": "text",
    }
    assert chunk_metadata(document) == rows[0].metadata_  # no bookkeeping keys copied


async def test_chunking_again_replaces_instead_of_adding(session):
    document = await a_document(session)
    repo = ChunkRepository(session)
    pieces = chunk_pages(await repo.pages(document.id), "fixed", 100, 20)
    first = await repo.replace(document, "fixed", pieces)
    second = await repo.replace(document, "fixed", pieces)
    total = await session.scalar(select(func.count()).select_from(Chunk))
    assert first == second == total
    assert await repo.exists(document.id, "fixed") and not await repo.exists(
        document.id, "structure"
    )
    assert await repo.todo("fixed") == [] and len(await repo.todo("structure")) == 1


async def test_a_metadata_filter_finds_chunks_without_a_join(session):
    document = await a_document(session, year=2024)
    repo = ChunkRepository(session)
    await repo.replace(document, "fixed", chunk_pages(await repo.pages(document.id), "fixed"))
    hit = await session.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.metadata_.contains({"year": 2024}))
    )
    miss = await session.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.metadata_.contains({"year": 1999}))
    )
    assert hit > 0 and miss == 0


async def test_stats_count_what_is_there_and_deleting_a_document_removes_its_chunks(session):
    document = await a_document(session)
    repo = ChunkRepository(session)
    await repo.replace(document, "fixed", chunk_pages(await repo.pages(document.id), "fixed", 100))
    stats = await repo.stats("fixed", 100)
    assert stats["documents"] == 1 and stats["chunks"] == sum(stats["histogram"])
    assert stats["biggest"] == "Fee rules 2024 (100%)"
    assert stats["over"] == 0 and stats["max"] <= 100 and stats["parents"] == 0
    assert len(await repo.sample("fixed", 3, seed=1)) == 3
    await session.delete(document)
    await session.commit()
    assert await session.scalar(select(func.count()).select_from(Chunk)) == 0
