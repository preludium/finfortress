from __future__ import annotations

import pytest
from pathlib import Path
from streamlit.testing.v1 import AppTest

from agent.state import new_turn_state
from scripts import demo_runtime
from scripts.synthetic_demo import build_synthetic_graph


@pytest.mark.asyncio
async def test_synthetic_graph_returns_supported_clarification_and_numberless_refusal():
    graph = await build_synthetic_graph()
    cases = (
        ("Jaki jest najnowszy kurs USD?", "answer"),
        ("Jaki jest mój limit IKZE w 2026 roku?", "clarify"),
        ("Jaki był kurs USD dnia 2026-12-20?", "abstain"),
    )
    results = []
    for question, expected in cases:
        result = await graph.ainvoke(
            new_turn_state(question),
            {"configurable": {"thread_id": question}},
        )
        assert result["decision"]["action"] == expected
        results.append(result)

    positive, clarification, refusal = results
    assert positive["decision"]["action"] == "answer"
    assert "2026-12-24" in positive["answer"]
    assert positive["citations"][0]["date"] == "2026-12-24"
    assert clarification["decision"]["action"] == "clarify"
    assert "działalność gospodarczą" in clarification["answer"]
    assert refusal["decision"]["action"] == "abstain"
    assert not any(character.isdigit() for character in refusal["answer"])


@pytest.mark.asyncio
async def test_synthetic_graph_is_stateless_and_uses_simulated_citation():
    graph = await build_synthetic_graph()
    result = await graph.ainvoke(new_turn_state("Jaki jest najnowszy kurs USD?"))

    citation = result["citations"][0]
    assert citation["source"] == "SIMULATED (synthetic demo)"
    assert citation["author"] == "FinFortress synthetic fixture"
    assert citation["url"] == "https://synthetic-rate.invalid/usd"
    assert "NBP" not in citation["source"]
    assert "api.nbp.pl" not in citation["url"]


def test_synthetic_streamlit_startup_does_not_access_private_profile(monkeypatch):
    profile = Path(__file__).resolve().parents[1] / "data" / "user_profile.md"
    original_exists = Path.exists
    original_open = Path.open

    def reject_profile(path, *args, **kwargs):
        if path.resolve() == profile:
            raise AssertionError("synthetic UI accessed private profile")

    def guarded_exists(path):
        reject_profile(path)
        return original_exists(path)

    def guarded_open(path, *args, **kwargs):
        reject_profile(path)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", guarded_exists)
    monkeypatch.setattr(Path, "open", guarded_open)
    monkeypatch.setattr(demo_runtime, "factory", build_synthetic_graph)

    app = AppTest.from_file(str(profile.parents[1] / "app" / "streamlit_app.py")).run()

    assert not app.exception
    assert any("profile storage is not accessed" in item.value for item in app.info)


def test_synthetic_streamlit_positive_answer_is_labelled_simulated(monkeypatch):
    profile = Path(__file__).resolve().parents[1] / "data" / "user_profile.md"
    monkeypatch.setattr(demo_runtime, "factory", build_synthetic_graph)

    app = AppTest.from_file(str(profile.parents[1] / "app" / "streamlit_app.py")).run()
    app.chat_input[0].set_value("Jaki jest najnowszy kurs USD?").run()

    assert not app.exception
    metadata = [caption.value for caption in app.caption]
    answer_metadata = next(caption for caption in metadata if "Confidence:" in caption)
    assert "Source: simulated data" in answer_metadata
    assert "Source: live data" not in answer_metadata
