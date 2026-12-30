"""Paired, fail-closed retrieval evaluation over the frozen synthetic fixtures."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

_DEFAULT_MANIFEST = Path(__file__).resolve().parents[1] / "eval" / "retrieval-manifest.json"
_SAFE_COLLECTION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}\Z")
_IMMUTABLE_REVISION = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


class EvaluationError(RuntimeError):
    pass


def _expected_retrieval_config() -> dict[str, Any]:
    return {
        "embedding": {
            "model": "intfloat/multilingual-e5-large",
            "query_prefix": "query: ",
            "passage_prefix": "passage: ",
            "normalize_embeddings": True,
            "dimension": 1024,
            "vector_distance": "cosine",
            "source": "ingest/utils/embeddings.py",
        },
        "sparse": {
            "engine": "Qdrant native sparse index",
            "name": "bm25",
            "modifier": "IDF",
            "source": "ingest/embed_and_store.py; ingest/utils/sparse_vectorizer.py",
        },
        "candidate_top_k": {"dense": 12, "sparse": 12},
        "fusion": {
            "method": "weighted reciprocal rank fusion",
            "dense_weight": 0.6,
            "sparse_weight": 0.4,
            "k": 60,
            "fused_top_k": 12,
        },
        "reranker": {
            "model": "BAAI/bge-reranker-v2-m3",
            "top_k": 6,
            "included_separately_from_retrieval_fusion": True,
            "source": "agent/nodes/rerank.py",
        },
        "source": "agent/nodes/retrieve.py",
    }


def validate_retrieval_config(manifest: dict[str, Any]) -> None:
    if manifest.get("retrieval_and_index_config") != _expected_retrieval_config():
        raise EvaluationError("retrieval/index configuration differs from frozen manifest")


def _active_retrieval_config() -> dict[str, Any]:
    from agent.nodes.retrieve import (
        BM25_TOP_K,
        BM25_WEIGHT,
        DENSE_TOP_K,
        DENSE_WEIGHT,
        FUSION_METHOD,
        FUSION_TOP_K,
        RERANKER_INCLUDED_SEPARATELY_FROM_FUSION,
        RRF_K,
    )
    from agent.nodes.rerank import RERANK_MODEL, RERANK_TOP_K
    from ingest.utils.embeddings import (
        EMBED_DIM,
        EMBED_MODEL,
        NORMALIZE_EMBEDDINGS,
        PASSAGE_PREFIX,
        QUERY_PREFIX,
        VECTOR_DISTANCE,
    )
    from ingest.utils.sparse_vectorizer import (
        SPARSE_INDEX_ENGINE,
        SPARSE_MODIFIER,
        SPARSE_VECTOR_NAME,
    )

    return {
        "embedding": {
            "model": EMBED_MODEL,
            "query_prefix": QUERY_PREFIX,
            "passage_prefix": PASSAGE_PREFIX,
            "normalize_embeddings": NORMALIZE_EMBEDDINGS,
            "dimension": EMBED_DIM,
            "vector_distance": VECTOR_DISTANCE,
            "source": "ingest/utils/embeddings.py",
        },
        "sparse": {
            "engine": SPARSE_INDEX_ENGINE,
            "name": SPARSE_VECTOR_NAME,
            "modifier": SPARSE_MODIFIER,
            "source": "ingest/embed_and_store.py; ingest/utils/sparse_vectorizer.py",
        },
        "candidate_top_k": {"dense": DENSE_TOP_K, "sparse": BM25_TOP_K},
        "fusion": {
            "method": FUSION_METHOD,
            "dense_weight": DENSE_WEIGHT,
            "sparse_weight": BM25_WEIGHT,
            "k": RRF_K,
            "fused_top_k": FUSION_TOP_K,
        },
        "reranker": {
            "model": RERANK_MODEL,
            "top_k": RERANK_TOP_K,
            "included_separately_from_retrieval_fusion": (RERANKER_INCLUDED_SEPARATELY_FROM_FUSION),
            "source": "agent/nodes/rerank.py",
        },
        "source": "agent/nodes/retrieve.py",
    }


def _validate_active_retrieval_config(manifest: dict[str, Any]) -> None:
    if manifest.get("retrieval_and_index_config") != _active_retrieval_config():
        raise EvaluationError("active retrieval/index configuration differs from frozen manifest")


def _source_provenance() -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[1]
    try:
        revision = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=normal"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise EvaluationError("could not determine source revision and worktree state") from error
    if not re.fullmatch(r"[0-9a-f]{40,64}", revision):
        raise EvaluationError("git returned an invalid source revision")
    return {"revision": revision, "dirty": bool(status)}


def _qdrant_distance(value: str):
    from qdrant_client.models import Distance

    if value == "cosine":
        return Distance.COSINE
    raise EvaluationError(f"unsupported vector distance: {value}")


class QueryEmbeddingCache:
    def __init__(self, embedder: Any) -> None:
        self.embedder = embedder
        self._vectors: dict[str, list[float]] = {}

    def embed_query(self, query: str) -> list[float]:
        if query not in self._vectors:
            self._vectors[query] = self.embedder.embed_query(query)
        return self._vectors[query]


def score_case(
    relevant_doc_ids: set[str] | list[str],
    ranked_doc_ids: list[str],
    k: int = 5,
) -> dict[str, Any]:
    ranked_unique = list(dict.fromkeys(ranked_doc_ids))[:k]
    relevant = set(relevant_doc_ids)
    if not relevant:
        return {"eligible": False, "relevant_count": 0, "recall_at_k": None, "mrr_at_k": None}
    ranks = [rank for rank, doc_id in enumerate(ranked_unique, 1) if doc_id in relevant]
    return {
        "eligible": True,
        "relevant_count": len(relevant),
        "recall_at_k": len(ranks) / len(relevant),
        "mrr_at_k": 1 / ranks[0] if ranks else 0.0,
    }


def evaluate_cases(cases: list[dict[str, Any]], k: int = 5) -> dict[str, Any]:
    per_case = [
        (
            {
                "case_id": case["case_id"],
                "eligible": False,
                "invalid": True,
                "relevant_count": len(case["relevant_doc_ids"]),
                "recall_at_k": None,
                "mrr_at_k": None,
            }
            if case.get("valid") is False
            else {
                "case_id": case["case_id"],
                **score_case(case["relevant_doc_ids"], case["ranked_doc_ids"], k),
            }
        )
        for case in cases
    ]
    eligible = [case for case in per_case if case["eligible"]]
    count = len(eligible)
    return {
        "k": k,
        "eligible_count": count,
        "case_count": len(per_case),
        "invalid_count": sum(case.get("invalid", False) for case in per_case),
        "recall_at_k": sum(c["recall_at_k"] for c in eligible) / count if count else None,
        "mrr_at_k": sum(c["mrr_at_k"] for c in eligible) / count if count else None,
        "per_case": per_case,
    }


def assert_stable_trace(
    trace: dict[str, Any],
    chunk_metadata: dict[str, dict[str, Any]],
    manifest_documents: dict[str, dict[str, Any]],
    manifest_chunks: dict[str, dict[str, Any]],
    require_sparse: bool,
) -> list[str]:
    if not isinstance(trace, dict):
        raise EvaluationError("retrieval trace is missing or invalid")
    if trace.get("used_fallback_ids"):
        raise EvaluationError("retrieval trace used fallback IDs")
    if not isinstance(trace.get("sparse_search_ran"), bool):
        raise EvaluationError("retrieval trace has no valid sparse_search_ran flag")
    if require_sparse and trace["sparse_search_ran"] is not True:
        raise EvaluationError("retrieval trace did not run sparse search")
    if not require_sparse and (trace["sparse_search_ran"] or trace.get("sparse_chunk_ids") != []):
        raise EvaluationError("dense retrieval trace unexpectedly ran sparse search")
    chunk_lists: dict[str, list[Any]] = {}
    for key in ("dense_chunk_ids", "sparse_chunk_ids", "fused_chunk_ids"):
        ids = trace.get(key)
        if not isinstance(ids, list):
            raise EvaluationError(f"retrieval trace has no valid {key}")
        chunk_lists[key] = ids
    for ids in chunk_lists.values():
        for chunk_id in ids:
            metadata = chunk_metadata.get(chunk_id) if isinstance(chunk_id, str) else None
            if not isinstance(metadata, dict):
                raise EvaluationError("retrieval trace chunk does not map to the manifest")
            if manifest_chunks.get(chunk_id) != metadata:
                raise EvaluationError("retrieval trace chunk has invalid manifest identity")
            doc_id = metadata.get("doc_id")
            document = manifest_documents.get(doc_id) if isinstance(doc_id, str) else None
            index = metadata.get("chunk_index")
            if (
                not isinstance(document, dict)
                or metadata.get("revision") != document.get("revision")
                or not isinstance(index, int)
                or isinstance(index, bool)
                or index < 0
            ):
                raise EvaluationError("retrieval trace chunk has invalid manifest identity")
    candidate_ids = set(chunk_lists["dense_chunk_ids"]) | set(chunk_lists["sparse_chunk_ids"])
    if not set(chunk_lists["fused_chunk_ids"]).issubset(candidate_ids):
        raise EvaluationError("fused retrieval chunk was absent from candidate lists")
    ranked: list[str] = []
    for chunk_id in chunk_lists["fused_chunk_ids"]:
        doc_id = chunk_metadata[chunk_id]["doc_id"]
        if doc_id not in ranked:
            ranked.append(doc_id)
    return ranked


def _trace_lists(trace: Any) -> dict[str, list[Any]]:
    if not isinstance(trace, dict):
        return {key: [] for key in ("dense_chunk_ids", "sparse_chunk_ids", "fused_chunk_ids")}
    return {
        key: trace.get(key, []) if isinstance(trace.get(key, []), list) else []
        for key in ("dense_chunk_ids", "sparse_chunk_ids", "fused_chunk_ids")
    }


def _chunk_corpus(corpus: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from langchain_core.documents import Document

    from ingest.embed_and_store import _chunk_id
    from ingest.utils.chunker import chunk_documents

    source_documents = [
        Document(
            page_content=doc["content"],
            metadata={
                "doc_id": doc["doc_id"],
                "revision": doc["revision"],
                "source": doc["source_domain"],
                "source_url": doc["source_url"],
                "content_type": doc.get("content_type"),
            },
        )
        for doc in corpus
    ]
    source_by_identity = {(doc["doc_id"], doc["revision"]): doc for doc in corpus}
    chunks = chunk_documents(source_documents)
    result = []
    for chunk in chunks:
        metadata = chunk.metadata
        chunk_id = _chunk_id(
            str(metadata["doc_id"]), str(metadata["revision"]), int(metadata["chunk_index"])
        )
        doc = source_by_identity[(metadata["doc_id"], metadata["revision"])]
        result.append(
            {
                "doc_id": metadata["doc_id"],
                "revision": metadata["revision"],
                "chunk_index": metadata["chunk_index"],
                "chunk_id": chunk_id,
                "source": doc["source_domain"],
                "source_url": doc["source_url"],
                "page_content": chunk.page_content,
            }
        )
    return result


def compare_paired_cases(
    dense_cases: list[dict[str, Any]], hybrid_cases: list[dict[str, Any]], k: int = 5
) -> dict[str, Any]:
    dense_by_id = {case["case_id"]: case for case in dense_cases}
    hybrid_by_id = {case["case_id"]: case for case in hybrid_cases}
    if dense_by_id.keys() != hybrid_by_id.keys():
        raise EvaluationError("retrieval arms do not contain the same cases")
    result: dict[str, Any] = {}
    for metric in ("recall_at_k", "mrr_at_k"):
        categories = {"loss": [], "tie": [], "win": []}
        excluded = []
        for case_id, dense in dense_by_id.items():
            hybrid = hybrid_by_id[case_id]
            if (
                dense.get("valid") is False
                or hybrid.get("valid") is False
                or not dense["relevant_doc_ids"]
            ):
                excluded.append(case_id)
                continue
            dense_score = score_case(dense["relevant_doc_ids"], dense["ranked_doc_ids"], k)[metric]
            hybrid_score = score_case(hybrid["relevant_doc_ids"], hybrid["ranked_doc_ids"], k)[
                metric
            ]
            if hybrid_score > dense_score:
                status = "win"
            elif hybrid_score < dense_score:
                status = "loss"
            else:
                status = "tie"
            categories[status].append(case_id)
        denominator = sum(len(ids) for ids in categories.values())
        result[metric] = {
            "denominator": denominator,
            "excluded_case_ids": excluded,
            **{status: {"count": len(ids), "case_ids": ids} for status, ids in categories.items()},
        }
    return result


def safe_collection_name(
    manifest_hash: str, requested: str | None = None, user_collection: str | None = None
) -> str:
    if user_collection is not None and not _SAFE_COLLECTION.fullmatch(user_collection):
        raise EvaluationError("configured user collection name is unsafe")
    name = requested or f"retrieval_eval_{manifest_hash[:16]}"
    if not _SAFE_COLLECTION.fullmatch(name):
        raise EvaluationError("requested collection name is unsafe")
    if user_collection is not None and name == user_collection:
        raise EvaluationError("evaluation collection must not equal the configured user collection")
    return name


def validate_manifest(manifest: dict[str, Any]) -> None:
    revisions = manifest.get("model_revisions")
    models = revisions.get("models") if isinstance(revisions, dict) else None
    blockers = []
    if (
        not isinstance(revisions, dict)
        or revisions.get("status") != "resolved"
        or not isinstance(models, dict)
        or any(
            not isinstance(models.get(name), str) or not _IMMUTABLE_REVISION.fullmatch(models[name])
            for name in ("embedding", "reranker")
        )
    ):
        blockers.append("immutable embedding/reranker model revisions unresolved")
    for key in ("corpus", "pilot_cases"):
        entry = manifest.get(key)
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        ):
            blockers.append(f"{key} hash missing or malformed")
    gate = manifest.get("approval_gate")
    if not isinstance(gate, dict) or gate.get("labels_status") != "approved":
        blockers.append("labels are not approved")
    if manifest.get("run_ready") is not True:
        blockers.append("run_ready is false")
    if not isinstance(gate, dict) or gate.get("scoring_enabled") is not True:
        blockers.append("scoring gate is false")
    if blockers:
        raise EvaluationError("; ".join(blockers))
    validate_retrieval_config(manifest)


def _read_frozen_inputs(
    manifest_path: Path, manifest: dict[str, Any]
) -> tuple[list[dict], list[dict]]:
    root = manifest_path.resolve().parent
    loaded: dict[str, list[dict]] = {}
    for key, entry_name in (("corpus", "corpus"), ("pilot_cases", "cases")):
        entry = manifest[key]
        relative = entry.get("path")
        if not isinstance(relative, str):
            raise EvaluationError(f"{key} path missing")
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise EvaluationError(f"{key} path escapes manifest directory")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise EvaluationError(f"{key} file hash mismatch")
        try:
            records = [
                json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()
            ]
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise EvaluationError(f"{key} is not valid UTF-8 JSONL") from error
        if len(records) != entry.get("count"):
            raise EvaluationError(f"{key} record count mismatch")
        loaded[entry_name] = records

    documents: dict[str, dict[str, Any]] = {}
    for doc in loaded["corpus"]:
        doc_id, revision, content = doc.get("doc_id"), doc.get("revision"), doc.get("content")
        if not all(isinstance(value, str) and value for value in (doc_id, revision, content)):
            raise EvaluationError("corpus document has missing identity or content")
        if doc_id in documents:
            raise EvaluationError("corpus has duplicate document IDs")
        if hashlib.sha256(content.encode("utf-8")).hexdigest() != doc.get("content_sha256"):
            raise EvaluationError(f"corpus content hash mismatch for {doc_id}")
        documents[doc_id] = doc
    cases = loaded["cases"]
    if len(cases) != 12:
        raise EvaluationError("pilot cases must contain exactly 12 cases")
    case_ids: set[str] = set()
    groups: dict[str, int] = {}
    label_version = manifest.get("label_version")
    fixture_revision = manifest.get("revision")
    for case in cases:
        case_id = case.get("id")
        relevant = case.get("relevant_doc_ids")
        if not isinstance(case_id, str) or case_id in case_ids:
            raise EvaluationError("pilot cases have missing or duplicate IDs")
        case_ids.add(case_id)
        groups[case["group"]] = groups.get(case["group"], 0) + 1
        if (
            not isinstance(case.get("question"), str)
            or not case["question"]
            or not isinstance(case.get("group"), str)
            or case.get("label_version") != label_version
            or case.get("revision") != fixture_revision
            or case.get("review_status") != "approved"
            or not isinstance(relevant, list)
            or any(not isinstance(doc_id, str) or doc_id not in documents for doc_id in relevant)
            or len(relevant) != len(set(relevant))
        ):
            raise EvaluationError(f"pilot case has invalid labels or document IDs: {case_id}")
    expected_groups = manifest.get("pilot_cases", {}).get("groups")
    if not isinstance(expected_groups, dict) or groups != expected_groups:
        raise EvaluationError("pilot case group counts do not match the manifest")
    return loaded["corpus"], cases


def _run(
    manifest_path: Path, manifest: dict[str, Any], manifest_hash: str, requested: str | None
) -> dict:
    corpus, cases = _read_frozen_inputs(manifest_path, manifest)
    collection_base = safe_collection_name(
        manifest_hash, requested, os.environ.get("QDRANT_COLLECTION", "polish_finance")
    )
    # Inspect active settings only after all readiness and frozen-input gates.
    _validate_active_retrieval_config(manifest)
    from qdrant_client import QdrantClient
    from qdrant_client.models import (
        PointStruct,
        SparseVectorParams,
        VectorParams,
    )
    from agent.nodes.retrieve import build_retrieve_node
    from ingest.utils.sparse_vectorizer import qdrant_sparse_modifier, text_to_sparse
    from ingest.utils.embeddings import (
        EMBED_DIM,
        EMBED_MODEL,
        NORMALIZE_EMBEDDINGS,
        PASSAGE_PREFIX,
        VECTOR_DISTANCE,
    )
    from ingest.utils.sparse_vectorizer import SPARSE_MODIFIER, SPARSE_VECTOR_NAME
    from sentence_transformers import SentenceTransformer

    client = QdrantClient(":memory:")
    suffix_hash = hashlib.sha256(collection_base.encode()).hexdigest()[:10]
    names = (f"retrieval_eval_{suffix_hash}_dense", f"retrieval_eval_{suffix_hash}_hybrid")
    if any(not _SAFE_COLLECTION.fullmatch(name) for name in names) or len(set(names)) != 2:
        raise EvaluationError("generated evaluation collection name is unsafe")
    dimension = EMBED_DIM
    for name, sparse in zip(names, (False, True)):
        client.create_collection(
            collection_name=name,
            vectors_config=VectorParams(size=dimension, distance=_qdrant_distance(VECTOR_DISTANCE)),
            sparse_vectors_config={
                SPARSE_VECTOR_NAME: SparseVectorParams(
                    modifier=qdrant_sparse_modifier(SPARSE_MODIFIER)
                )
            }
            if sparse
            else {},
        )
    embedding_revision = manifest["model_revisions"]["models"]["embedding"]
    model = SentenceTransformer(EMBED_MODEL, revision=embedding_revision)
    chunk_docs = _chunk_corpus(corpus)
    vectors = model.encode(
        [f"{PASSAGE_PREFIX}{doc['page_content']}" for doc in chunk_docs],
        show_progress_bar=False,
        normalize_embeddings=NORMALIZE_EMBEDDINGS,
    )
    from ingest.utils.embeddings import E5Embeddings

    class FrozenEmbedder(E5Embeddings):
        def __init__(self) -> None:
            self.model = model

    embedder = QueryEmbeddingCache(FrozenEmbedder())
    docs: dict[str, dict[str, Any]] = {}
    for doc, vector in zip(chunk_docs, vectors):
        chunk_id = doc["chunk_id"]
        payload = doc
        docs[chunk_id] = {key: payload[key] for key in ("doc_id", "revision", "chunk_index")}
        vector_map = {"": vector.tolist()}
        client.upsert(
            collection_name=names[0],
            points=[
                PointStruct(
                    id=str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id)),
                    vector=vector_map,
                    payload=payload,
                )
            ],
        )
        client.upsert(
            collection_name=names[1],
            points=[
                PointStruct(
                    id=str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id)),
                    vector={**vector_map, SPARSE_VECTOR_NAME: text_to_sparse(doc["page_content"])},
                    payload=payload,
                )
            ],
        )
    manifest_documents = {doc["doc_id"]: doc for doc in corpus}
    allowlist = set(manifest.get("advice_allowlist", {}).get("domains", []))
    arm_results = {}
    for arm, collection in zip(("dense", "hybrid"), names):
        per_case = []
        for case in cases:
            node = build_retrieve_node(client, collection, embedder, blog_sources=allowlist)
            output = node(
                {
                    "question": case["question"],
                    "query_type": "advice" if case.get("group") == "advice" else "factual",
                }
            )
            trace = output.get("retrieval_trace")
            try:
                ranked = assert_stable_trace(
                    trace, docs, manifest_documents, docs, require_sparse=(arm == "hybrid")
                )
                per_case.append(
                    {
                        "case_id": case["id"],
                        "valid": True,
                        "dense_chunk_ids": trace["dense_chunk_ids"],
                        "sparse_chunk_ids": trace["sparse_chunk_ids"],
                        "fused_chunk_ids": trace["fused_chunk_ids"],
                        "ranked_doc_ids": ranked,
                        "relevant_doc_ids": case["relevant_doc_ids"],
                    }
                )
            except EvaluationError as error:
                trace_lists = _trace_lists(trace)
                per_case.append(
                    {
                        "case_id": case["id"],
                        "valid": False,
                        "invalid_reason": str(error),
                        "dense_chunk_ids": trace_lists["dense_chunk_ids"],
                        "sparse_chunk_ids": trace_lists["sparse_chunk_ids"],
                        "fused_chunk_ids": trace_lists["fused_chunk_ids"],
                        "ranked_doc_ids": [],
                        "relevant_doc_ids": case["relevant_doc_ids"],
                    }
                )
        metrics = evaluate_cases(
            [
                {
                    "case_id": c["case_id"],
                    "valid": c["valid"],
                    "ranked_doc_ids": c["ranked_doc_ids"],
                    "relevant_doc_ids": c["relevant_doc_ids"],
                }
                for c in per_case
            ]
        )
        arm_results[arm] = {
            "valid": metrics["invalid_count"] == 0,
            "metrics": metrics,
            "cases": per_case,
        }
    result = {
        "manifest_sha256": manifest_hash,
        "source": _source_provenance(),
        "active_retrieval_config": _active_retrieval_config(),
        "timezone": manifest.get("clock", {}).get("timezone"),
        "as_of": manifest.get("clock", {}).get("as_of"),
        "valid": all(arm["valid"] for arm in arm_results.values()),
        "arms": arm_results,
    }
    if result["valid"]:
        result["paired"] = compare_paired_cases(
            arm_results["dense"]["cases"], arm_results["hybrid"]["cases"]
        )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=_DEFAULT_MANIFEST)
    parser.add_argument("--collection")
    args = parser.parse_args(argv)
    try:
        raw = args.manifest.read_bytes()
        manifest = json.loads(raw)
        if not isinstance(manifest, dict):
            raise EvaluationError("manifest must be a JSON object")
        validate_manifest(manifest)
        # Validate inputs and collection-name guard before any optional runtime imports.
        _read_frozen_inputs(args.manifest, manifest)
        safe_collection_name(
            hashlib.sha256(raw).hexdigest(),
            args.collection,
            os.environ.get("QDRANT_COLLECTION", "polish_finance"),
        )
        result = _run(args.manifest, manifest, hashlib.sha256(raw).hexdigest(), args.collection)
    except (OSError, json.JSONDecodeError, EvaluationError) as error:
        print(f"retrieval evaluation blocked: {error}", file=sys.stderr)
        return 2
    if not result["valid"]:
        invalid = {
            "valid": False,
            "arms": {
                name: {
                    "valid": arm["valid"],
                    "case_count": arm["metrics"]["case_count"],
                    "valid_count": arm["metrics"]["case_count"] - arm["metrics"]["invalid_count"],
                    "invalid_count": arm["metrics"]["invalid_count"],
                    "invalid_cases": [
                        {"case_id": case["case_id"], "reason": case["invalid_reason"]}
                        for case in arm["cases"]
                        if not case["valid"]
                    ],
                }
                for name, arm in result["arms"].items()
            },
        }
        print(json.dumps(invalid, ensure_ascii=False, indent=2), file=sys.stderr)
        print("retrieval evaluation invalid; no score report emitted", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
