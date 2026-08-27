"""Show indexed sources grouped by domain with document and chunk counts."""

import os
from pathlib import Path

ROOT = Path(__file__).parent.parent

from dotenv import load_dotenv
from qdrant_client import QdrantClient
from ingest.utils.source_counts import get_source_counts

load_dotenv(ROOT / ".env")

qdrant_kwargs = {"url": os.getenv("QDRANT_URL", "http://localhost:6333")}
if api_key := os.getenv("QDRANT_API_KEY"):
    qdrant_kwargs["api_key"] = api_key
c = QdrantClient(**qdrant_kwargs)
collection = os.getenv("QDRANT_COLLECTION", "polish_finance")

sources = get_source_counts(c, collection)
total_docs   = sum(source["documents"] for source in sources)
total_chunks = sum(source["chunks"] for source in sources)

print(f"Knowledge base: {total_docs} documents, {total_chunks:,} chunks\n")
print(f"  {'Domain':<40} {'Docs':>6}  {'Chunks':>8}")
print(f"  {'─' * 40} {'─' * 6}  {'─' * 8}")

for source in sources:
    print(f"  {source['domain']:<40} {source['documents']:>6}  {source['chunks']:>8,}")
