"""Measure HNSW recall and latency against exact vector search.

Usage:
    uv run python eval/index_bench.py
    uv run python eval/index_bench.py --ef 10 40 200 --queries 100
"""

import argparse
import asyncio
import random
import re
import statistics
import sys
import time
from pathlib import Path

from sqlalchemy import select, text

from licenselens.config import get_settings
from licenselens.db.models import Chunk
from licenselens.db.session import make_engine, make_sessionmaker

START, END = "<!-- index:start -->", "<!-- index:end -->"

SQL = (
    "SELECT id FROM chunks "
    "WHERE embedding IS NOT NULL AND strategy = :strategy "
    "ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k"
)


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]


async def timed(session, settings_sql: list[str], params: dict):
    async with session.begin():
        for line in settings_sql:
            await session.execute(text(line))

        started = time.perf_counter()
        ids = list(await session.scalars(text(SQL), params))
        elapsed = (time.perf_counter() - started) * 1000

        return ids, elapsed


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine = make_engine(settings)
    strategy = settings.chunk_strategy

    try:
        async with make_sessionmaker(engine)() as session:
            rows = (
                await session.execute(
                    select(Chunk.id, Chunk.embedding).where(
                        Chunk.embedding.is_not(None),
                        Chunk.strategy == strategy,
                    )
                )
            ).all()

            await session.commit()

            if len(rows) < args.k * 2:
                print(
                    f"Too few indexed chunks: {len(rows)}. "
                    "Need at least twice k. Run scripts/embed_corpus.py first."
                )
                return 1

            picks = random.Random(args.seed).sample(rows, min(args.queries, len(rows)))
            queries = [str([float(x) for x in vector]) for _, vector in picks]

            # Exact search: disable index and compare against every vector.
            exact = []
            exact_ms = []

            for q in queries:
                ids, ms = await timed(
                    session,
                    [
                        "SET LOCAL enable_indexscan = off",
                        "SET LOCAL enable_bitmapscan = off",
                    ],
                    {"q": q, "k": args.k, "strategy": strategy},
                )
                exact.append(set(ids))
                exact_ms.append(ms)

            # Approximate search using different HNSW ef_search values.
            results = []

            for ef in args.ef:
                recalls = []
                times = []

                for q, truth in zip(queries, exact, strict=True):
                    ids, ms = await timed(
                        session,
                        [f"SET LOCAL hnsw.ef_search = {int(ef)}"],
                        {"q": q, "k": args.k, "strategy": strategy},
                    )

                    recalls.append(len(truth & set(ids)) / args.k)
                    times.append(ms)

                results.append(
                    (
                        ef,
                        statistics.mean(recalls),
                        p95(times),
                        statistics.median(times),
                    )
                )

            # Show the database's actual query plan.
            async with session.begin():
                await session.execute(text(f"SET LOCAL hnsw.ef_search = {int(args.ef[0])}"))
                plan = await session.scalars(
                    text("EXPLAIN ANALYZE " + SQL),
                    {
                        "q": queries[0],
                        "k": args.k,
                        "strategy": strategy,
                    },
                )
                plan_text = re.sub(
                    r"'\\[[^\\]]*\\]'",
                    "'[...]'",
                    "\n".join(plan),
                )

    finally:
        await engine.dispose()

    lines = [
        f"{len(rows):,} vectors, {len(queries)} queries, k = {args.k}.",
        "",
        f"| Search | recall@{args.k} | p95 ms | median ms |",
        "|---|---|---|---|",
        (f"| Exact (no index) | 100% | {p95(exact_ms):.1f} | {statistics.median(exact_ms):.1f} |"),
    ]

    for ef, recall, slow, mid in results:
        lines.append(f"| HNSW, ef_search = {ef} | {recall:.0%} | {slow:.1f} | {mid:.1f} |")

    lines += [
        "",
        f"EXPLAIN ANALYZE (ef_search = {args.ef[0]}):",
        "",
        "```",
        plan_text,
        "```",
    ]

    block = "\n".join(lines)
    print(block)

    if "hnsw" not in plan_text.lower():
        print(
            "\nNote: the plan does not use the HNSW index. With few rows a full scan can be faster."
        )

    notes = Path(args.notes)
    old = notes.read_text(encoding="utf-8") if notes.exists() else "# Notes\n"

    body = f"{START}\n{block}\n{END}"

    if START in old and END in old:
        new = old[: old.index(START)] + body + old[old.index(END) + len(END) :]
    else:
        new = old.rstrip("\n") + "\n\n## D13 · The index: recall against speed\n\n" + body + "\n"

    notes.write_text(new, encoding="utf-8")
    print(f"\nWritten to {args.notes} between the index markers.")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--ef", type=int, nargs="+", default=[10, 40, 100])
    parser.add_argument("--queries", type=int, default=50)
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--seed", type=int, default=13)
    parser.add_argument("--notes", default="NOTES.md")

    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
