"""Small builders shared by the unit tests (imported, so they work wherever conftest.py is)."""

from licenselens.retrieval.vector import Hit


def hit(n: int, text: str, **changes) -> Hit:
    """A search result for chunk n, on page n of 'Guide n'. Change any field by keyword."""
    base = {
        "chunk_id": n,
        "document_id": n,
        "document": f"Guide {n}",
        "url": f"https://x.test/guide-{n}",
        "page_no": n,
        "page_end": n,
        "headings": ["Guide", f"Part {n}"],
        "kind": "text",
        "text": text,
        "score": round(0.9 - n / 10, 2),
        "metadata": {"year": 2024},
    }
    return Hit(**(base | changes))
