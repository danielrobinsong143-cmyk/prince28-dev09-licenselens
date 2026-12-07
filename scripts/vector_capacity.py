"""How much memory will your vectors need at full size? Measured, then multiplied.

  uv run python scripts/vector_capacity.py --full-pages 3000
  uv run python scripts/vector_capacity.py --full-files 500

It counts your real chunks per page (or per file), scales that to your full corpus target,
and writes the block between the vectors markers in docs/CAPACITY.md.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import func, select

from licenselens.config import get_settings
from licenselens.db.models import Chunk, Page
from licenselens.db.session import make_engine, make_sessionmaker

START, END = "<!-- vectors:start -->", "<!-- vectors:end -->"
USD_PER_MILLION_TOKENS = 0.15  # gemini-embedding-001, list price read on 22 Nov 2026


def megabytes(chunks: float, dims: int) -> float:
    """4 bytes per number. The index on top needs about as much again (measured on Day 13)."""
    return chunks * dims * 4 / 1e6


async def measure(session, strategy: str) -> dict:
    kept = (Chunk.strategy == strategy, Chunk.kind != "parent")
    chunks = await session.scalar(select(func.count()).select_from(Chunk).where(*kept)) or 0
    tokens = await session.scalar(select(func.sum(Chunk.tokens)).where(*kept)) or 0
    files = await session.scalar(select(func.count(func.distinct(Chunk.document_id))).where(*kept))
    chunked = select(Chunk.document_id).where(*kept)
    pages = await session.scalar(
        select(func.count()).select_from(Page).where(Page.document_id.in_(chunked))
    )
    return {"chunks": chunks, "tokens": tokens, "files": files or 0, "pages": pages or 0}


def block(now: dict, unit: str, full: int, dims: int, usd_inr: float) -> str:
    per_unit = now["chunks"] / max(1, now[unit])
    chunks = per_unit * full
    tokens = now["tokens"] / max(1, now["chunks"]) * chunks
    rupees = tokens / 1e6 * USD_PER_MILLION_TOKENS * usd_inr
    lines = [
        f"Measured today: {now['chunks']:,} chunks from {now[unit]:,} {unit} "
        f"= {per_unit:.1f} chunks per {unit[:-1]}, {now['tokens']:,} tokens.",
        "",
        f"| | Today | Full target ({full:,} {unit}) |",
        "|---|---|---|",
        f"| Chunks | {now['chunks']:,} | {chunks:,.0f} |",
        f"| Vectors at {dims} numbers | {megabytes(now['chunks'], dims):.1f} MB "
        f"| {megabytes(chunks, dims):.1f} MB |",
        f"| The same at 3072 numbers | {megabytes(now['chunks'], 3072):.1f} MB "
        f"| {megabytes(chunks, 3072):.1f} MB |",
        f"| The same at 256 numbers | {megabytes(now['chunks'], 256):.1f} MB "
        f"| {megabytes(chunks, 256):.1f} MB |",
        f"| Embedding everything once, list price | Rs {now['tokens'] / 1e6 * 0.15 * usd_inr:.2f} "
        f"| Rs {rupees:.2f} |",
        "",
        "Rule: memory = chunks x numbers per vector x 4 bytes. Allow the same again for the index.",
        f"For 1,000,000 chunks at {dims} numbers: {megabytes(1e6, dims) / 1000:.1f} GB of vectors.",
    ]
    return "\n".join(lines)


def write(path: Path, text_block: str) -> None:
    text = path.read_text(encoding="utf-8") if path.exists() else "# Capacity\n"
    body = f"{START}\n{text_block}\n{END}"
    if START in text and END in text:
        text = text[: text.index(START)] + body + text[text.index(END) + len(END) :]
    else:
        text = text.rstrip("\n") + f"\n\n## Vectors (Day 12)\n\n{body}\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    unit, full = ("pages", args.full_pages) if args.full_pages else ("files", args.full_files)
    engine = make_engine(settings)
    try:
        async with make_sessionmaker(engine)() as session:
            now = await measure(session, settings.chunk_strategy)
    finally:
        await engine.dispose()
    if not now["chunks"]:
        print("No chunks yet. Run: uv run python scripts/chunk_corpus.py", file=sys.stderr)
        return 1
    text_block = block(now, unit, full, settings.embed_dims, settings.usd_inr)
    print(text_block)
    write(Path(args.out), text_block)
    print(f"\nWritten to {args.out} between the vectors markers.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--full-pages", type=int, help="pages in your full corpus target")
    group.add_argument("--full-files", type=int, help="files in your full corpus target")
    parser.add_argument("--out", default="docs/CAPACITY.md")
    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
