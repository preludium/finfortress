import hashlib
import json
from pathlib import Path

import pytest

from scripts.eval_retrieval import (
    EvaluationError,
    QueryEmbeddingCache,
    _read_frozen_inputs,
    assert_stable_trace,
    _chunk_corpus,
    _source_provenance,
    _trace_lists,
    compare_paired_cases,
    evaluate_cases,
    safe_collection_name,
    score_case,
    validate_manifest,
    validate_retrieval_config,
    _validate_active_retrieval_config,
    _expected_retrieval_config,
    _run,
    _qdrant_distance,
)


def test_hand_computed_recall_and_mrr_and_unique_ranked_docs():
    result = score_case({"doc-a", "doc-c"}, ["doc-b", "doc-c", "doc-a"])
    assert result == {
        "eligible": True,
        "relevant_count": 2,
        "recall_at_k": 1.0,
        "mrr_at_k": 0.5,
    }


def test_qdrant_distance_maps_configured_cosine_and_rejects_unsupported():
    from qdrant_client.models import Distance

    assert _qdrant_distance("cosine") is Distance.COSINE
    with pytest.raises(EvaluationError, match="unsupported vector distance"):
        _qdrant_distance("euclidean")


def test_qdrant_sparse_modifier_maps_idf_and_rejects_unsupported():
    from qdrant_client.models import Modifier

    from ingest.utils.sparse_vectorizer import qdrant_sparse_modifier

    assert qdrant_sparse_modifier("IDF") is Modifier.IDF
    with pytest.raises(ValueError, match="unsupported sparse modifier"):
        qdrant_sparse_modifier("NONE")


def test_short_list_miss_and_empty_relevance_are_scored_explicitly():
    summary = evaluate_cases(
        [
            {"case_id": "short", "relevant_doc_ids": {"doc-a"}, "ranked_doc_ids": ["doc-b"]},
            {"case_id": "empty", "relevant_doc_ids": set(), "ranked_doc_ids": ["doc-a"]},
        ]
    )
    assert summary["eligible_count"] == 1
    assert summary["per_case"][0]["recall_at_k"] == 0.0
    assert summary["per_case"][0]["mrr_at_k"] == 0.0
    assert summary["per_case"][1]["eligible"] is False
    assert summary["per_case"][1]["mrr_at_k"] is None


def test_repeated_chunks_mapped_to_same_document_count_once():
    ranked = assert_stable_trace(
        {
            "used_fallback_ids": False,
            "sparse_search_ran": True,
            "dense_chunk_ids": ["c1", "c3"],
            "sparse_chunk_ids": ["c2"],
            "fused_chunk_ids": ["c1", "c2", "c3"],
        },
        {
            "c1": {"doc_id": "doc-a", "revision": "r1", "chunk_index": 0},
            "c2": {"doc_id": "doc-a", "revision": "r1", "chunk_index": 1},
            "c3": {"doc_id": "doc-b", "revision": "r1", "chunk_index": 0},
        },
        {"doc-a": {"revision": "r1"}, "doc-b": {"revision": "r1"}},
        {
            "c1": {"doc_id": "doc-a", "revision": "r1", "chunk_index": 0},
            "c2": {"doc_id": "doc-a", "revision": "r1", "chunk_index": 1},
            "c3": {"doc_id": "doc-b", "revision": "r1", "chunk_index": 0},
        },
        require_sparse=True,
    )
    assert ranked == ["doc-a", "doc-b"]
    assert score_case({"doc-a", "doc-b"}, ranked)["recall_at_k"] == 1.0


def test_trace_rejects_fallback_ids_and_unmapped_chunks():
    with pytest.raises(EvaluationError, match="fallback"):
        assert_stable_trace({"used_fallback_ids": True}, {}, {}, {}, require_sparse=True)
    with pytest.raises(EvaluationError, match="does not map"):
        assert_stable_trace(
            {
                "used_fallback_ids": False,
                "sparse_search_ran": True,
                "dense_chunk_ids": [],
                "sparse_chunk_ids": [],
                "fused_chunk_ids": ["unknown"],
            },
            {},
            {},
            {},
            require_sparse=True,
        )


def test_trace_rejects_unmapped_chunk_outside_fused_list():
    with pytest.raises(EvaluationError, match="does not map"):
        assert_stable_trace(
            {
                "used_fallback_ids": False,
                "sparse_search_ran": True,
                "dense_chunk_ids": ["unknown"],
                "sparse_chunk_ids": [],
                "fused_chunk_ids": [],
            },
            {},
            {},
            {},
            require_sparse=True,
        )


def test_trace_rejects_mapped_chunk_that_was_not_a_candidate():
    metadata = {"c1": {"doc_id": "doc-a", "revision": "r1", "chunk_index": 0}}
    with pytest.raises(EvaluationError, match="absent from candidate lists"):
        assert_stable_trace(
            {
                "used_fallback_ids": False,
                "sparse_search_ran": True,
                "dense_chunk_ids": [],
                "sparse_chunk_ids": [],
                "fused_chunk_ids": ["c1"],
            },
            metadata,
            {"doc-a": {"revision": "r1"}},
            metadata,
            require_sparse=True,
        )


@pytest.mark.parametrize(
    ("section", "field"),
    [
        ("embedding", "model"),
        ("sparse", "modifier"),
        ("candidate_top_k", "dense"),
        ("fusion", "k"),
        ("reranker", "top_k"),
    ],
)
def test_retrieval_config_change_is_rejected_without_runtime(section, field):
    manifest = {"retrieval_and_index_config": _expected_retrieval_config()}
    value = manifest["retrieval_and_index_config"][section][field]
    manifest["retrieval_and_index_config"][section][field] = (
        value + 1 if isinstance(value, int) else f"{value}-drift"
    )
    with pytest.raises(EvaluationError, match="configuration differs"):
        validate_retrieval_config(manifest)


def test_active_config_drift_fails_before_runtime_factories(monkeypatch):
    import qdrant_client
    import sentence_transformers
    import scripts.eval_retrieval as evaluator

    manifest = {"retrieval_and_index_config": _expected_retrieval_config()}
    monkeypatch.setattr(evaluator, "_read_frozen_inputs", lambda *_: ([], []))
    monkeypatch.setattr(evaluator, "safe_collection_name", lambda *_: "safe")
    monkeypatch.setattr(
        evaluator,
        "_active_retrieval_config",
        lambda: {**_expected_retrieval_config(), "fusion": {"k": -1}},
    )
    calls = []
    monkeypatch.setattr(qdrant_client, "QdrantClient", lambda *a, **k: calls.append("qdrant"))
    monkeypatch.setattr(
        sentence_transformers,
        "SentenceTransformer",
        lambda *a, **k: calls.append("model"),
    )

    with pytest.raises(EvaluationError, match="active retrieval/index configuration"):
        _run(Path("manifest.json"), manifest, "a" * 64, None)
    assert calls == []


def test_source_provenance_reports_revision_and_dirty_state_without_paths(monkeypatch):
    import subprocess
    import scripts.eval_retrieval as evaluator

    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        output = (
            "a" * 40 + "\n" if command[1:3] == ["rev-parse", "--verify"] else " M private-file\n"
        )
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")

    monkeypatch.setattr(evaluator.subprocess, "run", fake_run)
    assert _source_provenance() == {"revision": "a" * 40, "dirty": True}
    assert calls == [
        ["git", "rev-parse", "--verify", "HEAD"],
        ["git", "status", "--porcelain", "--untracked-files=normal"],
    ]


@pytest.mark.parametrize(
    ("module_name", "constant", "value"),
    [
        ("ingest.utils.embeddings", "EMBED_DIM", 2048),
        ("ingest.utils.sparse_vectorizer", "SPARSE_MODIFIER", "NONE"),
        ("agent.nodes.retrieve", "DENSE_TOP_K", 99),
        ("agent.nodes.retrieve", "DENSE_WEIGHT", 0.9),
        ("agent.nodes.rerank", "RERANK_TOP_K", 99),
    ],
)
def test_active_config_rejects_each_retrieval_subsection_drift(
    monkeypatch, module_name, constant, value
):
    import importlib

    module = importlib.import_module(module_name)
    monkeypatch.setattr(module, constant, value)
    manifest = {"retrieval_and_index_config": _expected_retrieval_config()}

    with pytest.raises(EvaluationError, match="active retrieval/index configuration"):
        _validate_active_retrieval_config(manifest)


def test_query_embedding_cache_reuses_exact_query():
    class FakeEmbedder:
        calls = []

        def embed_query(self, query):
            self.calls.append(query)
            return [float(len(self.calls))]

    embedder = FakeEmbedder()
    cached = QueryEmbeddingCache(embedder)
    first = cached.embed_query("same query")
    assert cached.embed_query("same query") is first
    assert cached.embed_query("Same query") == [2.0]
    assert embedder.calls == ["same query", "Same query"]


def test_trace_requires_sparse_search_even_when_it_has_zero_hits():
    metadata = {"c1": {"doc_id": "doc-a", "revision": "r1", "chunk_index": 0}}
    chunks = {"c1": metadata["c1"]}
    trace = {
        "used_fallback_ids": False,
        "sparse_search_ran": False,
        "dense_chunk_ids": ["c1"],
        "sparse_chunk_ids": [],
        "fused_chunk_ids": ["c1"],
    }
    with pytest.raises(EvaluationError, match="did not run sparse"):
        assert_stable_trace(
            trace, metadata, {"doc-a": {"revision": "r1"}}, chunks, require_sparse=True
        )
    trace["sparse_search_ran"] = True
    assert assert_stable_trace(
        trace, metadata, {"doc-a": {"revision": "r1"}}, chunks, require_sparse=True
    ) == ["doc-a"]


def test_trace_rejects_nonnegative_chunk_index_not_in_manifest():
    metadata = {"c1": {"doc_id": "doc-a", "revision": "r1", "chunk_index": 9}}
    trace = {
        "used_fallback_ids": False,
        "sparse_search_ran": True,
        "dense_chunk_ids": ["c1"],
        "sparse_chunk_ids": [],
        "fused_chunk_ids": ["c1"],
    }
    with pytest.raises(EvaluationError, match="invalid manifest identity"):
        assert_stable_trace(
            trace,
            metadata,
            {"doc-a": {"revision": "r1"}},
            {"c1": {"doc_id": "doc-a", "revision": "r1", "chunk_index": 0}},
            require_sparse=True,
        )


def test_dense_trace_rejects_sparse_search_and_hybrid_rejects_empty_query():
    trace = {
        "used_fallback_ids": False,
        "sparse_search_ran": False,
        "dense_chunk_ids": [],
        "sparse_chunk_ids": [],
        "fused_chunk_ids": [],
    }
    assert assert_stable_trace(trace, {}, {}, {}, require_sparse=False) == []
    trace["sparse_search_ran"] = True
    with pytest.raises(EvaluationError, match="unexpectedly ran sparse"):
        assert_stable_trace(trace, {}, {}, {}, require_sparse=False)
    trace["sparse_search_ran"] = False
    with pytest.raises(EvaluationError, match="did not run sparse"):
        assert_stable_trace(trace, {}, {}, {}, require_sparse=True)


def test_missing_trace_becomes_safe_invalid_case_diagnostic():
    with pytest.raises(EvaluationError, match="missing or invalid"):
        assert_stable_trace(None, {}, {}, {}, require_sparse=True)
    assert _trace_lists(None) == {
        "dense_chunk_ids": [],
        "sparse_chunk_ids": [],
        "fused_chunk_ids": [],
    }
    summary = evaluate_cases(
        [
            {
                "case_id": "missing-trace",
                "valid": False,
                "relevant_doc_ids": {"doc-a"},
                "ranked_doc_ids": [],
            }
        ]
    )
    assert summary["eligible_count"] == 0
    assert summary["invalid_count"] == 1
    assert summary["recall_at_k"] is None


def test_paired_case_statuses_are_hand_computed_and_unlabeled_cases_excluded():
    def case(case_id, relevant, ranked):
        return {
            "case_id": case_id,
            "valid": True,
            "relevant_doc_ids": relevant,
            "ranked_doc_ids": ranked,
        }

    dense = [
        case("loss", ["a"], ["a"]),
        case("tie", ["b"], ["x"]),
        case("win", ["c"], ["x"]),
        case("unlabeled", [], []),
    ]
    hybrid = [
        case("loss", ["a"], ["x"]),
        case("tie", ["b"], ["x"]),
        case("win", ["c"], ["c"]),
        case("unlabeled", [], ["anything"]),
    ]
    paired = compare_paired_cases(dense, hybrid)
    assert paired["recall_at_k"] == {
        "denominator": 3,
        "excluded_case_ids": ["unlabeled"],
        "loss": {"count": 1, "case_ids": ["loss"]},
        "tie": {"count": 1, "case_ids": ["tie"]},
        "win": {"count": 1, "case_ids": ["win"]},
    }
    assert paired["mrr_at_k"]["loss"]["case_ids"] == ["loss"]
    assert paired["mrr_at_k"]["tie"]["case_ids"] == ["tie"]
    assert paired["mrr_at_k"]["win"]["case_ids"] == ["win"]


def test_production_chunking_keeps_manifest_identity_and_uses_chunk_ordinal():
    corpus = [
        {
            "doc_id": "doc-a",
            "revision": "r1",
            "content": "One. " * 150,
            "source_domain": "example.test",
            "source_url": "https://example.test/a",
        }
    ]
    chunks = _chunk_corpus(corpus)
    assert len(chunks) > 1
    assert [chunk["chunk_index"] for chunk in chunks] == list(range(len(chunks)))
    assert all(chunk["doc_id"] == "doc-a" and chunk["revision"] == "r1" for chunk in chunks)
    assert len({chunk["chunk_id"] for chunk in chunks}) == len(chunks)


def test_production_chunking_uses_legal_content_type():
    base = {
        "doc_id": "doc-legal",
        "revision": "r1",
        "content": "legal text " * 70,
        "source_domain": "example.test",
        "source_url": "https://example.test/legal",
    }

    default_chunks = _chunk_corpus([{**base, "content_type": "pdf_gov"}])
    legal_chunks = _chunk_corpus([{**base, "content_type": "legal_text"}])

    assert len(legal_chunks) < len(default_chunks)
    assert all(chunk["doc_id"] == "doc-legal" for chunk in legal_chunks)


def test_collection_guard_refuses_user_collection_and_generates_safe_name():
    with pytest.raises(EvaluationError, match="must not equal"):
        safe_collection_name("a" * 64, "private", "private")
    assert safe_collection_name("abcdef0123456789" + "0" * 48, user_collection="private") == (
        "retrieval_eval_abcdef0123456789"
    )


def test_manifest_gate_rejects_unresolved_or_non_immutable_model_revisions():
    with pytest.raises(EvaluationError, match="immutable"):
        validate_manifest(
            {
                "model_revisions": {
                    "status": "resolved",
                    "models": {"embedding": "main", "reranker": "a" * 40},
                },
                "retrieval_and_index_config": json.loads(
                    (Path(__file__).parents[1] / "eval" / "retrieval-manifest.json").read_text()
                )["retrieval_and_index_config"],
                "corpus": {"sha256": "a" * 64},
                "pilot_cases": {"sha256": "b" * 64},
                "approval_gate": {"labels_status": "approved", "scoring_enabled": True},
                "run_ready": True,
            }
        )


def test_manifest_readiness_blockers_precede_frozen_config_drift():
    manifest = {
        "model_revisions": {
            "status": "unresolved",
            "models": {"embedding": "main", "reranker": "b" * 40},
        },
        "retrieval_and_index_config": {"fusion": {"k": 999}},
        "corpus": {"sha256": "a" * 64},
        "pilot_cases": {"sha256": "b" * 64},
        "approval_gate": {"labels_status": "approved", "scoring_enabled": True},
        "run_ready": True,
    }

    with pytest.raises(EvaluationError, match="immutable embedding/reranker model revisions"):
        validate_manifest(manifest)


def test_frozen_inputs_check_file_hash_content_hash_and_case_document_ids(tmp_path):
    content = "synthetic fixture"
    corpus = [
        {
            "doc_id": "doc-a",
            "revision": "r1",
            "content": content,
            "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
        }
    ]
    cases = [
        {
            "id": f"case-{i}",
            "group": f"group-{i}",
            "question": f"Question {i}?",
            "label_version": "labels-v1",
            "revision": "fixtures-v1",
            "review_status": "approved",
            "relevant_doc_ids": ["doc-a"] if i == 0 else [],
        }
        for i in range(12)
    ]
    corpus_raw = "".join(json.dumps(doc) + "\n" for doc in corpus).encode()
    cases_raw = "".join(json.dumps(case) + "\n" for case in cases).encode()
    (tmp_path / "corpus.jsonl").write_bytes(corpus_raw)
    (tmp_path / "cases.jsonl").write_bytes(cases_raw)
    manifest = {
        "label_version": "labels-v1",
        "revision": "fixtures-v1",
        "corpus": {
            "path": "corpus.jsonl",
            "count": 1,
            "sha256": hashlib.sha256(corpus_raw).hexdigest(),
        },
        "pilot_cases": {
            "path": "cases.jsonl",
            "count": 12,
            "sha256": hashlib.sha256(cases_raw).hexdigest(),
            "groups": {
                "group-0": 1,
                **{f"group-{i}": 1 for i in range(1, 12)},
            },
        },
    }

    documents, loaded_cases = _read_frozen_inputs(tmp_path / "manifest.json", manifest)
    assert len(documents) == 1
    assert len(loaded_cases) == 12

    cases[0]["relevant_doc_ids"] = ["missing"]
    cases_raw = "".join(json.dumps(case) + "\n" for case in cases).encode()
    (tmp_path / "cases.jsonl").write_bytes(cases_raw)
    manifest["pilot_cases"]["sha256"] = hashlib.sha256(cases_raw).hexdigest()
    with pytest.raises(EvaluationError, match="document IDs"):
        _read_frozen_inputs(tmp_path / "manifest.json", manifest)

    corpus[0]["content"] = "modified"
    corpus_raw = "".join(json.dumps(doc) + "\n" for doc in corpus).encode()
    (tmp_path / "corpus.jsonl").write_bytes(corpus_raw)
    manifest["corpus"]["sha256"] = hashlib.sha256(corpus_raw).hexdigest()
    cases[0]["relevant_doc_ids"] = []
    cases_raw = "".join(json.dumps(case) + "\n" for case in cases).encode()
    (tmp_path / "cases.jsonl").write_bytes(cases_raw)
    manifest["pilot_cases"]["sha256"] = hashlib.sha256(cases_raw).hexdigest()
    with pytest.raises(EvaluationError, match="content hash mismatch"):
        _read_frozen_inputs(tmp_path / "manifest.json", manifest)
