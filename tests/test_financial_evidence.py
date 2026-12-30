from datetime import datetime, timezone
from typing import cast

from agent.graph import MAX_REWRITES, _route_after_grade
from agent.nodes.generate import build_generate_node
from agent.nodes.fetch_live import build_fetch_live_node
from agent.state import AgentState, INITIAL_STATE
from agent.tools.calculator import ike_ikze_limits


def test_unsupported_limit_year_does_not_inherit_another_year():
    result = ike_ikze_limits(2027)

    assert "ike_limit" not in result
    assert result.get("note")


def test_nbp_outage_is_unavailable_evidence_and_routes_to_scoped_refusal(monkeypatch):
    from agent.tools import nbp_rates

    now = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(
        nbp_rates,
        "fetch_nbp_rate",
        lambda code, requested_date=None, *, clock, as_of=None: {
            "status": "unavailable",
            "rate": None,
            "fetched_at": now,
            "error": "offline",
        },
    )
    fetch_live = build_fetch_live_node(
        clock=lambda: now,
    )
    fetched = fetch_live(
        cast(
            AgentState,
            {
                **INITIAL_STATE,
                "question": "Jaki jest kurs USD?",
                "needs_live_data": True,
                "required_facts": [{"kind": "usd_mid", "mode": "latest", "requested_date": None}],
            },
        )
    )

    assert fetched["evidence"][0]["status"] == "unavailable"
    assert fetched["evidence"][0]["fact"] is None
    assert fetched["evidence"][0]["source"] is None
    assert "USD: niedostępny" in fetched["live_data"]
    outage_state = cast(
        AgentState,
        {
            **INITIAL_STATE,
            "required_facts": [{"kind": "usd_mid", "mode": "latest", "requested_date": None}],
            **fetched,
        },
    )
    assert _route_after_grade(outage_state) == "generate"
    refused = build_generate_node()(outage_state)
    assert refused["give_up"] is True
    assert not any(character.isdigit() for character in refused["answer"])


def test_unavailable_nbp_evidence_routes_to_fallback():
    route_state = cast(
        AgentState,
        {
            **INITIAL_STATE,
            "evidence": [
                {
                    "evidence_id": "nbp:A:USD:2026-12-28:synthetic",
                    "required_fact": {
                        "kind": "usd_mid",
                        "mode": "latest",
                        "requested_date": None,
                    },
                    "status": "unavailable",
                    "fact": None,
                    "source": None,
                }
            ],
            "needs_rewrite": True,
            "rewrite_count": MAX_REWRITES,
            "avg_grade": 0.0,
        },
    )
    assert _route_after_grade(route_state) == "fallback"
