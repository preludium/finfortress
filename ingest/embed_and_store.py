"""
Embed chunks from data/raw/*.jsonl and upsert into Qdrant.

Pipeline per record:
  raw JSONL record → Document → chunk_documents() → hash dedup → embed → Qdrant upsert

Idempotent: chunks whose content_hash already exists in Qdrant are skipped.

Usage:
    python ingest/embed_and_store.py                          # all raw sources
    python ingest/embed_and_store.py --source inwestomat_blog # one source
    python ingest/embed_and_store.py --dry-run                # count new chunks only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from dotenv import load_dotenv
from langchain_core.documents import Document
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchValue,
    PointIdsList,
    PointStruct,
    SparseVectorParams,
    VectorParams,
)
from tqdm import tqdm

ROOT = Path(__file__).parent.parent
from ingest.utils.chunker import chunk_documents
from ingest.utils.embeddings import EMBED_DIM, E5Embeddings, VECTOR_DISTANCE
from ingest.utils.hasher import chunk_hash, legacy_chunk_hash
from ingest.utils.sparse_vectorizer import (
    SPARSE_MODIFIER,
    SPARSE_VECTOR_NAME,
    qdrant_sparse_modifier,
    text_to_sparse,
)

load_dotenv(ROOT / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

RAW_DIR = ROOT / "data" / "raw"
BATCH_SIZE = 32
LEGACY_HASH_PREFIX = "ambiguous-legacy:"

QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "polish_finance")
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY") or None


# ---------------------------------------------------------------------------
# Qdrant helpers
# ---------------------------------------------------------------------------


def _get_client() -> QdrantClient:
    kwargs = {"url": QDRANT_URL}
    if QDRANT_API_KEY:
        kwargs["api_key"] = QDRANT_API_KEY
    return QdrantClient(**kwargs)


def _ensure_collection(client: QdrantClient, name: str) -> None:
    if not client.collection_exists(name):
        client.create_collection(
            collection_name=name,
            vectors_config=VectorParams(size=EMBED_DIM, distance=Distance[VECTOR_DISTANCE.upper()]),
            sparse_vectors_config={
                SPARSE_VECTOR_NAME: SparseVectorParams(
                    modifier=qdrant_sparse_modifier(SPARSE_MODIFIER)
                )
            },
        )
        log.info("Created Qdrant collection '%s' (dense + sparse)", name)
    else:
        info = client.get_collection(name)
        if not info.config.params.sparse_vectors:
            log.warning(
                "Collection '%s' has no sparse vectors — run `just backfill-sparse` to migrate",
                name,
            )
        log.info("Collection '%s' already exists", name)


def _load_existing_hashes(client: QdrantClient, collection: str) -> set[str]:
    """Load current identities and mark pre-revision hashes as ambiguous."""
    hashes: set[str] = set()
    offset = None
    while True:
        results, offset = client.scroll(
            collection_name=collection,
            with_payload=[
                "content_hash",
                "revision",
                "url",
                "source_url",
                "chunk_index",
                "page_content",
            ],
            with_vectors=False,
            limit=1000,
            offset=offset,
        )
        for r in results:
            payload = r.payload or {}
            old_hash = payload.get("content_hash")
            if not old_hash:
                continue
            revision = payload.get("revision")
            if revision is not None:
                url = payload.get("url") or payload.get("source_url") or ""
                hashes.add(
                    chunk_hash(
                        _canonical_url(str(url)),
                        str(revision),
                        int(payload.get("chunk_index", 0)),
                        str(payload.get("page_content") or ""),
                    )
                )
            else:
                url = str(payload.get("url") or payload.get("source_url") or "")
                legacy = legacy_chunk_hash(
                    url, int(payload.get("chunk_index", 0)), str(payload.get("page_content") or "")
                )
                # Preserve the stored hash as well for legacy payloads whose
                # original metadata is incomplete or used a different URL field.
                hashes.add(LEGACY_HASH_PREFIX + str(old_hash))
                hashes.add(LEGACY_HASH_PREFIX + legacy)
        if offset is None:
            break
    return hashes


# ---------------------------------------------------------------------------
# Raw JSONL → LangChain Documents
# ---------------------------------------------------------------------------


def _records_to_documents(records: list[dict]) -> list[Document]:
    docs = []
    for rec in records:
        metadata = {k: v for k, v in rec.items() if k not in {"page_content", "content"}}
        page_content = rec.get("page_content", rec.get("content"))
        url = metadata.get("url") or metadata.get("source_url") or ""
        if not metadata.get("doc_id"):
            metadata["doc_id"] = _legacy_doc_id(url)
        if not metadata.get("revision"):
            metadata["revision"] = (
                "content-sha256-" + hashlib.sha256(page_content.encode("utf-8")).hexdigest()
            )
        docs.append(Document(page_content=page_content, metadata=metadata))
    return docs


def _canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))


def _legacy_doc_id(url: str) -> str:
    """Compatibility identity for raw records: URL-derived and body-private."""
    digest = hashlib.sha256(_canonical_url(url).encode("utf-8")).hexdigest()
    return f"legacy-url-sha256-{digest}"


def _chunk_id(doc_id: str, revision: str, chunk_index: int) -> str:
    identity = json.dumps(
        [doc_id, revision, chunk_index], ensure_ascii=False, separators=(",", ":")
    )
    return "chunk-sha256-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Core embed + store
# ---------------------------------------------------------------------------


def embed_source(
    source_id: str,
    embedder: E5Embeddings,
    client: QdrantClient,
    existing_hashes: set[str],
    dry_run: bool = False,
    batch_size: int = BATCH_SIZE,
    collection: str = QDRANT_COLLECTION,
    has_sparse: bool = True,
) -> int:
    """Embed one source's raw JSONL. Returns count of newly stored chunks."""
    raw_path = RAW_DIR / f"{source_id}.jsonl"
    if not raw_path.exists():
        log.warning("No raw file for '%s' at %s", source_id, raw_path)
        return 0

    records: list[dict] = []
    with raw_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    pass

    if not records:
        log.warning("Empty raw file: %s", raw_path)
        return 0

    docs = _records_to_documents(records)
    chunks = chunk_documents(docs)
    log.info("%s: %d articles → %d chunks", source_id, len(records), len(chunks))

    revisions_by_doc: dict[str, set[str]] = {}
    for chunk in chunks:
        revisions_by_doc.setdefault(str(chunk.metadata.get("doc_id") or ""), set()).add(
            str(chunk.metadata.get("revision") or "")
        )
    if any(len(revisions) > 1 for revisions in revisions_by_doc.values()):
        raise ValueError("A source cannot ingest multiple revisions of the same document at once.")

    new_chunks = []
    new_hashes = []
    seen_hashes = set(existing_hashes)
    for chunk in chunks:
        url = chunk.metadata.get("url") or chunk.metadata.get("source_url") or ""
        idx = chunk.metadata.get("chunk_index", 0)
        chunk.metadata["chunk_id"] = _chunk_id(
            str(chunk.metadata["doc_id"]),
            str(chunk.metadata["revision"]),
            int(idx),
        )
        canonical_url = _canonical_url(str(url))
        h = chunk_hash(canonical_url, str(chunk.metadata["revision"]), int(idx), chunk.page_content)
        if h in seen_hashes:
            continue
        # Old hashes lack revisions. Refuse a match rather than guess its revision.
        legacy_urls = {
            str(chunk.metadata.get("url") or ""),
            str(chunk.metadata.get("source_url") or ""),
        }
        legacy_hashes = {
            legacy_chunk_hash(legacy_url, int(idx), chunk.page_content)
            for legacy_url in legacy_urls
        }
        if any(LEGACY_HASH_PREFIX + legacy in existing_hashes for legacy in legacy_hashes):
            raise RuntimeError(
                "Matching legacy point lacks revision metadata; an explicit migration or rebuild is required."
            )
        new_chunks.append(chunk)
        new_hashes.append(h)
        seen_hashes.add(h)

    log.info(
        "%s: %d new chunks (skipping %d duplicates)",
        source_id,
        len(new_chunks),
        len(chunks) - len(new_chunks),
    )

    if dry_run:
        return len(new_chunks)

    desired_by_doc: dict[str, set[str]] = {}
    urls_by_doc: dict[str, set[str]] = {}
    for chunk in chunks:
        doc_id = str(chunk.metadata.get("doc_id") or "")
        if doc_id and (chunk.metadata.get("url") or chunk.metadata.get("source_url")):
            desired_by_doc.setdefault(doc_id, set()).add(str(chunk.metadata["chunk_id"]))
            urls_by_doc.setdefault(doc_id, set()).update(
                str(chunk.metadata[key]) for key in ("url", "source_url") if chunk.metadata.get(key)
            )

    # Keep old revisions until every new vector is stored. Cleanup is per stable
    # document, so unrelated documents in a shared collection are never touched.
    points: list[PointStruct] = []
    vectors = (
        embedder.embed_documents([chunk.page_content for chunk in new_chunks]) if new_chunks else []
    )
    for chunk, h, vector in zip(new_chunks, new_hashes, vectors, strict=True):
        payload = {**chunk.metadata, "page_content": chunk.page_content, "content_hash": h}
        if has_sparse:
            vec = {"": vector.tolist(), SPARSE_VECTOR_NAME: text_to_sparse(chunk.page_content)}
        else:
            vec = vector.tolist()
        points.append(PointStruct(id=str(uuid.uuid4()), vector=vec, payload=payload))

    for i in tqdm(range(0, len(points), batch_size), desc=f"Upserting {source_id}", unit="batch"):
        batch = points[i : i + batch_size]
        client.upsert(collection_name=collection, points=batch)
        existing_hashes.update(new_hashes[i : i + batch_size])

    deleted_points = False
    for doc_id, desired_ids in desired_by_doc.items():
        urls = urls_by_doc[doc_id]
        if len(urls) != 1:
            continue
        offset = None
        obsolete_ids = []
        while True:
            records, offset = client.scroll(
                collection_name=collection,
                scroll_filter=Filter(
                    must=[
                        FieldCondition(key="doc_id", match=MatchValue(value=doc_id)),
                        Filter(
                            should=[
                                FieldCondition(key="url", match=MatchAny(any=sorted(urls))),
                                FieldCondition(key="source_url", match=MatchAny(any=sorted(urls))),
                            ]
                        ),
                    ]
                ),
                with_payload=["chunk_id"],
                with_vectors=False,
                limit=1000,
                offset=offset,
            )
            obsolete_ids.extend(
                record.id
                for record in records
                if (record.payload or {}).get("chunk_id") not in desired_ids
            )
            if offset is None:
                break
        if obsolete_ids:
            client.delete(
                collection_name=collection,
                points_selector=PointIdsList(points=obsolete_ids),
            )
            deleted_points = True
    if deleted_points:
        existing_hashes.clear()
        existing_hashes.update(_load_existing_hashes(client, collection))
    log.info("%s: stored %d new chunks in Qdrant", source_id, len(points))
    return len(points)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description="Embed raw JSONL chunks into Qdrant.")
    parser.add_argument("--source", help="Process one source by id (e.g. inwestomat_blog)")
    parser.add_argument(
        "--dry-run", action="store_true", help="Count new chunks only, no embedding"
    )
    parser.add_argument("--batch-size", type=int, default=BATCH_SIZE, help="Embedding batch size")
    args = parser.parse_args()
    batch_size = args.batch_size

    if args.source:
        source_ids = [args.source]
    else:
        source_ids = [p.stem for p in sorted(RAW_DIR.glob("*.jsonl"))]

    if not source_ids:
        log.error("No raw JSONL files found in %s", RAW_DIR)
        sys.exit(1)

    log.info("Sources to process: %s", source_ids)

    if args.dry_run:
        for sid in source_ids:
            embed_source(
                sid,
                embedder=None,
                client=None,
                existing_hashes=set(),
                dry_run=True,
                batch_size=batch_size,
            )
        return

    embedder = E5Embeddings()
    client = _get_client()
    _ensure_collection(client, QDRANT_COLLECTION)

    coll_info = client.get_collection(QDRANT_COLLECTION)
    has_sparse = bool(coll_info.config.params.sparse_vectors)

    log.info("Loading existing hashes from Qdrant…")
    existing_hashes = _load_existing_hashes(client, QDRANT_COLLECTION)
    log.info("Found %d existing chunks in collection", len(existing_hashes))

    total = 0
    for sid in source_ids:
        total += embed_source(
            sid,
            embedder,
            client,
            existing_hashes,
            dry_run=False,
            batch_size=batch_size,
            has_sparse=has_sparse,
        )

    log.info("Done. Total new chunks stored: %d", total)


if __name__ == "__main__":
    main()
