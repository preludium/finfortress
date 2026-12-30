import json
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from api.routes.query import _build_result, _reset_input, query, query_stream
from api.schemas import QueryRequest, QueryResponse
from agent.state import INITIAL_STATE
from api.main import app
from scripts.synthetic_demo import build_synthetic_graph


def test_reset_input_drops_history_and_previous_request_values():
    first = _reset_input("first")
    first["context"].append("old context")
    second = _reset_input("second")

    assert second["question"] == "second"
    assert "history" not in second
    assert second["answer"] is None
    assert second["context"] == []
    assert second["context"] is not first["context"]
    assert set(second) == set(INITIAL_STATE) - {"history"}


def test_build_result_serializes_defaults_and_thread_id():
    response = QueryResponse.model_validate(
        _build_result(
            {
                "answer": "Odpowiedź",
                "citations": [
                    {"source": "example", "author": "A", "url": "u", "title": "T", "date": "2026"}
                ],
            },
            "thread-1",
        )
    )

    assert response.answer == "Odpowiedź"
    assert response.citations[0].source == "example"
    assert response.citations[0].evidence_id is None
    assert response.avg_grade == 0.0
    assert response.decision is None
    assert response.thread_id == "thread-1"


class FakeAgent:
    def __init__(self):
        self.calls = []
        self.output = {
            "answer": "Kurs średni NBP: 4.0 PLN za 1 USD.",
            "citations": [
                {
                    "source": "NBP",
                    "author": "NBP",
                    "url": "https://example.test/rate",
                    "title": "Tabela A",
                    "date": "2026-12-28",
                    "evidence_id": "nbp:A:USD:2026-12-28:TEST",
                }
            ],
            "query_type": "factual",
            "decision": {"action": "answer", "reason": None},
            "confidence": "high",
        }

    async def ainvoke(self, state, config):
        self.calls.append((state, config))
        return self.output

    async def astream(self, state, config, stream_mode):
        self.calls.append((state, config, stream_mode))
        yield {"classify": {"query_type": "factual", "needs_live_data": False}}
        yield {"generate": self.output}


@pytest.mark.asyncio
async def test_query_preserves_supplied_thread_identifier():
    agent = FakeAgent()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(agent=agent)))

    result = await query(QueryRequest(question="Pytanie", thread_id="thread-42"), request)

    serialized = QueryResponse.model_validate(result)
    assert serialized.thread_id == "thread-42"
    assert serialized.decision == "answer"
    assert serialized.citations[0].evidence_id == "nbp:A:USD:2026-12-28:TEST"
    assert agent.calls[0][1] == {"configurable": {"thread_id": "thread-42"}}
    assert agent.calls[0][0]["question"] == "Pytanie"
    assert agent.calls[0][0]["required_facts"] == []
    assert agent.calls[0][0]["evidence"] == []
    assert agent.calls[0][0]["decision"] is None
    assert agent.calls[0][0]["as_of"]


@pytest.mark.asyncio
async def test_reused_query_thread_receives_fresh_turn_state():
    agent = FakeAgent()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(agent=agent)))

    await query(QueryRequest(question="Pierwsze", thread_id="same"), request)
    await query(QueryRequest(question="Drugie", thread_id="same"), request)

    first, second = [call[0] for call in agent.calls]
    assert first["question"] == "Pierwsze"
    assert second["question"] == "Drugie"
    for state in (first, second):
        assert state["required_facts"] == []
        assert state["evidence"] == []
        assert state["decision"] is None
        assert state["as_of"]


@pytest.mark.asyncio
async def test_stream_emits_serialized_result_with_thread_identifier():
    agent = FakeAgent()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(agent=agent)))

    response = await query_stream(QueryRequest(question="Pytanie", thread_id="thread-7"), request)
    events = [
        json.loads(line.removeprefix("data: "))
        for line in [
            item
            async for item in response.body_iterator
            if item.strip() and item.strip() != "data: [DONE]"
        ]
    ]

    result_event = next(event for event in events if event["node"] == "result")
    assert result_event["thread_id"] == "thread-7"
    assert result_event["decision"] == "answer"
    assert result_event["citations"][0]["evidence_id"] == "nbp:A:USD:2026-12-28:TEST"
    assert agent.calls[0][1] == {"configurable": {"thread_id": "thread-7"}}


@pytest.mark.asyncio
async def test_stream_failure_emits_terminal_error_and_done():
    class BrokenAgent(FakeAgent):
        async def astream(self, state, config, stream_mode):
            raise RuntimeError("private provider details")
            yield

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(agent=BrokenAgent())))
    response = await query_stream(QueryRequest(question="Pytanie"), request)
    frames = [item async for item in response.body_iterator]

    assert frames[-2] == 'data: {"node": "error", "message": "Internal error"}\n\n'
    assert frames[-1] == "data: [DONE]\n\n"


@pytest.mark.asyncio
async def test_synthetic_stream_uses_real_graph_for_all_three_decisions(monkeypatch):
    graph = await build_synthetic_graph()
    monkeypatch.setattr(app.state, "agent", graph, raising=False)
    monkeypatch.setattr(app.state, "synthetic_demo", True, raising=False)
    cases = (
        ("Jaki jest najnowszy kurs USD?", "answer"),
        ("Jaki jest mój limit IKZE w 2026 roku?", "clarify"),
        ("Jaki był kurs USD dnia 2026-12-20?", "abstain"),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for question, expected in cases:
            response = await client.post("/query/stream", json={"question": question})
            assert response.status_code == 200
            frames = [
                json.loads(line.removeprefix("data: "))
                for line in response.text.splitlines()
                if line.startswith("data: ") and line != "data: [DONE]"
            ]
            assert response.text.endswith("data: [DONE]\n\n")
            result = next(event for event in frames if event["node"] == "result")
            assert result["decision"] == expected

            if expected == "answer":
                assert result["answer"].startswith("SIMULATED DEMO FIGURE")
                assert "NBP" not in result["answer"]
                assert result["citations"][0]["source"] == "SIMULATED (synthetic demo)"
                assert result["citations"][0]["url"] == "https://synthetic-rate.invalid/usd"
            elif expected == "clarify":
                assert "działalność gospodarczą" in result["answer"]
            else:
                assert not any(character.isdigit() for character in result["answer"])


def test_query_request_rejects_invalid_question():
    with pytest.raises(ValueError):
        QueryRequest(question="x")
