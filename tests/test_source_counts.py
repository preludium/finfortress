from dataclasses import dataclass

from ingest.utils.source_counts import get_source_counts


@dataclass
class Point:
    payload: dict


class FakeQdrantClient:
    def __init__(self):
        self.pages = [
            (
                [
                    Point({"url": "https://small.example/a"}),
                    Point({"url": "https://large.example/a"}),
                ],
                "next",
            ),
            (
                [
                    Point({"url": "https://large.example/b"}),
                    Point({"source": "local_pdfs"}),
                    Point({"source": "local_pdfs"}),
                ],
                None,
            ),
        ]

    def scroll(self, collection, limit, offset, with_payload, with_vectors):
        return self.pages[0 if offset is None else 1]


class MissingCollectionError(Exception):
    status_code = 404


class MissingCollectionClient:
    def scroll(self, collection, limit, offset, with_payload, with_vectors):
        raise MissingCollectionError


def test_source_counts_group_and_order_domains():
    assert get_source_counts(FakeQdrantClient(), "polish_finance") == [
        {"domain": "large.example", "documents": 2, "chunks": 2},
        {"domain": "local_pdfs", "documents": 1, "chunks": 2},
        {"domain": "small.example", "documents": 1, "chunks": 1},
    ]


def test_source_counts_returns_empty_for_missing_collection():
    assert get_source_counts(MissingCollectionClient(), "missing") == []
