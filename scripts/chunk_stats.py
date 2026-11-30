"""Measure your chunks, and look at a few of them.

  uv run python scripts/chunk_stats.py                    a table for every strategy -> NOTES.md
  uv run python scripts/chunk_stats.py --spot 5           5 random chunks of your strategy
  uv run python scripts/chunk_stats.py --spot 5 --strategy fixed --seed 3

The table is written between two markers in NOTES.md, so your own words survive a re-run.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from licenselens.config import get_settings
from licenselens.db.chunks import BUCKETS, ChunkRepository
from licenselens.db.session import make_engine, make_sessionmaker
from licenselens.ingest.chunk import STRATEGIES

START, END = "<!-- chunks:start -->", "<!-- chunks:end -->"
ROWS = [
    ("Documents", "documents"),
    ("Chunks", "chunks"),
    ("Parents (bigger context)", "parents"),
    ("Tokens in all chunks", "tokens"),
    ("Smallest", "min"),
    ("10% are below", "p10"),
    ("Median", "median"),
    ("90% are below", "p90"),
    ("Largest", "max"),
    ("Tiny (under 20 tokens)", "tiny"),
    ("Over the limit", "over"),
    ("Exact duplicates", "duplicates"),
]


def table(stats: list[dict], limit: int) -> str:
    head = "| | " + " | ".join(s["strategy"] for s in stats) + " |"
    lines = [head, "|---|" + "---|" * len(stats)]
    for label, key in ROWS:
        lines.append(f"| {label} | " + " | ".join(f"{s[key]:,}" for s in stats) + " |")
    cells = " | ".join(s["biggest"].replace("|", "/") for s in stats)
    lines.append(f"| Document with most chunks | {cells} |")
    kinds = sorted({kind for s in stats for kind in s["kinds"]})
    for kind in kinds:
        cells = " | ".join(f"{s['kinds'].get(kind, 0):,}" for s in stats)
        lines.append(f"| of kind `{kind}` | {cells} |")
    lines += ["", f"Chunk limit: {limit} tokens. Histogram (tokens: chunks):", "", "```"]
    edges = [*BUCKETS, None]
    for s in stats:
        lines.append(s["strategy"])
        top = max(s["histogram"]) or 1
        for low, high, count in zip(edges, edges[1:], s["histogram"], strict=False):
            label = f"{low}-{high - 1}" if high else f"{low}+"
            lines.append(f"  {label:>9} {'#' * round(30 * count / top):<30} {count}")
    return "\n".join([*lines, "```"])


def write_notes(path: Path, block: str) -> None:
    text = path.read_text(encoding="utf-8") if path.exists() else "# Notes\n"
    body = f"{START}\n{block}\n{END}"
    if START in text and END in text:
        text = text[: text.index(START)] + body + text[text.index(END) + len(END) :]
    else:
        text = text.rstrip("\n") + f"\n\n## D11 · Chunking: two strategies\n\n{body}\n"
    path.write_text(text, encoding="utf-8")


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    limit = settings.chunk_tokens
    engine = make_engine(settings)
    try:
        async with make_sessionmaker(engine)() as session:
            repo = ChunkRepository(session)
            if args.spot:
                strategy = args.strategy or settings.chunk_strategy
                for row in await repo.sample(strategy, args.spot, args.seed):
                    path = " > ".join(row["headings"]) or "(no heading)"
                    print(
                        f"\n{'=' * 78}\nchunk {row['id']} · {row['kind']} · {row['tokens']} tokens"
                    )
                    print(f"{row['document']} · page {row['page']} · {path}\n{'-' * 78}")
                    print(row["text"][:1200])
                return 0
            stats = [await repo.stats(name, limit) for name in sorted(STRATEGIES)]
    finally:
        await engine.dispose()
    stats = [s for s in stats if s["chunks"]]
    if not stats:
        print("No chunks yet. Run: uv run python scripts/chunk_corpus.py", file=sys.stderr)
        return 1
    block = table(stats, limit)
    print(block)
    write_notes(Path(args.notes), block)
    print(f"\nWritten to {args.notes} between the chunks markers.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--spot", type=int, default=0, help="print this many random chunks")
    parser.add_argument("--strategy", choices=sorted(STRATEGIES))
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--notes", default="NOTES.md")
    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
