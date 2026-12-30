from __future__ import annotations

import hashlib
import json


def chunk_hash(url: str, revision: str, chunk_index: int, page_content: str) -> str:
    """Versioned SHA-256 identity for a URL revision, chunk index, and content prefix."""
    raw = json.dumps(
        ("revision-v1", url, revision, chunk_index, page_content[:100]),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return "revision-v1:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def legacy_chunk_hash(url: str, chunk_index: int, page_content: str) -> str:
    """Original pre-revision hash used by existing Qdrant payloads."""
    raw = url + str(chunk_index) + page_content[:100]
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
