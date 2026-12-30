import json
from pathlib import Path
from types import SimpleNamespace

from langchain_core.documents import Document
from qdrant_client import QdrantClient

from ingest import embed_and_store
from ingest.embed_and_store import _chunk_id, _records_to_documents
from ingest.utils.hasher import chunk_hash, legacy_chunk_hash


def test_manifest_identity_is_preserved_and_chunk_identity_is_repeatable():
    record = {
        "url": "https://example.test/doc",
        "doc_id": "manifest-doc",
        "revision": "manifest-r2",
        "page_content": "private body",
    }
    doc = _records_to_documents([record])[0]
    assert doc.metadata["doc_id"] == "manifest-doc"
    assert doc.metadata["revision"] == "manifest-r2"

    first = _chunk_id(doc.metadata["doc_id"], doc.metadata["revision"], 0)
    assert first == _chunk_id("manifest-doc", "manifest-r2", 0)
    assert first != _chunk_id("manifest-doc", "manifest-r3", 0)
    assert first != _chunk_id("manifest-doc", "manifest-r2", 1)
    assert "private body" not in first


def test_legacy_identity_uses_canonical_url_and_content_revision():
    docs = _records_to_documents(
        [
            {"url": "HTTPS://Example.Test/a#section", "page_content": "body one"},
            {"url": "https://example.test/a", "page_content": "body one"},
            {"url": "https://example.test/a", "page_content": "body two"},
        ]
    )
    assert docs[0].metadata["doc_id"] == docs[1].metadata["doc_id"]
    assert docs[0].metadata["revision"] == docs[1].metadata["revision"]
    assert docs[0].metadata["revision"] != docs[2].metadata["revision"]
    assert docs[0].metadata["doc_id"].startswith("legacy-url-sha256-")
    assert "body one" not in docs[0].metadata["doc_id"]


def test_source_url_fallback_uses_same_canonical_document_identity():
    docs = _records_to_documents(
        [
            {"source_url": "HTTPS://Example.Test/a#one", "page_content": "body"},
            {"url": "https://example.test/a", "page_content": "body"},
        ]
    )
    assert docs[0].metadata["doc_id"] == docs[1].metadata["doc_id"]


def test_source_url_is_used_for_chunk_dedup_identity(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"source_url":"https://example.test/doc","doc_id":"manifest-doc",'
        '"revision":"manifest-r1","page_content":"chunk body"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(
                page_content=docs[0].page_content, metadata={**docs[0].metadata, "chunk_index": 0}
            )
        ],
    )

    class Embedder:
        def embed_documents(self, texts):
            return [SimpleNamespace(tolist=lambda: [0.0])]

    class Client:
        points = []

        def upsert(self, *, collection_name, points):
            self.points.extend(points)

        def scroll(self, **kwargs):
            return [], None

        def delete(self, **kwargs):
            pass

    client = Client()
    existing_hashes = {chunk_hash("", "manifest-r1", 0, "chunk body")}
    assert (
        embed_and_store.embed_source(
            "source", Embedder(), client, existing_hashes, has_sparse=False
        )
        == 1
    )
    assert client.points[0].payload["content_hash"] == chunk_hash(
        "https://example.test/doc", "manifest-r1", 0, "chunk body"
    )


def test_revision_hash_serialization_is_unambiguous():
    assert chunk_hash("ab", "c", 1, "body") != chunk_hash("a", "bc", 1, "body")


def test_synthetic_corpus_record_uses_content_without_duplicate_metadata():
    corpus_path = Path(__file__).parents[1] / "eval" / "corpus.jsonl"
    record = json.loads(corpus_path.read_text(encoding="utf-8").splitlines()[0])

    doc = _records_to_documents([record])[0]

    assert doc.metadata["doc_id"] == record["doc_id"]
    assert doc.metadata["revision"] == record["revision"]
    assert doc.page_content == record["content"]
    assert "content" not in doc.metadata
    for field in (
        "source_url",
        "source_domain",
        "effective_date",
        "publication_date",
        "rights",
        "content_sha256",
    ):
        assert doc.metadata[field] == record[field]


def test_chunk_ids_are_unique_for_duplicate_chunk_ordinals():
    ids = {_chunk_id("doc", "r1", index) for index in (0, 1, 2)}
    assert len(ids) == 3


def test_embed_source_deduplicates_same_revision_and_stores_new_revision(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"url":"https://example.test/doc","doc_id":"manifest-doc",'
        '"revision":"manifest-r1","page_content":"chunk body"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(
                page_content=docs[0].page_content, metadata={**docs[0].metadata, "chunk_index": 0}
            )
        ],
    )

    class Embedder:
        def embed_documents(self, texts):
            return [SimpleNamespace(tolist=lambda: [0.0])]

    class Client:
        points = []

        def upsert(self, *, collection_name, points):
            self.points.extend(points)

        def scroll(self, **kwargs):
            return [], None

        def delete(self, **kwargs):
            pass

    client = Client()
    existing_hashes = set()
    embed_and_store.embed_source("source", Embedder(), client, existing_hashes, has_sparse=False)
    payload = client.points[0].payload
    expected_hash = embed_and_store.chunk_hash(
        "https://example.test/doc", "manifest-r1", 0, "chunk body"
    )
    assert payload["doc_id"] == "manifest-doc"
    assert payload["revision"] == "manifest-r1"
    assert payload["chunk_id"] == _chunk_id("manifest-doc", "manifest-r1", 0)
    assert payload["content_hash"] == expected_hash
    assert existing_hashes == {expected_hash}

    assert (
        embed_and_store.embed_source(
            "source", Embedder(), client, existing_hashes, has_sparse=False
        )
        == 0
    )
    assert len(client.points) == 1

    source.write_text(
        '{"url":"https://example.test/doc","doc_id":"manifest-doc",'
        '"revision":"manifest-r2","page_content":"chunk body"}\n',
        encoding="utf-8",
    )
    assert (
        embed_and_store.embed_source(
            "source", Embedder(), client, existing_hashes, has_sparse=False
        )
        == 1
    )
    assert len(client.points) == 2
    r2 = client.points[1].payload
    assert r2["chunk_id"] == _chunk_id("manifest-doc", "manifest-r2", 0)
    assert r2["content_hash"] != expected_hash


def test_embed_source_fails_on_ambiguous_legacy_hash(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"url":"https://example.test/doc","doc_id":"manifest-doc",'
        '"revision":"manifest-r1","page_content":"chunk body"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(
                page_content=docs[0].page_content, metadata={**docs[0].metadata, "chunk_index": 0}
            )
        ],
    )

    class Embedder:
        def embed_documents(self, texts):
            raise AssertionError("legacy duplicate must not be embedded")

    class Client:
        def upsert(self, *, collection_name, points):
            raise AssertionError("legacy duplicate must not be inserted")

    existing_hashes = {
        embed_and_store.LEGACY_HASH_PREFIX
        + legacy_chunk_hash("https://example.test/doc", 0, "chunk body")
    }
    import pytest

    with pytest.raises(RuntimeError, match="lacks revision.*migration or rebuild"):
        embed_and_store.embed_source(
            "source", Embedder(), Client(), existing_hashes, has_sparse=False
        )


def test_source_url_only_fails_on_ambiguous_legacy_hash_from_empty_url(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"source_url":"https://example.test/doc","doc_id":"manifest-doc",'
        '"revision":"manifest-r1","page_content":"chunk body"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(
                page_content=docs[0].page_content, metadata={**docs[0].metadata, "chunk_index": 0}
            )
        ],
    )

    class Embedder:
        def embed_documents(self, texts):
            raise AssertionError("legacy duplicate must not be embedded")

    class Client:
        def upsert(self, *, collection_name, points):
            raise AssertionError("legacy duplicate must not be inserted")

    existing_hashes = {embed_and_store.LEGACY_HASH_PREFIX + legacy_chunk_hash("", 0, "chunk body")}
    import pytest

    with pytest.raises(RuntimeError, match="lacks revision.*migration or rebuild"):
        embed_and_store.embed_source(
            "source", Embedder(), Client(), existing_hashes, has_sparse=False
        )


def test_existing_revision_payload_hash_is_migrated_for_dedup():
    url, revision, content = "https://example.test/doc", "r1", "body"
    old_hash = legacy_chunk_hash(url, 0, content)

    class Client:
        def scroll(self, **kwargs):
            assert {
                "content_hash",
                "revision",
                "url",
                "source_url",
                "chunk_index",
                "page_content",
            } <= set(kwargs["with_payload"])
            return (
                [
                    SimpleNamespace(
                        id="old-point",
                        payload={
                            "content_hash": old_hash,
                            "revision": revision,
                            "url": url,
                            "chunk_index": 0,
                            "page_content": content,
                        },
                    )
                ],
                None,
            )

    assert embed_and_store.chunk_hash(url, revision, 0, content) in (
        embed_and_store._load_existing_hashes(Client(), "collection")
    )


def test_changed_revision_is_inserted_for_old_hash_with_revision(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"url":"https://example.test/doc","doc_id":"doc","revision":"r2","page_content":"body"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(page_content="body", metadata={**docs[0].metadata, "chunk_index": 0})
        ],
    )

    class Client:
        def scroll(self, **kwargs):
            return (
                [
                    SimpleNamespace(
                        id="old-point",
                        payload={
                            "content_hash": legacy_chunk_hash(
                                "https://example.test/doc", 0, "body"
                            ),
                            "revision": "r1",
                            "url": "https://example.test/doc",
                            "chunk_index": 0,
                            "page_content": "body",
                            "chunk_id": "old-revision-chunk",
                        },
                    )
                ],
                None,
            )

        def upsert(self, *, collection_name, points):
            self.points = points

        def delete(self, **kwargs):
            pass

    class Embedder:
        def embed_documents(self, texts):
            return [SimpleNamespace(tolist=lambda: [0.0])]

    client = Client()
    existing = embed_and_store._load_existing_hashes(client, "collection")
    assert (
        embed_and_store.embed_source("source", Embedder(), client, existing, has_sparse=False) == 1
    )
    assert client.points[0].payload["revision"] == "r2"


def test_duplicate_chunks_in_file_are_selected_once(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"url":"https://example.test/doc","doc_id":"doc","revision":"r1","page_content":"same"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(page_content="same", metadata={**docs[0].metadata, "chunk_index": 0}),
            Document(page_content="same", metadata={**docs[0].metadata, "chunk_index": 0}),
        ],
    )

    class Embedder:
        def embed_documents(self, texts):
            assert texts == ["same"]
            return [SimpleNamespace(tolist=lambda: [0.0])]

    class Client:
        def upsert(self, *, collection_name, points):
            self.points = points

        def scroll(self, **kwargs):
            return [], None

        def delete(self, **kwargs):
            pass

    client = Client()
    existing = set()
    assert (
        embed_and_store.embed_source("source", Embedder(), client, existing, has_sparse=False) == 1
    )
    assert len(client.points) == 1


def test_hashes_are_recorded_per_successful_batch_and_retry_skips_them(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"url":"https://example.test/doc","doc_id":"doc","revision":"r1","page_content":"body"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(page_content=content, metadata={**docs[0].metadata, "chunk_index": index})
            for index, content in enumerate(("first", "second"))
        ],
    )

    class Embedder:
        calls = []

        def embed_documents(self, texts):
            self.calls.append(texts)
            return [SimpleNamespace(tolist=lambda: [0.0]) for _ in texts]

    class Client:
        def __init__(self):
            self.points = []
            self.fail_second_upsert = True

        def upsert(self, *, collection_name, points):
            if self.fail_second_upsert and len(self.points) == 1:
                self.fail_second_upsert = False
                raise RuntimeError("second batch failed")
            self.points.extend(points)

        def scroll(self, **kwargs):
            return [], None

        def delete(self, **kwargs):
            pass

    import pytest

    client = Client()
    existing_hashes = set()
    first_hash = chunk_hash("https://example.test/doc", "r1", 0, "first")
    second_hash = chunk_hash("https://example.test/doc", "r1", 1, "second")

    with pytest.raises(RuntimeError, match="second batch failed"):
        embed_and_store.embed_source(
            "source", Embedder(), client, existing_hashes, batch_size=1, has_sparse=False
        )

    assert existing_hashes == {first_hash}
    assert [point.payload["content_hash"] for point in client.points] == [first_hash]

    assert (
        embed_and_store.embed_source(
            "source", Embedder(), client, existing_hashes, batch_size=1, has_sparse=False
        )
        == 1
    )
    assert Embedder.calls == [["first", "second"], ["second"]]
    assert existing_hashes == {first_hash, second_hash}
    assert [point.payload["content_hash"] for point in client.points] == [first_hash, second_hash]


def test_legacy_inventory_marks_point_without_revision():
    url, content = "https://example.test/doc", "body"

    class Client:
        def scroll(self, **kwargs):
            return (
                [
                    SimpleNamespace(
                        payload={
                            "content_hash": legacy_chunk_hash(url, 0, content),
                            "url": url,
                            "chunk_index": 0,
                            "page_content": content,
                        }
                    )
                ],
                None,
            )

    hashes = embed_and_store._load_existing_hashes(Client(), "collection")
    assert embed_and_store.LEGACY_HASH_PREFIX + legacy_chunk_hash(url, 0, content) in hashes


def test_new_revision_retires_only_old_chunks_for_same_document(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"url":"https://example.test/doc","doc_id":"doc-a","revision":"r2",'
        '"page_content":"new text"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(
                page_content=docs[0].page_content, metadata={**docs[0].metadata, "chunk_index": 0}
            )
        ],
    )

    class Client:
        def __init__(self):
            self.points = [
                SimpleNamespace(id="old-a", payload={"doc_id": "doc-a", "chunk_id": "a-r1"}),
                SimpleNamespace(id="other", payload={"doc_id": "doc-b", "chunk_id": "b-r1"}),
            ]

        def upsert(self, *, collection_name, points):
            self.points.extend(points)

        def scroll(self, **kwargs):
            if "scroll_filter" not in kwargs:
                return self.points, None
            doc_id = kwargs["scroll_filter"].must[0].match.value
            return [point for point in self.points if point.payload["doc_id"] == doc_id], None

        def delete(self, *, collection_name, points_selector):
            removed = set(points_selector.points)
            self.points = [point for point in self.points if point.id not in removed]

    class Embedder:
        def embed_documents(self, texts):
            return [SimpleNamespace(tolist=lambda: [0.0])]

    client = Client()
    existing_hashes = set()
    assert (
        embed_and_store.embed_source(
            "source", Embedder(), client, existing_hashes, has_sparse=False
        )
        == 1
    )
    assert [point.id for point in client.points] == ["other", client.points[-1].id]
    assert client.points[-1].payload["revision"] == "r2"

    inserted = len(client.points)
    assert (
        embed_and_store.embed_source(
            "source", Embedder(), client, existing_hashes, has_sparse=False
        )
        == 0
    )
    assert len(client.points) == inserted


def test_revision_cleanup_waits_until_all_upserts_succeed(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"url":"https://example.test/doc","doc_id":"doc-a","revision":"r2",'
        '"page_content":"new text"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(
                page_content=docs[0].page_content, metadata={**docs[0].metadata, "chunk_index": 0}
            )
        ],
    )

    class Client:
        def __init__(self):
            self.points = [
                SimpleNamespace(id="old-a", payload={"doc_id": "doc-a", "chunk_id": "a-r1"})
            ]

        def upsert(self, *, collection_name, points):
            raise RuntimeError("upsert failed")

        def scroll(self, **kwargs):
            raise AssertionError("must not retire points after failed upsert")

        def delete(self, *, collection_name, points_selector):
            raise AssertionError("must not delete after failed upsert")

    class Embedder:
        def embed_documents(self, texts):
            return [SimpleNamespace(tolist=lambda: [0.0])]

    import pytest

    client = Client()
    with pytest.raises(RuntimeError, match="upsert failed"):
        embed_and_store.embed_source("source", Embedder(), client, set(), has_sparse=False)
    assert [point.id for point in client.points] == ["old-a"]


def test_fresh_in_memory_qdrant_collection_uses_valid_distance():
    client = QdrantClient(":memory:")
    try:
        embed_and_store._ensure_collection(client, "synthetic")
        info = client.get_collection("synthetic")
        assert info.config.params.vectors.distance.name == embed_and_store.VECTOR_DISTANCE.upper()
    finally:
        client.close()


def test_in_memory_qdrant_retires_old_revision_and_keeps_other_document(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"url":"https://example.test/a","doc_id":"doc-a","revision":"r2","page_content":"new"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(
                page_content=docs[0].page_content, metadata={**docs[0].metadata, "chunk_index": 0}
            )
        ],
    )

    client = QdrantClient(":memory:")
    try:
        embed_and_store._ensure_collection(client, "synthetic")
        client.upsert(
            collection_name="synthetic",
            points=[
                embed_and_store.PointStruct(
                    id="00000000-0000-0000-0000-000000000001",
                    vector=[0.0] * embed_and_store.EMBED_DIM,
                    payload={
                        "doc_id": "doc-a",
                        "revision": "r1",
                        "chunk_id": "old-a",
                        "url": "https://example.test/a",
                        "chunk_index": 0,
                        "page_content": "old",
                        "content_hash": chunk_hash("https://example.test/a", "r1", 0, "old"),
                    },
                ),
                embed_and_store.PointStruct(
                    id="00000000-0000-0000-0000-000000000002",
                    vector=[0.0] * embed_and_store.EMBED_DIM,
                    payload={
                        "doc_id": "doc-b",
                        "revision": "r1",
                        "chunk_id": "other",
                        "url": "https://example.test/b",
                        "chunk_index": 0,
                        "page_content": "other",
                        "content_hash": chunk_hash("https://example.test/b", "r1", 0, "other"),
                    },
                ),
            ],
        )

        class Embedder:
            def embed_documents(self, texts):
                assert texts == ["new"]
                return [SimpleNamespace(tolist=lambda: [0.0] * embed_and_store.EMBED_DIM)]

        hashes = embed_and_store._load_existing_hashes(client, "synthetic")
        old_hash = chunk_hash("https://example.test/a", "r1", 0, "old")
        embed_and_store.embed_source(
            "source", Embedder(), client, hashes, collection="synthetic", has_sparse=False
        )

        stored, _ = client.scroll(collection_name="synthetic", with_payload=True, limit=10)
        assert {(point.payload["doc_id"], point.payload["revision"]) for point in stored} == {
            ("doc-a", "r2"),
            ("doc-b", "r1"),
        }
        assert old_hash not in hashes
    finally:
        client.close()


def test_same_document_cannot_have_multiple_revisions_in_one_ingest(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"url":"https://example.test/doc","doc_id":"doc-a","revision":"r1",'
        '"page_content":"old"}\n'
        '{"url":"https://example.test/doc","doc_id":"doc-a","revision":"r2",'
        '"page_content":"new"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(page_content=doc.page_content, metadata={**doc.metadata, "chunk_index": index})
            for index, doc in enumerate(docs)
        ],
    )

    class Client:
        def upsert(self, **kwargs):
            raise AssertionError("mixed revisions must fail before writing")

    import pytest

    with pytest.raises(ValueError, match="multiple revisions"):
        embed_and_store.embed_source("source", None, Client(), set(), has_sparse=False)


def test_missing_document_url_skips_revision_cleanup(monkeypatch, tmp_path):
    source = tmp_path / "source.jsonl"
    source.write_text(
        '{"doc_id":"doc-a","revision":"r2","page_content":"new"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_and_store, "RAW_DIR", tmp_path)
    monkeypatch.setattr(
        embed_and_store,
        "chunk_documents",
        lambda docs: [
            Document(
                page_content=docs[0].page_content, metadata={**docs[0].metadata, "chunk_index": 0}
            )
        ],
    )

    class Client:
        def upsert(self, **kwargs):
            pass

        def scroll(self, **kwargs):
            raise AssertionError("missing URL must prevent cleanup")

        def delete(self, **kwargs):
            raise AssertionError("missing URL must prevent cleanup")

    class Embedder:
        def embed_documents(self, texts):
            return [SimpleNamespace(tolist=lambda: [0.0])]

    embed_and_store.embed_source("source", Embedder(), Client(), set(), has_sparse=False)
