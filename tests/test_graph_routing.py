from typing import cast

from datetime import datetime, timezone

import pytest

from agent.graph import (
    GRADE_THRESHOLD,
    MAX_REWRITES,
    _reset_turn,
    _route_after_classify,
    _route_after_grade,
)
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from agent.nodes.fallback import fallback
from agent.state import AgentState, INITIAL_STATE, new_turn_state


def make_state(**overrides: object) -> AgentState:
    return cast(AgentState, {**INITIAL_STATE, **overrides})


def test_profile_updates_bypass_retrieval():
    assert _route_after_classify(make_state(query_type="profile_update")) == "profile_suggest"
    assert _route_after_classify(make_state(query_type="factual")) == "fetch_live"


def test_reset_turn_converts_injected_instants_across_warsaw_new_year():
    old = make_state(
        question="Nowe pytanie",
        as_of="2026-12-31",
        required_facts=[{"kind": "usd_mid", "mode": "exact", "requested_date": None}],
        evidence=[
            {"evidence_id": "old", "required_fact": {}, "status": "ok", "fact": {}, "source": {}}
        ],
        decision={"action": "answer", "reason": None},
        history=[{"question": "Poprzednie", "answer": "Historia"}],
    )

    before_midnight = _reset_turn(
        old, clock=lambda: datetime(2026, 12, 31, 22, 59, tzinfo=timezone.utc)
    )
    after_midnight = _reset_turn(
        old, clock=lambda: datetime(2026, 12, 31, 23, 1, tzinfo=timezone.utc)
    )

    assert before_midnight["as_of"] == "2026-12-31"
    assert after_midnight["as_of"] == "2027-01-01"
    for reset in (before_midnight, after_midnight):
        assert reset["required_facts"] == []
        assert reset["evidence"] == []
        assert reset["decision"] is None
        assert reset["history"] == old["history"]
        assert reset["question"] == old["question"]


@pytest.mark.asyncio
async def test_compiled_graph_resets_checkpointed_turn_facts():
    async def write_first_turn(state: AgentState) -> dict:
        if state["question"] == "first":
            return {
                "required_facts": [{"kind": "usd_mid", "mode": "latest", "requested_date": None}],
                "evidence": [
                    {
                        "evidence_id": "synthetic-old",
                        "required_fact": {
                            "kind": "usd_mid",
                            "mode": "latest",
                            "requested_date": None,
                        },
                        "status": "ok",
                        "fact": {"mid": "1.0"},
                        "source": {"name": "synthetic"},
                    }
                ],
                "decision": {"action": "answer", "reason": None},
            }
        return {}

    workflow = StateGraph(AgentState)
    workflow.add_node(
        "reset",
        lambda state: _reset_turn(
            state, clock=lambda: datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
        ),
    )
    workflow.add_node("write_first_turn", write_first_turn)
    workflow.add_edge(START, "reset")
    workflow.add_edge("reset", "write_first_turn")
    workflow.add_edge("write_first_turn", END)
    app = workflow.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "synthetic-thread"}}

    first = await app.ainvoke(new_turn_state("first"), config)
    second = await app.ainvoke({"question": "second"}, config)

    assert first["required_facts"]
    assert first["evidence"][0]["evidence_id"] == "synthetic-old"
    assert first["decision"] == {"action": "answer", "reason": None}
    assert second["question"] == "second"
    assert second["required_facts"] == []
    assert second["evidence"] == []
    assert second["decision"] is None


def test_grade_routes_good_context_to_generate():
    assert _route_after_grade(make_state(needs_rewrite=False)) == "generate"


def test_grade_routes_live_or_calculated_results_to_generate():
    assert _route_after_grade(make_state(needs_rewrite=True, live_data="WIRON")) == "generate"
    assert (
        _route_after_grade(make_state(needs_rewrite=True, calc_result="Calculator")) == "generate"
    )


def test_grade_routes_to_rewrite_before_limit():
    assert (
        _route_after_grade(make_state(needs_rewrite=True, rewrite_count=MAX_REWRITES - 1))
        == "rewrite"
    )


def test_grade_at_rewrite_limit_generates_at_threshold():
    assert (
        _route_after_grade(
            make_state(
                needs_rewrite=True,
                rewrite_count=MAX_REWRITES,
                avg_grade=GRADE_THRESHOLD,
            )
        )
        == "generate"
    )


def test_grade_at_rewrite_limit_falls_back_below_threshold():
    state = make_state(
        question="Czy to działa?",
        needs_rewrite=True,
        rewrite_count=MAX_REWRITES,
        avg_grade=GRADE_THRESHOLD - 0.01,
    )
    assert _route_after_grade(state) == "fallback"
    result = fallback(state)
    assert result["give_up"] is True
    assert result["confidence"] == "low"
    assert "Czy to działa?" in result["answer"]
