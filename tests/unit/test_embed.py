"""The embedding client against a fake HTTP server: batches, retries, sizes. No network."""

import json
import math

import httpx
import pytest

from licenselens.config import Settings
from licenselens.ingest.embed import (
    ApiEmbedder,
    EmbeddingError,
    FakeEmbedder,
    TokenPace,
    build_embedder,
    cosine,
    fit,
)
from licenselens.retrieval.evalset import Case, first_hit, load_cases, matches, summarise


def server(handler):
    seen = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        return handler(body, len(seen))

    client = httpx.AsyncClient(transport=httpx.MockTransport(wrapped), base_url="https://e.test")
    return client, seen


def vectors(body, length=8):
    """One vector per input, sent back in reverse order: the client must sort by index."""
    data = [
        {"index": i, "embedding": [float(len(text))] + [1.0] * (length - 1)}
        for i, text in enumerate(body["input"])
    ]
    return httpx.Response(200, json={"data": data[::-1]})


async def no_sleep(seconds: float) -> None:
    pass


def test_fit_keeps_the_first_numbers_and_restores_length_one():
    short = fit([3.0, 4.0, 100.0, 100.0], 2)
    assert short == [0.6, 0.8] and math.isclose(cosine(short, short), 1.0)
    with pytest.raises(EmbeddingError, match="EMBED_DIMS wants 8"):
        fit([1.0, 2.0], 8)


async def test_texts_are_sent_in_batches_and_come_back_in_order():
    client, seen = server(lambda body, n: vectors(body))
    embedder = ApiEmbedder("", "k", "m-1", 4, batch=2, client=client)
    out = await embedder.embed(["a", "bb", "ccc", "dddd", "eeeee"])
    assert [len(body["input"]) for body in seen] == [2, 2, 1]
    assert all(body["dimensions"] == 4 and body["model"] == "m-1" for body in seen)
    assert len(out) == 5 and all(len(v) == 4 for v in out)  # 8 numbers came back, 4 are kept
    assert [v[0] for v in out] == sorted(v[0] for v in out)  # longer text, bigger first number


async def test_a_429_is_retried_after_the_wait_it_asks_for_and_a_401_is_not():
    waits = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    def busy_once(body, n):
        if n == 1:
            return httpx.Response(429, headers={"retry-after": "7"}, text="slow down")
        return vectors(body)

    client, seen = server(busy_once)
    embedder = ApiEmbedder("", "k", "m", 4, client=client, sleep=sleep)
    assert len(await embedder.embed(["a"])) == 1 and waits == [7.0] and embedder.requests == 2

    client, seen = server(lambda body, n: httpx.Response(401, text="bad key"))
    with pytest.raises(EmbeddingError) as error:
        await ApiEmbedder("", "k", "m", 4, client=client, sleep=sleep).embed(["a"])
    assert error.value.status == 401 and len(seen) == 1


async def test_an_endpoint_that_takes_one_text_at_a_time_is_handled():
    def one_only(body, n):
        if len(body["input"]) > 1:
            return httpx.Response(400, text="only one input")
        return vectors(body)

    client, seen = server(one_only)
    embedder = ApiEmbedder("", "k", "m", 4, batch=3, client=client, sleep=no_sleep)
    assert len(await embedder.embed(["a", "b", "c"])) == 3 and embedder.batch == 1

    def first_only(body, n):  # answers 200 but with one vector, whatever was asked
        return vectors({"input": body["input"][:1]})

    client, seen = server(first_only)
    embedder = ApiEmbedder("", "k", "m", 4, batch=3, client=client)
    assert len(await embedder.embed(["a", "b", "c"])) == 3 and len(seen) == 4


async def test_a_model_that_wants_a_task_prefix_gets_it():
    client, seen = server(lambda body, n: vectors(body))
    embedder = ApiEmbedder("", "k", "gemini-embedding-2", 4, client=client)
    await embedder.embed(["Path parameters are declared in the path."])
    await embedder.embed(["how to declare a path parameter"], query=True)
    assert seen[0]["input"] == ["title: none | text: Path parameters are declared in the path."]
    assert seen[1]["input"] == ["task: search result | query: how to declare a path parameter"]


async def test_the_fake_embedder_puts_similar_texts_close():
    fake = FakeEmbedder()
    q, near, far = await fake.embed(
        ["declare a path parameter", "a path parameter is declared so", "bake bread at home"]
    )
    assert cosine(q, near) > 0.5 > cosine(q, far)
    assert fake.calls == 1 and len(q) == 64


async def test_token_pace_spreads_batches_over_the_minute():
    waits, now = [], [0.0]

    async def sleep(seconds: float) -> None:
        waits.append(round(seconds, 1))
        now[0] += seconds

    pace = TokenPace(6000, clock=lambda: now[0], sleep=sleep)  # 100 tokens a second
    await pace.wait(500)  # the first batch goes at once
    await pace.wait(500)  # the second one 5 s later
    await pace.wait(100)
    assert waits == [5.0, 5.0]


def test_without_a_key_there_is_no_embedder():
    settings = Settings(app_env="ci", database_url="postgresql://x/y", _env_file=None)
    assert build_embedder(settings) is None
    keyed = settings.model_copy(update={"gemini_api_key": "k"})
    made = build_embedder(keyed, "gemini-embedding-2", 256)
    assert (made.model, made.dims, made.batch) == ("gemini-embedding-2", 256, 16)


def test_the_question_set_is_read_line_by_line(tmp_path):
    path = tmp_path / "set.jsonl"
    path.write_text(
        '{"q": "How do I declare a path parameter?", "expect": [{"doc": "path-params"}]}\n\n'
        '{"q": "How fast on Render?", "expect": []}\n'
        '{"q": "TODO: write a question", "expect": []}\n',
        encoding="utf-8",
    )
    cases = load_cases(path)
    assert [case.answerable for case in cases] == [True, False]
    path.write_text('{"q": "ok"}\nnot json\n', encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        load_cases(path)


def test_a_hit_needs_the_right_document_and_the_right_page():
    row = {"document": "Path Parameters", "url": "https://x/docs/path-params.md", "path": ""}
    row |= {"page_no": 2, "page_end": 3}
    assert matches({"doc": "PATH-PARAMS"}, row) and matches({"doc": "path param", "page": 3}, row)
    assert not matches({"doc": "path-params", "page": 4}, row)
    assert not matches({"doc": "query"}, row) and not matches({}, row)
    case = Case("q", [{"doc": "query-params"}, {"doc": "path-params", "page": 2}])
    other = row | {"document": "Body", "url": "https://x/docs/body.md"}
    assert first_hit(case, [other, other, row]) == 3 and first_hit(case, [other]) is None


def test_hit_rate_and_mrr():
    assert summarise([1, 2, None, 6], k=5) == {"hit": 0.5, "mrr": round((1 + 0.5 + 1 / 6) / 4, 3)}
    assert summarise([]) == {"hit": 0.0, "mrr": 0.0}
