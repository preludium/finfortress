from types import SimpleNamespace

from agent.nodes import retrieve as retrieve_module
from agent.nodes.retrieve import _weighted_rrf, build_retrieve_node


def test_weighted_rrf_prefers_dense_rank_when_ranks_are_equal():
    assert _weighted_rrf(["dense"], ["sparse"]) == ["dense", "sparse"]


def test_weighted_rrf_can_reward_a_high_sparse_rank_over_a_low_dense_rank():
    dense_ids = ["d1", "d2", "d3", "d4", "d5", "d6", "d7", "d8", "d9", "d10"]
    assert _weighted_rrf(dense_ids, ["d10"])[0] == "d10"


class FakeEmbedder:
    def embed_query(self, query):
        return [0.0]


class FakeClient:
    def __init__(self, dense=(), sparse=(), has_sparse=True):
        self.dense = dense
        self.sparse = sparse
        self.has_sparse = has_sparse
        self.calls = []

    def get_collection(self, collection):
        return SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(sparse_vectors={"bm25": object()} if self.has_sparse else {})
            )
        )

    def query_points(self, **kwargs):
        self.calls.append(kwargs)
        points = self.sparse if kwargs.get("using") == "bm25" else self.dense
        return SimpleNamespace(points=points)


def _point(point_id, chunk_id=None):
    payload = {"page_content": f"text for {point_id}", "chunk_id": chunk_id}
    if chunk_id is None:
        payload.pop("chunk_id")
    return SimpleNamespace(id=point_id, payload=payload)


def _retrieve(monkeypatch, client, question="test"):
    monkeypatch.setattr(retrieve_module, "_load_blog_sources", lambda: set())
    monkeypatch.setattr(
        retrieve_module, "query_to_sparse", lambda query: SimpleNamespace(indices=[1])
    )
    return build_retrieve_node(client, "collection", FakeEmbedder())(
        {"question": question, "query_type": "factual"}
    )


def test_retrieval_trace_deduplicates_stable_chunks_and_captures_fusion(monkeypatch):
    client = FakeClient(
        dense=[
            _point("q1", "doc-a-r1-0"),
            _point("q1-copy", "doc-a-r1-0"),
            _point("q2", "doc-b-r1-0"),
        ],
        sparse=[_point("q3", "doc-c-r1-0"), _point("q2", "doc-b-r1-0")],
    )
    output = _retrieve(monkeypatch, client)
    trace = output["retrieval_trace"]
    assert trace == {
        "dense_chunk_ids": ["doc-a-r1-0", "doc-b-r1-0"],
        "sparse_chunk_ids": ["doc-c-r1-0", "doc-b-r1-0"],
        "fused_chunk_ids": [doc.metadata["chunk_id"] for doc in output["context"]],
        "sparse_search_ran": True,
        "used_fallback_ids": False,
    }
    assert len(output["context"]) == 3
    assert len(client.calls) == 2


def test_retrieval_trace_handles_short_dense_only_and_zero_hit_lists(monkeypatch):
    dense_only = FakeClient(dense=[_point("q1", "doc-a-r1-0")], has_sparse=False)
    output = _retrieve(monkeypatch, dense_only)
    assert output["retrieval_trace"]["dense_chunk_ids"] == ["doc-a-r1-0"]
    assert output["retrieval_trace"]["sparse_chunk_ids"] == []
    assert output["retrieval_trace"]["sparse_search_ran"] is False
    assert output["retrieval_trace"]["fused_chunk_ids"] == ["doc-a-r1-0"]
    assert len(dense_only.calls) == 1

    empty_client = FakeClient()
    empty = _retrieve(monkeypatch, empty_client)
    assert empty["context"] == []
    assert empty["retrieval_trace"] == {
        "dense_chunk_ids": [],
        "sparse_chunk_ids": [],
        "fused_chunk_ids": [],
        "sparse_search_ran": True,
        "used_fallback_ids": False,
    }
    assert len(empty_client.calls) == 2


def test_empty_sparse_query_skips_sparse_search_but_nonempty_zero_hit_runs(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(
        retrieve_module, "query_to_sparse", lambda query: SimpleNamespace(indices=[])
    )
    output = build_retrieve_node(client, "collection", FakeEmbedder(), blog_sources=set())(
        {"question": "test", "query_type": "factual"}
    )
    assert output["retrieval_trace"]["sparse_search_ran"] is False
    assert output["retrieval_trace"]["sparse_chunk_ids"] == []
    assert len(client.calls) == 1

    client = FakeClient()
    monkeypatch.setattr(
        retrieve_module, "query_to_sparse", lambda query: SimpleNamespace(indices=[1])
    )
    output = build_retrieve_node(client, "collection", FakeEmbedder(), blog_sources=set())(
        {"question": "test", "query_type": "factual"}
    )
    assert output["retrieval_trace"]["sparse_search_ran"] is True
    assert output["retrieval_trace"]["sparse_chunk_ids"] == []
    assert len(client.calls) == 2


def test_legacy_points_remain_retrievable_but_trace_marks_fallback(monkeypatch):
    output = _retrieve(
        monkeypatch,
        FakeClient(dense=[_point("q-legacy")], sparse=[_point("q-sparse-legacy")]),
    )
    assert len(output["context"]) == 2
    assert output["retrieval_trace"]["dense_chunk_ids"] == ["legacy-point:q-legacy"]
    assert output["retrieval_trace"]["sparse_chunk_ids"] == ["legacy-point:q-sparse-legacy"]
    assert output["retrieval_trace"]["fused_chunk_ids"] == [
        "legacy-point:q-legacy",
        "legacy-point:q-sparse-legacy",
    ]
    assert output["retrieval_trace"]["used_fallback_ids"] is True


def test_retrieve_logs_counts_without_logging_question(monkeypatch, caplog):
    question = "my private balance is 918273.45 PLN"
    caplog.set_level("INFO", logger=retrieve_module.__name__)

    _retrieve(monkeypatch, FakeClient(), question)

    assert question not in caplog.text
    assert "dense hits: 0" in caplog.text
