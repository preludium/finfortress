from typing import cast
from datetime import date
from decimal import Decimal

import pytest
from langchain_core.documents import Document

from agent.graph import _route_after_classify, _route_after_grade
from agent.evidence import (
    add_annual_limit_evidence,
    build_annual_limit_evidence,
    validated_required_evidence,
)
from agent.nodes.classify import classify
from agent.nodes.generate import build_generate_node, clarify
from agent.state import AgentState, INITIAL_STATE


FACT = {"kind": "usd_mid", "mode": "latest", "requested_date": None}
EVIDENCE = {
    "evidence_id": "nbp:A:USD:2026-12-28:TEST",
    "required_fact": FACT,
    "status": "ok",
    "fact": {
        "currency": "USD",
        "mid": "4.0",
        "effective_date": "2026-12-28",
        "table_no": "TEST",
        "fetched_at": "2026-12-28T10:00:00+00:00",
    },
    "source": {
        "source": "NBP",
        "author": "NBP",
        "url": "https://api.nbp.pl/api/exchangerates/rates/A/USD/2026-12-28/",
        "title": "NBP table A TEST",
        "date": "2026-12-28",
    },
}


def state(**updates):
    return cast(
        AgentState,
        {
            **INITIAL_STATE,
            "question": "Jaki jest kurs USD?",
            "as_of": "2026-12-28",
            "required_facts": [FACT],
            **updates,
        },
    )


class Provider:
    def __init__(self, value):
        self.value = value
        self.raw_calls = 0

    def with_structured_output(self, schema, **_kwargs):
        class Structured:
            def invoke(inner, _messages):
                if isinstance(self.value, Exception):
                    raise self.value
                return schema.model_validate(self.value)

        return Structured()

    def invoke(self, _messages):
        self.raw_calls += 1
        return type("Response", (), {"content": "unvalidated answer"})()


class Classifier:
    def with_structured_output(self, schema, **_kwargs):
        class Structured:
            def invoke(inner, _messages):
                return schema.model_validate({"query_type": "factual", "needs_live_data": False})

        return Structured()


def result(*ids):
    return {
        "answer": "Kurs wynosi 4,0 PLN za USD.",
        "citations": [{"evidence_id": item} for item in ids],
        "confidence": "high",
    }


def test_required_fact_routes_to_generate_despite_unrelated_low_grade():
    assert (
        _route_after_grade(state(evidence=[EVIDENCE], avg_grade=0.0, needs_rewrite=True))
        == "generate"
    )


def test_real_shaped_nbp_evidence_passes_validation():
    assert validated_required_evidence([FACT], [EVIDENCE], "2026-12-28") == [EVIDENCE]


def test_unavailable_required_fact_routes_to_fallback_with_high_grade():
    failed = {**EVIDENCE, "status": "stale", "fact": None, "source": None}
    assert (
        _route_after_grade(state(evidence=[failed], avg_grade=1.0, needs_rewrite=False))
        == "generate"
    )


def test_missing_required_evidence_uses_scoped_advice_abstention():
    assert _route_after_grade(state(query_type="advice", evidence=[])) == "generate"
    output = build_generate_node(llm=Provider(ValueError("must not call")))(
        state(query_type="advice", evidence=[])
    )
    assert output["decision"]["action"] == "abstain"
    assert output["give_up"] is True
    assert output["citations"] == []
    assert output["confidence"] == "low"
    assert "Consult a licensed financial advisor" in output["disclaimer"]
    assert "4.0" not in output["answer"]
    assert "9.0" not in output["answer"]


def test_conflicting_evidence_abstains():
    conflict = {
        **EVIDENCE,
        "evidence_id": "conflict",
        "fact": {**EVIDENCE["fact"], "mid": "5.0"},
    }
    provider = Provider(result(EVIDENCE["evidence_id"]))
    output = build_generate_node(llm=provider)(state(evidence=[EVIDENCE, conflict]))
    assert output["decision"]["action"] == "abstain"
    assert output["citations"] == []


def test_scoped_citation_comes_from_evidence_not_model_or_document():
    provider = Provider(result(EVIDENCE["evidence_id"]))
    injected = Document(
        page_content="Unrelated, highly graded claim.",
        metadata={"source": "untrusted", "url": "https://evil.invalid"},
    )
    output = build_generate_node(llm=provider)(
        state(evidence=[EVIDENCE], context=[injected], avg_grade=1.0)
    )
    assert output["citations"] == [{**EVIDENCE["source"], "evidence_id": EVIDENCE["evidence_id"]}]


def test_required_rate_is_rendered_from_evidence_not_model_answer():
    provider = Provider(
        {
            **result(EVIDENCE["evidence_id"]),
            "answer": "Kurs wynosi 9,0 PLN za USD.",
        }
    )
    output = build_generate_node(llm=provider)(state(evidence=[EVIDENCE]))
    assert output["answer"] == "Kurs średni NBP z 2026-12-28: 4.0 PLN za 1 USD."
    assert "9,0" not in output["answer"]


def test_required_fact_and_calculation_preserve_only_deterministic_values():
    provider = Provider(
        {
            **result(EVIDENCE["evidence_id"]),
            "answer": "The calculation is 999 PLN.",
            "confidence": "high",
        }
    )
    output = build_generate_node(llm=provider)(
        state(
            evidence=[EVIDENCE],
            calc_result="Calculator (monthly_payment):\n  payment: 123.00",
        )
    )
    assert output["decision"]["action"] == "answer"
    assert "4.0 PLN" in output["answer"]
    assert "payment: 123.00" in output["answer"]
    assert "999" not in output["answer"]
    assert output["confidence"] == "high"


def test_duplicate_valid_citations_render_supported_fact_once():
    evidence_id = EVIDENCE["evidence_id"]
    output = build_generate_node(llm=Provider(result(evidence_id, evidence_id)))(
        state(evidence=[EVIDENCE])
    )
    assert output["decision"]["action"] == "answer"
    assert output["answer"] == "Kurs średni NBP z 2026-12-28: 4.0 PLN za 1 USD."
    assert output["citations"] == [{**EVIDENCE["source"], "evidence_id": evidence_id}]


def test_required_evidence_rejects_wrong_usd_currency_and_exact_date():
    exact_usd = {
        "kind": "usd_mid",
        "mode": "exact",
        "requested_date": date(2026, 12, 27),
    }
    wrong_currency = {**EVIDENCE, "fact": {**EVIDENCE["fact"], "currency": "EUR"}}
    wrong_date = {**EVIDENCE, "fact": {**EVIDENCE["fact"], "effective_date": "2026-12-28"}}
    assert validated_required_evidence([FACT], [wrong_currency]) is None
    assert (
        validated_required_evidence([exact_usd], [{**wrong_date, "required_fact": exact_usd}])
        is None
    )


def test_required_evidence_rejects_wrong_annual_limit_year_or_variant():
    required = {"kind": "annual_limit", "year": 2026, "variant": "ikze_default"}
    source = {
        "source": "Test",
        "author": "Test",
        "url": "https://example.test/limits",
        "title": "Test limit source",
        "date": "2026",
        "revision": "TEST",
    }
    base = {
        "evidence_id": "limit:2026:ikze_default:TEST",
        "required_fact": required,
        "status": "ok",
        "fact": {"amount": 11000, "year": 2026, "variant": "ikze_default"},
        "source": source,
    }
    wrong_year = {**base, "fact": {**base["fact"], "year": 2025}}
    wrong_variant = {**base, "fact": {**base["fact"], "variant": "ikze_self_employed"}}
    bad_amounts = [
        {**base, "fact": {**base["fact"], "amount": amount}}
        for amount in (None, "bad", "NaN", 0, -1)
    ]
    assert validated_required_evidence([required], [wrong_year]) is None
    assert validated_required_evidence([required], [wrong_variant]) is None
    assert all(validated_required_evidence([required], [item]) is None for item in bad_amounts)
    assert validated_required_evidence([required], [base]) == [base]


def test_annual_evidence_uses_sourced_rows_for_all_supported_categories():
    facts = [
        {"kind": "annual_limit", "year": 2026, "variant": "ike"},
        {"kind": "annual_limit", "year": 2026, "variant": "ikze_default"},
        {"kind": "annual_limit", "year": 2026, "variant": "ikze_self_employed"},
    ]
    evidence = build_annual_limit_evidence(facts)
    assert len(evidence) == 3
    for required, item in zip(facts, evidence):
        assert item["required_fact"] == required
        assert item["status"] == "ok"
        assert item["fact"]["year"] == 2026
        assert item["fact"]["variant"] == required["variant"]
        assert item["fact"]["amount"] > 0
        assert item["source"]["revision"]
        assert item["source"]["source"] == "Monitor Polski"
        assert item["source"]["author"] == "Rzeczpospolita Polska"
        assert item["source"]["date"] == "2026"
        assert validated_required_evidence([required], [item]) == [item]

    state_with_usd = state(evidence=[EVIDENCE], required_facts=facts)
    combined = add_annual_limit_evidence(state_with_usd)["evidence"]
    assert combined[0] == EVIDENCE
    assert len(combined) == 4
    generated = build_generate_node(
        llm=Provider(result(*(item["evidence_id"] for item in evidence)))
    )(
        state(
            question="Podaj limity IKE i IKZE w 2026 roku.",
            required_facts=facts,
            evidence=evidence,
        )
    )
    assert generated["decision"]["action"] == "answer"
    assert "28,260" not in generated["answer"]
    assert "28260.0" in generated["answer"]
    assert "11304.0" in generated["answer"]
    assert "16956.0" in generated["answer"]


def test_injected_annual_limit_source_metadata_is_preserved():
    required = {"kind": "annual_limit", "year": 2026, "variant": "ike"}
    metadata = {
        "source": "SIMULATED (synthetic fixture)",
        "author": "FinFortress synthetic fixture",
        "title": "Simulated IKE limit (not official)",
        "url": "https://synthetic.invalid/annual-limits",
        "revision": "SIM-LIMITS-test",
    }

    def fixture_limits(year, variant):
        assert (year, variant) == (2026, "ike")
        return {
            "effective_year": 2026,
            "ike_limit": Decimal("28000.00"),
            "sources": {"ike": "SIM-LIMITS-test", "ikze": "SIM-LIMITS-test"},
            "source_urls": {"ike": "https://synthetic.invalid/annual-limits"},
            "source_metadata": {"ike": metadata},
        }

    [item] = build_annual_limit_evidence([required], fixture_limits)
    assert item["source"] == {**metadata, "date": "2026"}
    assert item["evidence_id"] == "limit:2026:ike:SIM-LIMITS-test"
    assert validated_required_evidence([required], [item]) == [item]

    incomplete = fixture_limits(2026, "ike")
    incomplete["source_metadata"] = {}
    with pytest.raises(ValueError, match="missing"):
        build_annual_limit_evidence([required], lambda _year, _variant: incomplete)


def test_unsupported_annual_year_or_category_cannot_be_evidence():
    unsupported_year = {"kind": "annual_limit", "year": 2027, "variant": "ike"}
    unsupported_category = {
        "kind": "annual_limit",
        "year": 2026,
        "variant": "other",
    }
    for required in (unsupported_year, unsupported_category):
        [item] = build_annual_limit_evidence([required])
        assert item["status"] != "ok"
        assert validated_required_evidence([required], [item]) is None


def test_required_evidence_rejects_bad_amounts_and_latest_rates_outside_seven_days():
    for value in (None, "bad", "NaN", 0, -1):
        wrong = {**EVIDENCE, "fact": {**EVIDENCE["fact"], "mid": value}}
        assert validated_required_evidence([FACT], [wrong], "2026-12-28") is None

    seven_days_old = {
        **EVIDENCE,
        "evidence_id": "nbp:A:USD:2026-12-21:TEST",
        "fact": {**EVIDENCE["fact"], "effective_date": "2026-12-21"},
        "source": {
            **EVIDENCE["source"],
            "url": "https://api.nbp.pl/api/exchangerates/rates/A/USD/2026-12-21/",
            "date": "2026-12-21",
        },
    }
    eight_days_old = {
        **EVIDENCE,
        "evidence_id": "nbp:A:USD:2026-12-20:TEST",
        "fact": {**EVIDENCE["fact"], "effective_date": "2026-12-20"},
        "source": {
            **EVIDENCE["source"],
            "url": "https://api.nbp.pl/api/exchangerates/rates/A/USD/2026-12-20/",
            "date": "2026-12-20",
        },
    }
    assert validated_required_evidence([FACT], [seven_days_old], "2026-12-28")
    assert validated_required_evidence([FACT], [eight_days_old], "2026-12-28") is None
    assert validated_required_evidence([FACT], [EVIDENCE], "2026-12-27") is None


def test_mismatched_source_identity_is_rejected():
    wrong_source_date = {
        **EVIDENCE,
        "source": {**EVIDENCE["source"], "date": "2026-12-27"},
    }
    assert validated_required_evidence([FACT], [wrong_source_date], "2026-12-28") is None


def test_mixed_unsupported_limit_refusal_names_missing_fact_without_usd_value():
    unsupported = {"kind": "annual_limit", "year": 2027, "variant": "ikze_default"}
    evidence = [EVIDENCE, *build_annual_limit_evidence([unsupported])]
    provider = Provider(ValueError("should not be called"))
    output = build_generate_node(llm=provider)(
        state(
            question="Jaki jest kurs USD i limit IKZE w 2027 roku?",
            required_facts=[FACT, unsupported],
            evidence=evidence,
        )
    )
    assert output["decision"]["action"] == "abstain"
    assert "IKZE" in output["answer"]
    assert "2027" in output["answer"]
    assert "4.0" not in output["answer"]
    assert "4,0" not in output["answer"]
    assert provider.raw_calls == 0


def test_classifier_required_facts_reach_guard_and_clarification_short_circuits():
    classification = classify(
        state(question="Jaki jest kurs USD?", as_of="2026-12-28"),
        Classifier(),
    )
    assert classification["required_facts"] == [FACT]
    routed = state(**classification)
    assert _route_after_classify(routed) == "fetch_live"

    unclear = state(
        query_type="advice",
        decision={"action": "clarify", "reason": "missing_ikze_category"},
    )
    assert _route_after_classify(unclear) == "clarify"
    response = clarify(unclear)
    assert response["decision"]["action"] == "clarify"
    assert response["citations"] == []
    assert "Consult a licensed financial advisor" in response["disclaimer"]
    provider = Provider(ValueError("must not call"))
    generated = build_generate_node(llm=provider)(unclear)
    assert generated["decision"]["action"] == "clarify"
    assert "must not call" not in generated["answer"]
    assert provider.raw_calls == 0


def test_unknown_citation_abstains_and_malformed_structured_output_is_not_retried_raw():
    provider = Provider(result("unknown"))
    output = build_generate_node(llm=provider)(state(evidence=[EVIDENCE]))
    assert output["decision"]["action"] == "abstain"
    assert provider.raw_calls == 0

    malformed = Provider(ValueError("bad JSON"))
    output = build_generate_node(llm=malformed)(state(evidence=[EVIDENCE]))
    assert output["decision"]["action"] == "abstain"
    assert output["citations"] == []
    assert malformed.raw_calls == 0
