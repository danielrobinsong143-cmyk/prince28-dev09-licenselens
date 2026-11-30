"""Chunking is pure Python: no database, no model. So every rule gets a fast test."""

import pytest

from licenselens.ingest.chunk import (
    chunk_fixed,
    chunk_pages,
    chunk_structure,
    split_blocks,
    to_blocks,
)

WORDS = " ".join(f"word{i}" for i in range(400))  # about 2,900 characters, one long paragraph
GUIDE = """# Guide

Intro paragraph about the guide.

## Install

Run the installer. Then restart.

| Version | Python |
|---|---|
| 0.115 | 3.8+ |
| 0.120 | 3.9+ |

## Use

- first step
- second step
  wrapped onto a second line

```python
# not a heading
print("hi")
```
"""


def children(pieces):
    return [p for p in pieces if p.kind != "parent"]


def test_fixed_chunks_respect_the_size_and_repeat_the_overlap():
    pieces = chunk_fixed([(1, WORDS, [])], max_tokens=100, overlap=20)
    assert len(pieces) > 5
    assert all(p.tokens <= 100 for p in pieces)
    first, second = pieces[0].text.split(), pieces[1].text.split()
    assert second[0] in first[-25:]  # the second chunk starts inside the first one's tail
    assert WORDS.split()[-1] == pieces[-1].text.split()[-1]  # nothing lost at the end


def test_fixed_never_cuts_a_word_in_half():
    words = set(WORDS.split())
    for piece in chunk_fixed([(1, WORDS, [])], max_tokens=50, overlap=10):
        assert set(piece.text.split()) <= words


def test_fixed_knows_the_page_and_the_section_of_every_chunk():
    pages = [(1, "# A\n\n" + WORDS, []), (2, "## B\n\n" + WORDS, ["A"])]
    pieces = chunk_fixed(pages, max_tokens=200, overlap=0)
    assert pieces[0].page_no == 1 and pieces[0].headings == ["A"]
    assert pieces[-1].page_no == 2 and pieces[-1].headings == ["A", "B"]
    crossing = [p for p in pieces if p.page_no != p.page_end]
    assert all((p.page_no, p.page_end) == (1, 2) for p in crossing)


def test_overlap_must_be_smaller_than_the_chunk():
    with pytest.raises(ValueError):
        chunk_fixed([(1, WORDS, [])], max_tokens=50, overlap=50)


def test_blocks_are_recognised_by_kind():
    kinds = [kind for kind, _ in split_blocks(GUIDE)[0]]
    assert kinds == ["heading", "text", "heading", "text", "table", "heading", "list", "code"]


def test_a_comment_in_a_code_block_is_not_a_heading():
    blocks = to_blocks([(1, GUIDE, [])])
    code = next(b for b in blocks if b.kind == "code")
    assert "# not a heading" in code.text and code.headings == ["Guide", "Use"]


def test_a_small_table_stays_whole_and_with_the_text_that_introduces_it():
    pieces = chunk_structure([(1, GUIDE, [])], max_tokens=400)
    install = next(p for p in pieces if "installer" in p.text)
    assert install.text.startswith("## Install")  # the heading stays with its section
    assert "| Version | Python |\n|---|---|\n| 0.115 | 3.8+ |\n| 0.120 | 3.9+ |" in install.text
    assert install.headings == ["Guide", "Install"]


def test_a_table_that_does_not_fit_becomes_its_own_chunk_uncut():
    rows = "\n".join(f"| item {i} | {i * 10} |" for i in range(60))  # about 225 tokens
    text = "# Prices\n\n" + "Some words. " * 30 + "\n\n| Name | Price |\n|---|---|\n" + rows
    pieces = children(chunk_structure([(1, text, [])], max_tokens=150))
    table = next(p for p in pieces if p.kind == "table")
    assert table.tokens > 150 and table.text.count("\n") == 61  # over the limit, on purpose


def test_a_wrapped_list_item_and_a_code_block_stay_in_one_piece():
    pieces = chunk_structure([(1, GUIDE, [])], max_tokens=400)
    use = next(p for p in pieces if "first step" in p.text)
    assert "wrapped onto a second line" in use.text
    assert '```python\n# not a heading\nprint("hi")\n```' in use.text


def test_a_tiny_piece_joins_its_neighbour():
    rows = "\n".join(f"| item {i} | {i * 10} |" for i in range(32))  # a bit over the limit
    text = "| Name | Price |\n|---|---|\n" + rows + "\n\nSource: the 2024 list."
    pieces = children(chunk_structure([(1, text, [])], max_tokens=150))
    assert len(pieces) == 1 and pieces[0].text.endswith("Source: the 2024 list.")


def test_a_long_paragraph_is_cut_at_sentence_ends():
    para = " ".join(f"Sentence number {i} ends here." for i in range(120))
    pieces = children(chunk_structure([(1, para, [])], max_tokens=100))
    assert len(pieces) > 5 and all(p.tokens <= 125 for p in pieces)  # 125: a tiny tail may join
    assert all(p.text.endswith(".") for p in pieces)


def test_a_huge_table_is_cut_between_rows_and_keeps_its_header():
    rows = "\n".join(f"| item {i} | {i * 10} |" for i in range(400))
    pieces = children(chunk_structure([(1, "| Name | Price |\n|---|---|\n" + rows, [])], 100))
    assert len(pieces) > 3 and all(p.kind == "table" for p in pieces)
    assert all(p.text.startswith("| Name | Price |\n|---|---|") for p in pieces)


def test_parents_hold_their_children_and_are_never_a_copy_of_one():
    text = "# Topic\n\n" + "\n\n".join(f"Paragraph {i}. " + "filler words " * 60 for i in range(6))
    pieces = chunk_structure([(1, text, [])], max_tokens=200)
    parents = {p.ordinal: p for p in pieces if p.kind == "parent"}
    assert parents
    for child in children(pieces):
        if child.parent is not None:
            assert child.text in parents[child.parent].text
    single = chunk_structure([(1, "# One\n\nJust one short paragraph.", [])], max_tokens=200)
    assert [p.kind for p in single] == ["text"] and single[0].parent is None


def test_the_same_text_always_gets_the_same_fingerprint():
    one = chunk_pages([(1, GUIDE, [])], "structure", 400, 0)
    two = chunk_pages([(1, GUIDE, [])], "structure", 400, 0)
    assert [p.sha256 for p in one] == [p.sha256 for p in two]
    assert [p.ordinal for p in one] == list(range(len(one)))


def test_an_unknown_strategy_is_an_error():
    with pytest.raises(ValueError, match="unknown strategy"):
        chunk_pages([(1, GUIDE, [])], "semantic")


def test_a_long_list_is_cut_between_items_never_inside_one():
    items = "\n".join(f"* Item {i}: fixes a thing. See PR {i}." for i in range(200))
    pieces = children(chunk_structure([(1, "# Notes\n\n" + items, [])], max_tokens=100))
    assert len(pieces) > 10 and all(p.kind == "list" for p in pieces[1:])
    assert all(
        line.startswith(("* Item", "# Notes"))
        for p in pieces
        for line in p.text.split("\n")
        if line
    )
