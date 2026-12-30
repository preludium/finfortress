import os

from fastapi import APIRouter, Request
from qdrant_client import QdrantClient

from ingest.utils.source_counts import get_source_counts

router = APIRouter()
QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "polish_finance")


@router.get("/sources")
def sources(request: Request):
    if getattr(request.app.state, "synthetic_demo", False):
        return []
    qdrant_kwargs = {"url": QDRANT_URL}
    if api_key := os.getenv("QDRANT_API_KEY"):
        qdrant_kwargs["api_key"] = api_key
    client = QdrantClient(**qdrant_kwargs)
    return get_source_counts(client, QDRANT_COLLECTION)
