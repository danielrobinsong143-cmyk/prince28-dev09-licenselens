"""GET /v1/search with a fake retriever: endpoint rules, no database, no model."""

from licenselens.api.deps import get_retriever
from licenselens.config import Settings
from licenselens.ingest.embed import EmbeddingError, FakeEmbedder
from licenselens.retrieval.retriever import MAX_REMEMBERED, Retriever
from tests.unit.helpers import hit


def test_search_returns_snippets_with_page_score_and_section(client, retriever):
    r = client.get("/v1/search", params={"q": "path parameter", "k": 1})
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1 and body["query"] == "path parameter"
    first = body["results"][0]
    assert first["document"] == "Guide 1"
    assert first["page"] == 1 and first["score"] == 0.8
    assert first["headings"] == ["Guide", "Part 1"]
    assert first["snippet"].startswith("Path param")
    assert "text" not in first
    assert retriever.seen == [{"query": "path parameter", "k": 1, "filters": {}}]


def test_other_query_parameters_become_metadata_filters(client, retriever):
    r = client.get(
        "/v1/search",
        params={"q": "fees", "year": "2024", "doc_kind": "rule"},
    )
    assert r.json()["filters"] == {"year": "2024", "doc_kind": "rule"}
    assert retriever.seen[0]["filters"] == {
        "year": "2024",
        "doc_kind": "rule",
    }

    bad = client.get(
        "/v1/search",
        params={"q": "fees", "Bad-Name": "1"},
    )
    assert bad.status_code == 400
    assert "Bad-Name" in bad.json()["detail"]


def test_a_question_is_required_and_k_has_limits(client):
    assert client.get("/v1/search").status_code == 422
    assert client.get("/v1/search", params={"q": "x"}).status_code == 422
    assert client.get("/v1/search", params={"q": "fees", "k": 50}).status_code == 422


def test_without_an_embedding_key_search_says_503_and_the_rest_still_works(client):
    client.app.dependency_overrides.pop(get_retriever)
    r = client.get("/v1/search", params={"q": "path parameter"})
    assert r.status_code == 503
    assert "GEMINI_API_KEY" in r.json()["detail"]
    assert client.get("/health").status_code == 200


def test_a_failing_embedding_model_is_a_503_not_a_crash(client, retriever):
    retriever.error = EmbeddingError("HTTP 429: quota", 429)
    r = client.get("/v1/search", params={"q": "path parameter"})
    assert r.status_code == 503
    assert "429" in r.json()["detail"]


async def test_the_same_question_is_embedded_once():
    settings = Settings(
        app_env="ci",
        database_url="postgresql://x/y",
        _env_file=None,
    )
    fake, memory = FakeEmbedder(), {}
    retriever = Retriever(None, fake, settings, memory)

    one = await retriever.embed_query("How do I declare a path parameter?")
    two = await retriever.embed_query("  how do I declare a PATH parameter? ")
    assert one == two and fake.calls == 1

    for n in range(MAX_REMEMBERED + 5):
        await retriever.embed_query(f"question {n}")

    assert len(memory) == MAX_REMEMBERED


def test_a_long_chunk_is_shown_as_a_snippet():
    long = hit(
        3,
        "word " * 200,
        metadata={"path": "data/raw/x/guide.md"},
    )
    shown = long.public(snippet=50)

    assert len(shown["snippet"]) == 51
    assert shown["snippet"].endswith("…")
    assert long.row()["path"] == "data/raw/x/guide.md"
    assert "ranks" not in shown
