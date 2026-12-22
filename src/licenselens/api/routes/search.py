"""GET /v1/search: the chunks closest to a question. No model writes anything here."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request

from licenselens.api.deps import RetrieverDep
from licenselens.db.repository import FILTER_KEY
from licenselens.ingest.embed import EmbeddingError

router = APIRouter(tags=["search"])

RESERVED = {"q", "k"}


def read_filters(request: Request, reserved: set[str] = RESERVED) -> dict[str, str]:
    """Any other query parameter filters on a metadata field, as in /v1/documents."""
    filters = {key: value for key, value in request.query_params.items() if key not in reserved}
    bad = [key for key in filters if not FILTER_KEY.match(key)]
    if bad:
        raise HTTPException(status_code=400, detail=f"Invalid filter name: {bad[0]}")
    return filters


@router.get("/search")
async def search(
    request: Request,
    retriever: RetrieverDep,
    q: Annotated[str, Query(min_length=2, max_length=500)],
    k: Annotated[int, Query(ge=1, le=20)] = 5,
):
    filters = read_filters(request)

    try:
        hits = await retriever.search(q, k=k, filters=filters)
    except EmbeddingError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"The embedding model failed: {exc}",
        ) from exc

    return {
        "query": q,
        "filters": filters,
        "count": len(hits),
        "results": [hit.public() for hit in hits],
    }
