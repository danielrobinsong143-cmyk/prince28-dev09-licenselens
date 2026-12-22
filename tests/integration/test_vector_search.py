"""pgvector in a real Postgres: index the vectors, find the nearest, filter, forget."""

import pytest
from sqlalchemy import func, select

from licenselens.config import Settings
from licenselens.db.chunks import ChunkRepository
from licenselens.db.models import Chunk, Document, EmbeddingCache, Page
from licenselens.db.session import make_engine, make_sessionmaker
from licenselens.ingest.chunk import Piece
from licenselens.ingest.embed import FakeEmbedder, embed_chunks
from licenselens.retrieval.vector import (
    clear_embeddings,
    index_embeddings,
    vector_search,
)

TEXTS = {
    "a": [
        "Path parameters are declared in the path with curly braces.",
        "Bake bread at home.",
    ],
    "b": ["Query parameters are function parameters that are not part of the path."],
}


@pytest.fixture
async def world(database_url):
    settings = Settings(
        app_env="ci",
        database_url=database_url,
        _env_file=None,
    )
    engine = make_engine(settings)
    fake = FakeEmbedder(dims=768)

    async with make_sessionmaker(engine)() as session:
        for table in (Document, EmbeddingCache):
            await session.execute(table.__table__.delete())
        await session.commit()

        for key, texts in TEXTS.items():
            document = Document(
                external_id=f"f-{key * 20}",
                title=f"Doc {key}",
                doc_type="text",
                sha256=key * 64,
                metadata_={
                    "year": 2024 if key == "a" else 2020,
                    "path": f"data/raw/{key}.md",
                },
                pages=[
                    Page(
                        page_no=1,
                        text="\n\n".join(texts),
                        headings=[],
                    )
                ],
            )
            session.add(document)
            await session.commit()

            pieces = [Piece(0, "parent", "\n\n".join(texts), 1, 1)]
            pieces += [Piece(i + 1, "text", text, 1, 1, parent=0) for i, text in enumerate(texts)]

            await ChunkRepository(session).replace(
                document,
                "structure",
                pieces,
            )

        await embed_chunks(session, fake, "structure")
        yield session, fake

    await engine.dispose()


async def ask(session, fake, question: str, **options):
    vector = (await fake.embed([question], query=True))[0]
    return await vector_search(
        session,
        vector,
        strategy="structure",
        **options,
    )


async def test_vectors_are_copied_once_and_parents_stay_out_of_the_index(world):
    session, fake = world

    assert await ask(session, fake, "path parameters") == []

    assert await index_embeddings(session, fake.model, fake.dims, "structure") == 3

    assert await index_embeddings(session, fake.model, fake.dims, "structure") == 0

    indexed = select(func.count()).select_from(Chunk).where(Chunk.embedding.is_not(None))
    assert await session.scalar(indexed) == 3


async def test_the_nearest_chunk_comes_first_with_its_document_and_page(world):
    session, fake = world

    await index_embeddings(session, fake.model, fake.dims, "structure")

    hits = await ask(
        session,
        fake,
        "how are path parameters declared",
        k=3,
    )

    assert [hit.document for hit in hits[:2]] == ["Doc a", "Doc b"]
    assert hits[0].score > hits[1].score > hits[2].score and "curly braces" in hits[0].text

    assert (
        hits[0].page_no,
        hits[0].kind,
        hits[0].path,
    ) == (1, "text", "data/raw/a.md")

    assert hits[0].parent_id is not None

    same = await ask(session, fake, TEXTS["b"][0], k=1)
    assert same[0].score == pytest.approx(1.0, abs=1e-4)


async def test_a_filter_keeps_only_matching_chunks_and_ef_search_is_accepted(world):
    session, fake = world

    await index_embeddings(session, fake.model, fake.dims, "structure")

    hits = await ask(
        session,
        fake,
        "path parameters",
        k=5,
        filters={"year": "2020"},
        ef_search=80,
    )

    assert [hit.document for hit in hits] == ["Doc b"]

    assert (
        await ask(
            session,
            fake,
            "path parameters",
            filters={"year": "1999"},
        )
        == []
    )


async def test_one_document_can_be_indexed_alone_and_everything_can_be_cleared(world):
    session, fake = world

    first = await session.scalar(select(Document.id).order_by(Document.id))

    assert (
        await index_embeddings(
            session,
            fake.model,
            fake.dims,
            "structure",
            first,
        )
        == 2
    )

    assert {hit.document for hit in await ask(session, fake, "parameters")} == {"Doc a"}

    assert await clear_embeddings(session) >= 2

    assert await ask(session, fake, "parameters") == []
