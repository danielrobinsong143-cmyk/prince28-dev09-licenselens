"""Cut a document's pages into chunks: the pieces that get embedded, searched and cited.

Two strategies with the same output, so they can be compared on the same documents:

fixed       windows of N tokens with an overlap, cut wherever the count says
structure   follow the document: one section at a time; blocks are packed up to N tokens;
            a table or a code block is never cut in the middle (unless it is huge)

Sizes are in tokens, estimated as characters / 4 (the same rule as Day 6 and Day 8).
"""

import bisect
import hashlib
import re
from dataclasses import dataclass, field
from itertools import groupby

from licenselens.ingest.parse import FENCE, HEADING, heading_title

CHARS = 4
PARENT_TOKENS = 1200
MIN_TOKENS = 40
BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
Pages = list[tuple[int, str, list[str]]]


def tokens(text: str) -> int:
    return max(1, len(text) // CHARS)


@dataclass
class Block:
    """One unit of a page that belongs together: a paragraph, a table, a list, a code block."""

    kind: str
    text: str
    page_no: int
    headings: list[str]


@dataclass
class Piece:
    """A chunk before it is stored. `parent` is the ordinal of its parent piece, if any."""

    ordinal: int
    kind: str
    text: str
    page_no: int
    page_end: int
    headings: list[str] = field(default_factory=list)
    parent: int | None = None

    @property
    def tokens(self) -> int:
        return tokens(self.text)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- strategy 1: fixed windows


def heading_marks(pages: Pages) -> tuple[str, list[int], list[int], list[list[str]]]:
    """Join the pages into one text and remember where each page and each section starts."""
    parts, page_starts, marks, paths = [], [], [0], [list(pages[0][2]) if pages else []]
    offset, in_code = 0, False
    for _, text, start_path in pages:
        page_starts.append(offset)
        path = list(start_path)
        for line in text.splitlines(keepends=True):
            if FENCE.match(line):
                in_code = not in_code
            elif not in_code and (match := HEADING.match(line.rstrip("\n"))):
                path = path[: len(match[1]) - 1] + [heading_title(match[2])]
                marks.append(offset)
                paths.append(list(path))
            offset += len(line)
        parts.append(text)
        offset += 2
    return "\n\n".join(parts), page_starts, marks, paths


def chunk_fixed(pages: Pages, max_tokens: int = 400, overlap: int = 60) -> list[Piece]:
    """Every chunk has max_tokens (the last one less) and repeats `overlap` tokens of the last."""
    if overlap >= max_tokens:
        raise ValueError("overlap must be smaller than the chunk size")
    text, page_starts, marks, paths = heading_marks(pages)
    numbers = [page_no for page_no, _, _ in pages]
    size, step = max_tokens * CHARS, (max_tokens - overlap) * CHARS
    pieces, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            space = text.rfind(" ", start + size * 3 // 4, end)
            end = space if space > 0 else end
        body = text[start:end].strip()
        if body:
            first = numbers[bisect.bisect_right(page_starts, start) - 1]
            last = numbers[bisect.bisect_right(page_starts, max(start, end - 1)) - 1]
            path = paths[bisect.bisect_right(marks, start) - 1]
            pieces.append(Piece(len(pieces), "text", body, first, last, list(path)))
        if end >= len(text):
            break
        start = max(start + 1, end - (size - step))
        space = text.find(" ", start, start + 40)
        start = space + 1 if 0 < space < end else start
    return pieces


# ------------------------------------------------------------ strategy 2: follow the structure


def split_blocks(text: str, in_code: bool = False) -> tuple[list[tuple[str, str]], bool]:
    """One page -> (kind, text) pieces: heading, code, table, list or text."""
    out: list[tuple[str, str]] = []
    kind, lines = "code" if in_code else "", []

    def flush() -> None:
        nonlocal kind, lines
        if lines and "\n".join(lines).strip():
            out.append((kind, "\n".join(lines).strip("\n")))
        kind, lines = "", []

    for line in text.splitlines():
        if kind == "code":
            lines.append(line)
            if FENCE.match(line) and len(lines) > 1:
                flush()
        elif FENCE.match(line):
            flush()
            kind, lines = "code", [line]
        elif HEADING.match(line):
            flush()
            out.append(("heading", line.strip()))
        elif not line.strip():
            flush()
        else:
            is_table = line.lstrip().startswith("|")
            new = "table" if is_table else "list" if BULLET.match(line) else "text"
            if kind == "list" and new == "text":
                new = "list"
            if kind and new != kind:
                flush()
            kind = new
            lines.append(line)
    still_in_code = kind == "code"
    flush()
    return out, still_in_code


def to_blocks(pages: Pages) -> list[Block]:
    """All pages -> blocks that know their page and their section path."""
    blocks, in_code = [], False
    for page_no, text, start_path in pages:
        path, waiting = list(start_path), []
        pieces, in_code = split_blocks(text, in_code)
        for kind, piece in pieces:
            if kind == "heading":
                match = HEADING.match(piece)
                path = path[: len(match[1]) - 1] + [heading_title(match[2])]
                waiting.append(piece)
                continue
            body = "\n\n".join([*waiting, piece])
            blocks.append(Block(kind, body, page_no, list(path)))
            waiting = []
    return blocks


def split_long(text: str, max_tokens: int) -> list[str]:
    """A paragraph that is too long: pack whole sentences, and cut a giant sentence by words."""
    limit, parts, current = max_tokens * CHARS, [], ""
    for sentence in SENTENCE_END.split(text):
        while len(sentence) > limit:
            cut = sentence.rfind(" ", limit // 2, limit)
            cut = cut if cut > 0 else limit
            if current:
                parts.append(current)
                current = ""
            parts.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > limit:
            parts.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    return parts + ([current] if current else [])


def split_rows(block: Block, max_tokens: int) -> list[str]:
    """A long list, or a huge table or code block: cut between lines; a table keeps its header."""
    lines = block.text.split("\n")
    is_table = block.kind == "table" and len(lines) > 2
    head = lines[:2] if is_table else []
    rows = lines[2:] if head else lines
    parts, current = [], list(head)
    for row in rows:
        if len(current) > len(head) and tokens("\n".join([*current, row])) > max_tokens:
            parts.append("\n".join(current))
            current = list(head)
        current.append(row)
    return parts + (["\n".join(current)] if len(current) > len(head) else [])


def section_units(blocks: list[Block], max_tokens: int) -> list[tuple[str, str, int, int]]:
    """Pack one section's blocks into (kind, text, first page, last page) units."""
    units, run = [], []

    def flush() -> None:
        if run:
            kinds = {block.kind for block in run}
            kind = kinds.pop() if len(kinds) == 1 else "text"
            units.append((kind, "\n\n".join(b.text for b in run), run[0].page_no, run[-1].page_no))
            run.clear()

    for block in blocks:
        size = tokens(block.text)
        if size > max_tokens:
            flush()
            if block.kind == "text":
                parts = split_long(block.text, max_tokens)
            elif block.kind == "list" or size > max_tokens * 3:
                parts = split_rows(block, max_tokens)
            else:
                parts = [block.text]
            units += [(block.kind, part, block.page_no, block.page_no) for part in parts]
            continue
        if run and sum(tokens(b.text) for b in run) + size > max_tokens:
            flush()
        run.append(block)
    flush()
    return merge_tiny(units, max_tokens)


def merge_tiny(units: list[tuple[str, str, int, int]], max_tokens: int) -> list[tuple]:
    """A unit under MIN_TOKENS says little alone: join it to its neighbour when that fits."""
    merged: list[tuple[str, str, int, int]] = []
    for unit in units:
        small = merged and min(tokens(unit[1]), tokens(merged[-1][1])) < MIN_TOKENS
        if small and tokens(merged[-1][1]) + tokens(unit[1]) <= max_tokens * 5 // 4:
            last = merged.pop()
            kind = last[0] if last[0] == unit[0] else "text"
            unit = (kind, f"{last[1]}\n\n{unit[1]}", last[2], unit[3])
        merged.append(unit)
    return merged


def chunk_structure(pages: Pages, max_tokens: int = 400, overlap: int = 0) -> list[Piece]:
    """Sections first, then paragraphs. `overlap` is unused: we cut at boundaries, not blindly."""
    pieces: list[Piece] = []
    for path, group in groupby(to_blocks(pages), key=lambda block: tuple(block.headings)):
        units = section_units(list(group), max_tokens)
        families, family, size = [], [], 0
        for unit in units:
            if family and size + tokens(unit[1]) > PARENT_TOKENS:
                families.append(family)
                family, size = [], 0
            family.append(unit)
            size += tokens(unit[1])
        families += [family] if family else []
        for family in families:
            parent = None
            if len(family) > 1:
                parent = len(pieces)
                text = "\n\n".join(unit[1] for unit in family)
                pieces.append(
                    Piece(parent, "parent", text, family[0][2], family[-1][3], list(path))
                )
            for kind, text, first, last in family:
                pieces.append(Piece(len(pieces), kind, text, first, last, list(path), parent))
    return pieces


STRATEGIES = {"fixed": chunk_fixed, "structure": chunk_structure}


def chunk_pages(
    pages: Pages, strategy: str = "structure", max_tokens: int = 400, overlap: int = 60
) -> list[Piece]:
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy!r}: use one of {sorted(STRATEGIES)}")
    return STRATEGIES[strategy](pages, max_tokens, overlap)
