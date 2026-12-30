import json

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from langgraph.graph import END, START, StateGraph

from agent import graph
from agent.state import AgentState
from api.main import app, startup
from scripts.synthetic_demo import build_synthetic_graph

ENDPOINT = "/v1/chat/completions"


class FakeAgent:
    def __init__(self):
        self.calls = []
        self.output = {"answer": "Odpowiedź"}
        self.error = None

    async def ainvoke(self, state):
        self.calls.append(state)
        if self.error:
            raise self.error
        return self.output


@pytest.fixture
def chat(monkeypatch):
    agent = FakeAgent()
    monkeypatch.setattr(app.state, "chat_agent", agent, raising=False)
    # Do not enter the lifespan, which would load the real models and vector store.
    return TestClient(app), agent


def _request(**overrides):
    return {
        "model": "finfortress",
        "messages": [{"role": "user", "content": "Pytanie"}],
        **overrides,
    }


def _events(response):
    frames = response.text.split("\n\n")
    assert frames[-2:] == ["data: [DONE]", ""]
    assert all(frame.startswith("data: ") for frame in frames[:-2])
    return [json.loads(frame.removeprefix("data: ")) for frame in frames[:-2]]


def test_lists_only_finfortress(chat):
    client, agent = chat
    response = client.get("/v1/models")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "object": "list",
        "data": [{"id": "finfortress", "object": "model", "created": 0, "owned_by": "finfortress"}],
    }
    assert not agent.calls


def test_completion_formats_finance_response_and_handles_malformed_citations(chat):
    client, agent = chat
    agent.output = {
        "answer": "Odpowiedź",
        "citations": [
            {
                "title": "Tabela [A]",
                "url": "https://example.test/rates(1)?a=1&b=2",
                "date": "2026-12-28",
            },
            {"source": "Dokument lokalny", "url": "file:///private/guide.pdf"},
            {"title": "[Fałszywy link](https://evil.test)", "url": "javascript:alert(1)"},
            {"title": "Niepoprawny URL", "url": "https://[example.test", "date": ["bad"]},
            {"title": [], "url": {"url": "https://example.test"}},
            None,
        ],
        "confidence": "high",
        "disclaimer": "To nie jest porada finansowa.",
    }

    response = client.post(ENDPOINT, json=_request())
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    completion = response.json()
    assert completion["id"].startswith("chatcmpl-")
    assert isinstance(completion["created"], int)
    assert completion["object"] == "chat.completion"
    assert completion["model"] == "finfortress"
    assert completion["choices"] == [
        {
            "index": 0,
            "message": {
                "role": "assistant",
                "content": (
                    "Odpowiedź\n\n**Źródła:**\n"
                    r"- [Tabela \[A\]](https://example.test/rates%281%29?a=1&b=2) (data: 2026-12-28)"
                    "\n"
                    "- ` Dokument lokalny `\n"
                    "- ` [Fałszywy link](https://evil.test) `\n"
                    "- ` Niepoprawny URL `\n\n"
                    "**Pewność:** high\n\nTo nie jest porada finansowa."
                ),
            },
            "finish_reason": "stop",
        }
    ]
    assert len(agent.calls) == 1


@pytest.mark.asyncio
async def test_synthetic_chat_completion_is_stateless_and_discloses_simulation(monkeypatch):
    graph_agent = await build_synthetic_graph()
    monkeypatch.setattr(app.state, "chat_agent", graph_agent, raising=False)
    monkeypatch.setattr(app.state, "synthetic_demo", True, raising=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            ENDPOINT,
            json={
                "model": "finfortress",
                "messages": [{"role": "user", "content": "Jaki jest najnowszy kurs USD?"}],
            },
        )

    assert response.status_code == 200
    content = response.json()["choices"][0]["message"]["content"]
    assert "SYNTHETIC DEMO" in content
    assert "Simulated USD rate" in content
    assert "synthetic-rate.invalid" in content
    assert "api.nbp.pl" not in content


def test_advice_replay_preserves_decision_citation_and_disclaimer(chat):
    client, agent = chat
    agent.output = {
        "answer": "Rozważ kilka scenariuszy.",
        "decision": {"action": "answer", "reason": None},
        "citations": [
            {
                "source": "Poradnik",
                "author": "Autor",
                "url": "https://example.test/advice",
                "title": "Poradnik",
                "date": "2026-12-28",
                "evidence_id": "chunk:synthetic",
            }
        ],
        "confidence": "medium",
        "disclaimer": "To nie jest porada finansowa.",
    }

    response = client.post(ENDPOINT, json=_request())

    assert response.status_code == 200
    content = response.json()["choices"][0]["message"]["content"]
    assert "Rozważ kilka scenariuszy." in content
    assert "**Decyzja:** answer" in content
    assert "https://example.test/advice" in content
    assert "2026-12-28" in content
    assert "To nie jest porada finansowa." in content


def test_refusal_replay_does_not_expose_financial_value(chat):
    client, agent = chat
    agent.output = {
        "answer": "Nie mogę udzielić odpowiedzi bez zweryfikowanych danych.",
        "decision": {"action": "abstain", "reason": "missing_evidence"},
        "citations": [],
        "confidence": "low",
        "disclaimer": "To nie jest porada finansowa.",
        "give_up": True,
    }

    response = client.post(ENDPOINT, json=_request())

    assert response.status_code == 200
    content = response.json()["choices"][0]["message"]["content"]
    assert "**Decyzja:** abstain" in content
    assert "4.0" not in content
    assert "To nie jest porada finansowa." in content


def test_uses_latest_question_and_only_five_paired_turns(chat):
    client, agent = chat
    messages = [{"role": "assistant", "content": "orphan"}]
    for i in range(7):
        messages.extend([{"role": "user", "content": f"Pytanie {i}"}])
        messages.extend(
            [
                {"role": "system", "content": "ignored system"},
                {"role": "developer", "content": "ignored developer"},
                {"role": "tool", "content": "ignored tool"},
                {"role": "assistant", "content": f"Odpowiedź {i}"},
            ]
        )
    messages.extend(
        [
            {"role": "user", "content": "unpaired"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "tool-1"}]},
            {"role": "user", "content": "  Najnowsze pytanie  "},
            {"role": "tool", "content": "ignored final message"},
        ]
    )

    first = client.post(
        ENDPOINT,
        json=_request(messages=messages, thread_id="client-thread", tools=[{"type": "function"}]),
    )
    second = client.post(ENDPOINT, json=_request(thread_id="client-thread"))
    assert first.status_code == second.status_code == 200
    first_state, second_state = agent.calls
    assert first_state["question"] == "Najnowsze pytanie"
    assert first_state["history"] == [
        {"question": f"Pytanie {i}", "answer": f"Odpowiedź {i}"} for i in range(2, 7)
    ]
    assert second_state["history"] == []
    assert second_state["question"] == "Pytanie"
    assert second_state["required_facts"] == []
    assert second_state["evidence"] == []
    assert second_state["decision"] is None
    assert second_state["as_of"]


def test_rejects_trailing_assistant_but_ignores_trailing_nonconversational_messages(chat):
    client, agent = chat
    response = client.post(
        ENDPOINT,
        json=_request(
            messages=[
                {"role": "user", "content": "Pytanie"},
                {"role": "assistant", "content": "old replay"},
            ]
        ),
    )
    assert response.status_code == 400
    assert "final conversational message" in response.json()["error"]["message"]
    assert not agent.calls

    response = client.post(
        ENDPOINT,
        json=_request(
            messages=[
                {"role": "user", "content": "Pytanie"},
                {"role": "tool", "content": "ignored"},
                {"role": "system", "content": "ignored"},
            ]
        ),
    )
    assert response.status_code == 200
    assert agent.calls[-1]["question"] == "Pytanie"


def test_uses_only_recent_history_and_truncates_past_answers(chat):
    client, agent = chat
    messages = [
        {"role": "user", "content": []},
        {"role": "assistant", "content": "stale malformed answer"},
    ]
    for i in range(6):
        messages.extend(
            [
                {"role": "user", "content": f"Past question {i}"},
                {"role": "assistant", "content": ("a" * 17000) if i == 5 else f"Answer {i}"},
            ]
        )
    messages.append({"role": "user", "content": "Current question"})
    response = client.post(ENDPOINT, json=_request(messages=messages))
    assert response.status_code == 200
    history = agent.calls[-1]["history"]
    assert [turn["question"] for turn in history] == [f"Past question {i}" for i in range(1, 6)]
    assert history[-1]["answer"] == "a" * 16000


def test_accepts_more_than_128_messages_within_body_limit(chat):
    client, agent = chat
    messages = [{"role": "user", "content": "Earlier question"}] * 129
    messages.append({"role": "user", "content": "Current question"})
    response = client.post(ENDPOINT, json=_request(messages=messages))
    assert response.status_code == 200
    assert agent.calls[-1]["question"] == "Current question"


@pytest.mark.asyncio
async def test_chat_does_not_read_or_write_legacy_checkpoints(monkeypatch, tmp_path):
    async def answer(state: AgentState) -> dict:
        history = state.get("history", [])
        return {
            "answer": f"Historia: {len(history)}",
            "history": [*history, {"question": state["question"], "answer": "Odpowiedź"}],
        }

    workflow = StateGraph(AgentState)
    workflow.add_node("answer", answer)
    workflow.add_edge(START, "answer")
    workflow.add_edge("answer", END)
    monkeypatch.setattr(graph, "build_workflow", lambda: workflow)
    monkeypatch.setattr(graph, "MEMORY_DB", tmp_path / "memory.sqlite")
    monkeypatch.setattr(app.state, "agent", None, raising=False)
    monkeypatch.setattr(app.state, "chat_agent", None, raising=False)
    await startup()
    saver = app.state.agent.checkpointer
    thread_id = "legacy-thread"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for history_length in (0, 1):
                legacy = await client.post(
                    "/query", json={"question": "Pytanie", "thread_id": thread_id}
                )
                assert legacy.status_code == 200
                assert legacy.json()["answer"] == f"Historia: {history_length}"
            before = [saved.config async for saved in saver.alist(None)]
            assert before

            for _ in range(2):
                chat = await client.post(ENDPOINT, json=_request(thread_id=thread_id))
                assert chat.status_code == 200
                assert chat.json()["choices"][0]["message"]["content"] == "Historia: 0"
            assert [saved.config async for saved in saver.alist(None)] == before
    finally:
        await saver.conn.close()


@pytest.mark.parametrize(
    ("overrides", "status"),
    [
        ({"model": "missing"}, 404),
        ({"messages": [{"role": "system", "content": "private input"}]}, 400),
        ({"messages": [{"role": "user", "content": "   "}]}, 400),
        ({"messages": [{"role": "user", "content": "x" * 1001}]}, 400),
        ({"messages": [{"role": "user", "content": [{"type": "image_url"}]}]}, 400),
        ({"n": 2}, 400),
    ],
)
def test_rejects_invalid_chat_before_invoking_agent(chat, overrides, status):
    client, agent = chat
    response = client.post(ENDPOINT, json=_request(**overrides))
    assert response.status_code == status
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    if status == 404:
        assert error["code"] == "model_not_found"
    assert "private input" not in response.text
    assert not agent.calls


@pytest.mark.parametrize(
    ("content", "media_type", "status"),
    [
        (b"not JSON", "application/json", 400),
        (b"{}", "text/plain", 415),
        (b" " * (1024 * 1024 + 1), "application/json", 413),
    ],
)
def test_rejects_invalid_request_body(chat, content, media_type, status):
    client, agent = chat
    response = client.post(ENDPOINT, content=content, headers={"Content-Type": media_type})
    assert response.status_code == status
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert not agent.calls


def test_stream_sends_role_final_content_stop_and_done(chat):
    client, agent = chat
    agent.output["answer"] = "Odpowiedź\nKolejny wiersz"
    response = client.post(ENDPOINT, json=_request(stream=True))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    role, content, stop = _events(response)
    for event in (role, content, stop):
        assert event["id"] == role["id"]
        assert event["created"] == role["created"]
        assert event["model"] == "finfortress"
        assert event["object"] == "chat.completion.chunk"
    assert role["choices"] == [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]
    assert content["choices"] == [
        {
            "index": 0,
            "delta": {"content": "Odpowiedź\nKolejny wiersz"},
            "finish_reason": None,
        }
    ]
    assert stop["choices"] == [{"index": 0, "delta": {}, "finish_reason": "stop"}]
    assert len(agent.calls) == 1


@pytest.mark.parametrize("stream", [False, True])
def test_generation_failure_is_generic(chat, caplog, stream):
    client, agent = chat
    agent.error = RuntimeError("private provider details")
    response = client.post(ENDPOINT, json=_request(stream=stream))
    if stream:
        assert response.status_code == 200
        role, error = _events(response)
        assert role["choices"][0]["delta"] == {"role": "assistant"}
    else:
        assert response.status_code == 500
        error = response.json()
    assert error["error"]["type"] == "server_error"
    assert "private provider details" not in response.text
    assert "private provider details" not in caplog.text
