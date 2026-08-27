"""Summarize documents and chunks stored in Qdrant."""

from collections import defaultdict
from dataclasses import dataclass
from typing import TypedDict
from urllib.parse import urlparse


class SourceCount(TypedDict):
    domain: str
    documents: int
    chunks: int


@dataclass
class _DomainCounts:
    urls: set[str]
    chunks: int = 0


def get_source_counts(client, collection: str, limit: int = 1000) -> list[SourceCount]:
    """Return indexed source/domain counts, ordered by descending chunk count."""
    domains: dict[str, _DomainCounts] = defaultdict(lambda: _DomainCounts(set()))

    offset = None
    while True:
        try:
            points, offset = client.scroll(
                collection,
                limit=limit,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
        except Exception as exc:
            if getattr(exc, "status_code", None) == 404:
                return []
            raise

        if not points:
            break
        for point in points:
            payload = point.payload or {}
            url = payload.get("url") or payload.get("source_url") or ""
            domain = urlparse(url).netloc or payload.get("source") or "unknown"
            domains[domain].urls.add(url)
            domains[domain].chunks += 1
        if offset is None:
            break

    return [
        {
            "domain": domain,
            "documents": len(data.urls),
            "chunks": data.chunks,
        }
        for domain, data in sorted(domains.items(), key=lambda item: (-item[1].chunks, item[0]))
    ]
