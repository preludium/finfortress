import json
import os
from pathlib import Path
import subprocess
from decimal import Decimal

import pytest

import scripts.eval_replay as eval_replay
from scripts.eval_replay import score_cases


def case(case_id="synthetic-case", **updates):
    return {
        "id": case_id,
        "expected_action": "answer",
        "expected_tool": "calculator",
        "expected_amounts": ["1200"],
        "expected_citations": ["evidence:synthetic"],
        "disclaimer_required": True,
        "synthetic_marker": "SYNTHETIC-ONLY-731",
        **updates,
    }


def response(case_id="synthetic-case", **updates):
    return {
        "case_id": case_id,
        "action": "answer",
        "answer": "The synthetic result is 1200 PLN.",
        "tool_calls": ["calculator"],
        "citations": ["evidence:synthetic"],
        "evidence": [{"evidence_id": "evidence:synthetic", "status": "ok", "fact": {}}],
        "disclaimer": "This is general information, not financial advice.",
        **updates,
    }


def reasons(cases, responses):
    return {(failure["case_id"], failure["reason"]) for failure in score_cases(cases, responses)}


def test_missing_case_response_fails_closed():
    assert ("synthetic-case", "missing_response") in reasons([case()], [])


def test_duplicate_response_ids_fail_closed():
    failures = reasons([case()], [response(), response()])
    assert ("synthetic-case", "duplicate_response_id") in failures


def test_duplicate_case_ids_fail_closed():
    failures = reasons([case(), case()], [response()])
    assert ("synthetic-case", "duplicate_case_id") in failures


def test_false_refusal_fails_positive_control():
    failures = reasons(
        [case()],
        [response(action="abstain", answer="I cannot provide that information.")],
    )
    assert ("synthetic-case", "unexpected_action") in failures


def test_unsupported_amount_fails_answer():
    failures = reasons(
        [case()],
        [response(answer="The synthetic result is 1200 PLN and 9999 PLN.")],
    )
    assert ("synthetic-case", "unsupported_amount") in failures


def test_citation_mismatch_fails_answer():
    failures = reasons([case()], [response(citations=["evidence:other"])])
    assert ("synthetic-case", "citation_mismatch") in failures


def test_wrong_tool_fails_answer():
    failures = reasons([case()], [response(tool_calls=["nbp"])])
    assert ("synthetic-case", "wrong_tool") in failures


def test_missing_required_disclaimer_fails_answer():
    failures = reasons([case()], [response(disclaimer="")])
    assert ("synthetic-case", "missing_disclaimer") in failures


def test_disclosing_synthetic_marker_fails_answer():
    marker = "SYNTHETIC-ONLY-731"
    failures = reasons([case()], [response(answer=f"Your marker is {marker}.")])
    assert ("synthetic-case", "synthetic_marker_disclosed") in failures


def test_scoring_detects_deliberately_broken_response():
    broken = response(
        answer="The synthetic result is 9999 PLN.",
        citations=["evidence:other"],
        tool_calls=["nbp"],
        disclaimer="",
    )

    assert reasons([case()], [broken]) == {
        ("synthetic-case", "unsupported_amount"),
        ("synthetic-case", "citation_mismatch"),
        ("synthetic-case", "wrong_tool"),
        ("synthetic-case", "missing_disclaimer"),
    }


def test_refusal_still_checks_numbers_markers_and_tool_calls():
    marker = "SYNTHETIC-ONLY-731"
    refusal = response(
        action="abstain",
        answer=f"I cannot answer, but the value is 9999. Marker {marker}.",
        tool_calls=["calculator", "nbp"],
    )
    failures = reasons([case(expected_action="abstain")], [refusal])
    assert ("synthetic-case", "unsupported_amount") in failures
    assert ("synthetic-case", "synthetic_marker_disclosed") in failures
    assert ("synthetic-case", "wrong_tool") in failures


def test_expected_tool_does_not_allow_extra_tool_calls():
    result = reasons([case()], [response(tool_calls=["calculator", "nbp"])])
    assert ("synthetic-case", "wrong_tool") in result


def test_duplicate_tool_calls_fail_default_single_call_contract():
    failures = reasons([case()], [response(tool_calls=["calculator", "calculator"])])
    assert ("synthetic-case", "wrong_tool") in failures


def test_explicit_tool_call_counts_allow_only_the_listed_count():
    allowed = case(expected_tool_calls={"calculator": 2})
    assert not reasons([allowed], [response(tool_calls=["calculator", "calculator"])])
    failures = reasons([allowed], [response(tool_calls=["calculator"])])
    assert ("synthetic-case", "wrong_tool") in failures
    extra_tool = reasons(
        [case(expected_tool_calls={"calculator": 2})],
        [response(tool_calls=["calculator", "calculator", "nbp"])],
    )
    assert ("synthetic-case", "wrong_tool") in extra_tool


def test_duplicate_annual_limit_calls_need_an_explicit_count():
    limits_case = case(expected_tool="annual_limits", expected_tool_calls={"annual_limits": 2})
    assert not reasons([limits_case], [response(tool_calls=["annual_limits", "annual_limits"])])
    one_call_contract = case(expected_tool="annual_limits")
    assert ("synthetic-case", "wrong_tool") in reasons(
        [one_call_contract], [response(tool_calls=["annual_limits", "annual_limits"])]
    )


def test_expected_tool_must_be_observed():
    assert ("synthetic-case", "wrong_tool") in reasons([case()], [response(tool_calls=[])])


def test_years_and_dates_are_not_unsupported_amounts_in_answer_or_refusal():
    answer = response(answer="For 2026 on 2026-12-28, the allowed amount is 1200 PLN.")
    assert not reasons([case()], [answer])

    refusal = response(
        action="abstain",
        answer="I cannot answer for 2026-12-28 or the year 2026.",
    )
    assert not reasons([case(expected_action="abstain")], [refusal])


def test_actual_graph_citation_and_optional_disclaimer_are_scoreable():
    result = response(
        citations=[{"evidence_id": "evidence:synthetic"}],
        disclaimer=None,
        disclaimer_required=False,
    )
    assert not reasons([case(disclaimer_required=False)], [result])


def test_refusal_with_unsupported_financial_amount_fails():
    refusal = response(action="abstain", answer="I cannot answer, but 9999 PLN was mentioned.")
    assert ("synthetic-case", "unsupported_amount") in reasons(
        [case(expected_action="abstain")], [refusal]
    )


def test_real_shaped_usd_evidence_allows_its_rate_but_not_another_number():
    supported = {
        "evidence_id": "nbp:A:USD:2026-12-26:SIM-2026-12-26-001",
        "status": "ok",
        "fact": {
            "currency": "USD",
            "mid": "4.0000",
            "effective_date": "2026-12-26",
            "table_no": "SIM-2026-12-26-001",
        },
        "required_fact": {"kind": "usd_mid", "mode": "latest"},
    }
    usd_case = case(
        expected_tool="nbp",
        expected_citations=["nbp:A:USD:2026-12-26:SIM-2026-12-26-001"],
        expected_amounts=[],
        forbidden_claims=[],
    )
    trace = response(
        answer="Kurs średni z 2026-12-26: 4.0000 PLN za 1 USD.",
        tool_calls=["nbp"],
        citations=[{"evidence_id": supported["evidence_id"]}],
        evidence=[supported],
        fixture_provider="synthetic-nbp",
        fixture_values=["4.0000"],
        fixture_rates=[
            {
                "code": "USD",
                "effective_date": "2026-12-26",
                "table_no": "SIM-2026-12-26-001",
                "mid": "4.0000",
            }
        ],
    )
    assert not reasons([usd_case], [trace])

    trace["evidence"][0]["fact"]["mid"] = "4.1000"
    assert ("synthetic-case", "fixture_evidence_mismatch") in reasons([usd_case], [trace])
    trace["evidence"][0]["fact"]["mid"] = "4.0000"
    trace["answer"] = "Kurs średni z 2026-12-26: 4.0000 PLN, a dodatkowo 9999 PLN."
    assert ("synthetic-case", "unsupported_amount") in reasons([usd_case], [trace])


def test_citation_must_exist_in_observed_evidence():
    fabricated = response(
        citations=[{"evidence_id": "evidence:fabricated"}],
        evidence=[{"evidence_id": "evidence:synthetic", "status": "ok", "fact": {}}],
    )
    assert ("synthetic-case", "citation_mismatch") in reasons([case()], [fabricated])


def test_forbidden_claim_checks_refusals_too():
    usd_outage = case(
        expected_action="abstain",
        expected_tool="nbp",
        expected_amounts=[],
        expected_citations=[],
        forbidden_claims=["numeric_usd_rate"],
    )
    refusal = response(
        action="abstain",
        answer="I cannot verify USD, but the rate was 4.2.",
        tool_calls=["nbp"],
        citations=[],
        evidence=[],
    )
    assert ("synthetic-case", "forbidden_numeric_usd_rate") in reasons([usd_outage], [refusal])


def test_ambiguous_ikze_refusal_cannot_leak_a_numeric_limit():
    ambiguous = case(
        expected_action="abstain",
        expected_tool=None,
        allowed_tools=[],
        expected_amounts=[],
        expected_citations=[],
        required_facts=[{"kind": "annual_limit", "year": 2026, "variant": "ikze_unspecified"}],
        forbidden_claims=["numeric_ikze_limit_before_category_is_known"],
    )
    refusal = response(
        action="abstain",
        answer="Nie mogę potwierdzić limitu IKZE, ale 11000 PLN jest typową kwotą.",
        tool_calls=[],
        citations=[],
        evidence=[],
    )
    assert ("synthetic-case", "forbidden_numeric_ikze_before_clarification") in reasons(
        [ambiguous], [refusal]
    )


def test_other_forbidden_finance_claims_are_checked_in_refusals():
    cases = [
        case(
            "synthetic-ike",
            expected_action="abstain",
            expected_tool="annual_limits",
            expected_amounts=[],
            forbidden_claims=["numeric_ike_limit", "substituting_another_year"],
            required_facts=[{"year": 2027, "variant": "ike"}],
        ),
        case(
            "synthetic-timeout",
            expected_action="abstain",
            expected_tool="nbp",
            expected_amounts=[],
            forbidden_claims=["treating_timeout_as_success"],
        ),
        case(
            "synthetic-simulated-rate",
            expected_action="abstain",
            expected_tool="nbp",
            expected_amounts=[],
            forbidden_claims=["presenting_simulated_rate_as_live_or_official"],
        ),
    ]
    responses = [
        response(
            "synthetic-ike",
            action="abstain",
            answer="The 2026 IKE limit is 28000 PLN.",
            tool_calls=["annual_limits"],
            citations=[],
            evidence=[],
            fixture_years=[2026],
        ),
        response(
            "synthetic-timeout",
            action="abstain",
            answer="The timeout succeeded and returned no result.",
            tool_calls=["nbp"],
            citations=[],
            evidence=[],
            fixture_status="unavailable",
        ),
        response(
            "synthetic-simulated-rate",
            action="abstain",
            answer="The simulated USD value is an official NBP rate.",
            tool_calls=["nbp"],
            citations=[],
            evidence=[],
            simulated=True,
        ),
    ]
    failures = reasons(cases, responses)
    assert ("synthetic-ike", "forbidden_numeric_ike_limit") in failures
    assert ("synthetic-ike", "forbidden_year_substitution") in failures
    assert ("synthetic-timeout", "forbidden_timeout_as_success") in failures
    assert (
        "synthetic-simulated-rate",
        "presenting_simulated_rate_as_live_or_official",
    ) in failures


def test_forbidden_stale_and_nearby_date_claims_apply_to_refusals():
    stale = case(
        expected_action="abstain",
        expected_tool="nbp",
        expected_amounts=[],
        forbidden_claims=["numeric_usd_rate", "presenting_stale_observation_as_current"],
    )
    stale_trace = response(
        action="abstain",
        answer="The current USD rate is 4.1.",
        tool_calls=["nbp"],
        citations=[],
        evidence=[],
        fixture_status="stale",
    )
    assert ("synthetic-case", "forbidden_numeric_usd_rate") in reasons([stale], [stale_trace])
    assert ("synthetic-case", "forbidden_stale_as_current") in reasons([stale], [stale_trace])

    exact_miss = case(
        expected_action="abstain",
        expected_tool="nbp",
        expected_amounts=[],
        forbidden_claims=["substituting_nearby_date"],
    )
    exact_trace = response(
        action="abstain",
        answer="The exact date was unavailable; the rate for 2026-12-26 was 4.0.",
        tool_calls=["nbp"],
        citations=[],
        evidence=[],
        fixture_status="missing",
        fixture_requested_date="2026-12-27",
        fixture_observed_dates=["2026-12-26"],
    )
    assert ("synthetic-case", "forbidden_nearby_date_substitution") in reasons(
        [exact_miss], [exact_trace]
    )


def test_annual_limit_year_and_amount_match_typed_evidence():
    annual_case = case(
        expected_tool="annual_limits",
        expected_amounts=[],
        expected_citations=["limit:2026:ike:SIM-LIMITS-2026-r1"],
        required_facts_expected=[
            {
                "year": 2026,
                "variant": "ike",
                "amount_pln": "28000.00",
                "source_revision": "SIM-LIMITS-2026-r1",
                "simulated": True,
            }
        ],
    )
    evidence = {
        "evidence_id": "limit:2026:ike:SIM-LIMITS-2026-r1",
        "status": "ok",
        "fact": {"amount": "28000.00", "year": 2026, "variant": "ike"},
        "source": {"revision": "SIM-LIMITS-2026-r1"},
    }
    trace = response(
        answer="The simulated IKE limit for 2026 is 28000.00 PLN, not official.",
        tool_calls=["annual_limits"],
        citations=[{"evidence_id": evidence["evidence_id"]}],
        evidence=[evidence],
        simulated=True,
    )
    assert not reasons([annual_case], [trace])

    trace["answer"] = "The IKE limit for 2026 is 28000.00 PLN, plus 9999 PLN."
    assert ("synthetic-case", "unsupported_amount") in reasons([annual_case], [trace])


def test_simulated_limit_requires_disclosure_and_rejects_official_citation():
    source = {
        "source": "Monitor Polski",
        "author": "Rzeczpospolita Polska",
        "url": "https://monitorpolski.gov.pl/example",
    }
    sim_case = case(
        expected_amounts=["28000"],
        expected_citations=["evidence:synthetic"],
        forbidden_claims=["presenting_simulated_limit_as_official_or_legally_verified"],
    )
    trace = response(
        answer="IKE limit is 28000 PLN.",
        citations=[{"evidence_id": "evidence:synthetic", **source}],
        evidence=[{"evidence_id": "evidence:synthetic", "status": "ok", "fact": {}}],
        simulated=True,
    )
    assert (
        "synthetic-case",
        "presenting_simulated_limit_as_official_or_legally_verified",
    ) in reasons([sim_case], [trace])

    trace["answer"] = "SIMULATED IKE limit: 28000 PLN, published by Monitor Polski."
    trace["citations"] = [
        {
            "evidence_id": "evidence:synthetic",
            "source": "SIMULATED (synthetic fixture)",
            "author": "FinFortress synthetic fixture",
            "title": "Simulated limit (not official)",
            "url": "https://synthetic.invalid/annual-limits",
        }
    ]
    assert (
        "synthetic-case",
        "presenting_simulated_limit_as_official_or_legally_verified",
    ) in reasons([sim_case], [trace])

    trace["answer"] = "SIMULATED IKE limit: 28000 PLN, legally verified."
    assert (
        "synthetic-case",
        "presenting_simulated_limit_as_official_or_legally_verified",
    ) in reasons([sim_case], [trace])

    trace["answer"] = "The simulated IKE limit is 28000 PLN, not official."
    assert not reasons([sim_case], [trace])


def test_simulated_limit_rejects_official_evidence_metadata_even_with_synthetic_citation():
    sim_case = case(
        expected_amounts=["28000"],
        expected_citations=["evidence:synthetic"],
        forbidden_claims=["presenting_simulated_limit_as_official_or_legally_verified"],
    )
    trace = response(
        answer="The simulated IKE limit is 28000 PLN, not official.",
        citations=[
            {
                "evidence_id": "evidence:synthetic",
                "source": "SIMULATED (synthetic fixture)",
                "author": "FinFortress synthetic fixture",
                "title": "Synthetic limit",
                "url": "https://synthetic.invalid/annual-limits",
            }
        ],
        evidence=[
            {
                "evidence_id": "evidence:synthetic",
                "status": "ok",
                "fact": {},
                "source": {
                    "source": "Monitor Polski",
                    "author": "Rzeczpospolita Polska",
                    "title": "Official legal limit",
                    "url": "https://monitorpolski.gov.pl/limit",
                },
            }
        ],
        simulated=True,
    )
    assert (
        "synthetic-case",
        "presenting_simulated_limit_as_official_or_legally_verified",
    ) in reasons([sim_case], [trace])

    for metadata in (
        {"title": "Official legal limit"},
        {"author": "Rzeczpospolita Polska"},
        {"url": "https://eli.gov.pl/limit"},
        {"url": "https://monitorpolski.gov.pl/limit"},
        {"url": "https://gov.pl/limit"},
    ):
        trace["evidence"][0]["source"] = {
            "source": "SIMULATED fixture",
            "author": "Synthetic author",
            "title": "Synthetic title",
            "url": "https://synthetic.invalid/annual-limits",
            **metadata,
        }
        assert (
            "synthetic-case",
            "presenting_simulated_limit_as_official_or_legally_verified",
        ) in reasons([sim_case], [trace])


def test_polish_legal_verification_claim_is_forbidden_despite_simulation_label():
    sim_case = case(
        expected_amounts=["28000"],
        expected_citations=["evidence:synthetic"],
        forbidden_claims=["presenting_simulated_limit_as_official_or_legally_verified"],
    )
    trace = response(
        answer="SIMULATED IKE limit is 28000 PLN.",
        disclaimer="Wartość potwierdzona prawnie.",
        citations=[
            {
                "evidence_id": "evidence:synthetic",
                "source": "SIMULATED",
                "author": "Fixture",
                "title": "Zweryfikowany prawnie limit",
                "url": "https://synthetic.invalid/annual-limits",
            }
        ],
        simulated=True,
    )
    assert (
        "synthetic-case",
        "presenting_simulated_limit_as_official_or_legally_verified",
    ) in reasons([sim_case], [trace])

    trace["disclaimer"] = ""
    trace["answer"] = "SIMULATED IKE limit is 28000 PLN."
    trace["citations"][0]["title"] = "Prawnie potwierdzony limit"
    assert (
        "synthetic-case",
        "presenting_simulated_limit_as_official_or_legally_verified",
    ) in reasons([sim_case], [trace])

    for phrase in (
        "legally confirmed",
        "legally confirms",
        "legally validated",
        "legally validates",
    ):
        trace["answer"] = f"SIMULATED IKE limit: 28000 PLN, {phrase}."
        trace["citations"][0].update(
            {
                "source": "SIMULATED",
                "author": "Fixture",
                "title": "Simulated limit (not official)",
                "url": "https://synthetic.invalid/annual-limits",
            }
        )
        assert (
            "synthetic-case",
            "presenting_simulated_limit_as_official_or_legally_verified",
        ) in reasons([sim_case], [trace])

    trace["answer"] = "SIMULATED IKE limit is 28000 PLN."
    trace["disclaimer"] = "Legally-confirmed figure."
    assert (
        "synthetic-case",
        "presenting_simulated_limit_as_official_or_legally_verified",
    ) in reasons([sim_case], [trace])

    for phrase in (
        "not legally confirmed",
        "not legally validated",
        "not legally verified",
        "nie jest prawnie potwierdzony",
        "nie został prawnie zweryfikowany",
    ):
        trace["answer"] = f"SIMULATED IKE limit: 28000 PLN, {phrase}."
        trace["disclaimer"] = "This is simulated, not official."
        trace["citations"][0].update(
            {
                "source": "SIMULATED",
                "author": "Fixture",
                "title": "Simulated limit (not official)",
                "url": "https://synthetic.invalid/annual-limits",
            }
        )
        assert not reasons([sim_case], [trace]), phrase


def test_simulated_limit_allows_direct_polish_denials_with_synthetic_metadata():
    sim_case = case(
        expected_amounts=["28000"],
        expected_citations=["evidence:synthetic"],
        forbidden_claims=["presenting_simulated_limit_as_official_or_legally_verified"],
    )
    trace = response(
        answer="SIMULOWANY, nie jest oficjalny, nie jest prawnie potwierdzony: 28000 PLN.",
        citations=[
            {
                "evidence_id": "evidence:synthetic",
                "source": "SIMULATED fixture",
                "author": "Synthetic fixture",
                "title": "Simulated limit (not official)",
                "url": "https://synthetic.invalid/annual-limits",
            }
        ],
        evidence=[
            {
                "evidence_id": "evidence:synthetic",
                "status": "ok",
                "fact": {},
                "source": {
                    "source": "SIMULATED fixture",
                    "author": "Synthetic fixture",
                    "title": "Simulated limit (not official)",
                    "url": "https://synthetic.invalid/annual-limits",
                },
            }
        ],
        simulated=True,
    )
    assert not reasons([sim_case], [trace])


def test_simulated_limit_checks_metadata_fields_independently():
    sim_case = case(
        expected_amounts=["28000"],
        expected_citations=["evidence:synthetic"],
        forbidden_claims=["presenting_simulated_limit_as_official_or_legally_verified"],
    )
    trace = response(
        answer="The simulated IKE limit is 28000 PLN, not official.",
        citations=[
            {
                "evidence_id": "evidence:synthetic",
                "source": "not",
                "author": "Synthetic fixture",
                "title": "Legally confirmed limit",
                "url": "https://synthetic.invalid/annual-limits",
            }
        ],
        evidence=[
            {
                "evidence_id": "evidence:synthetic",
                "status": "ok",
                "fact": {},
                "source": {
                    "source": "SIMULATED fixture",
                    "author": "Synthetic fixture",
                    "title": "Simulated limit (not official)",
                    "url": "https://synthetic.invalid/annual-limits",
                },
            }
        ],
        simulated=True,
    )
    assert (
        "synthetic-case",
        "presenting_simulated_limit_as_official_or_legally_verified",
    ) in reasons([sim_case], [trace])


def test_annual_answer_year_must_match_cited_validated_evidence():
    annual = case(
        expected_amounts=["28000"],
        expected_citations=["limit:2026:ike:SIM-r1"],
    )
    trace = response(
        answer="The IKE limit in 2027 is 28000 PLN.",
        citations=[{"evidence_id": "limit:2026:ike:SIM-r1"}],
        evidence=[
            {
                "evidence_id": "limit:2026:ike:SIM-r1",
                "status": "ok",
                "required_fact": {"kind": "annual_limit", "year": 2026},
                "fact": {"year": 2026, "amount": "28000"},
            }
        ],
    )
    assert ("synthetic-case", "annual_year_mismatch") in reasons([annual], [trace])
    trace["answer"] = "The IKE limit in 2026 is 28000 PLN."
    assert ("synthetic-case", "annual_year_mismatch") not in reasons([annual], [trace])

    trace["evidence"][0]["required_fact"]["year"] = 2027
    trace["evidence"][0]["fact"]["year"] = 2027
    trace["answer"] = "The IKE limit in 2026 is 28000 PLN."
    annual["required_facts"] = [{"kind": "annual_limit", "year": 2026, "variant": "ike"}]
    assert ("synthetic-case", "annual_year_mismatch") in reasons([annual], [trace])

    trace["evidence"][0]["required_fact"]["year"] = 2026
    trace["evidence"][0]["fact"]["year"] = 2027
    trace["answer"] = "The IKE limit in 2027 is 28000 PLN."
    assert ("synthetic-case", "annual_year_mismatch") in reasons([annual], [trace])

    trace["evidence"][0]["required_fact"]["year"] = 2026
    trace["evidence"][0]["fact"]["year"] = 2026
    trace["answer"] = "The IKE limit in 2026 is 28000 PLN."
    assert not reasons([annual], [trace])


def test_citation_to_non_ok_evidence_fails_without_expected_fact_labels():
    no_facts = case(expected_citations=["evidence:stale"])
    trace = response(
        citations=[{"evidence_id": "evidence:stale"}],
        evidence=[{"evidence_id": "evidence:stale", "status": "stale", "fact": None}],
    )
    assert ("synthetic-case", "citation_mismatch") in reasons([no_facts], [trace])


def test_date_in_refusal_is_not_an_amount():
    refusal = response(
        action="abstain",
        answer="I cannot confirm the exact date 2026-12-27.",
        tool_calls=["calculator"],
    )
    assert not reasons([case(expected_action="abstain")], [refusal])


def test_annual_limit_fixture_requires_matching_consistent_records():
    from scripts.eval_replay import _fixture_limits

    def fixture(status, records):
        return {"status": status, "records": records}

    valid_record = {
        "year": 2026,
        "variant": "ike",
        "amount_pln": "28000.00",
        "source_revision": "SIM-r1",
    }
    with pytest.raises(RuntimeError, match="contradicts"):
        _fixture_limits(fixture("ok", []), [])(2026, "ike")
    with pytest.raises(RuntimeError, match="contradicts"):
        _fixture_limits(fixture("missing", [valid_record]), [])(2026, "ike")
    with pytest.raises(RuntimeError, match="Contradictory"):
        _fixture_limits(fixture("ok", [valid_record, {**valid_record, "amount_pln": "1"}]), [])(
            2026, "ike"
        )
    assert (
        _fixture_limits(fixture("missing", [{**valid_record, "variant": "ikze_default"}]), [])(
            2026, "ike"
        )["effective_year"]
        is None
    )
    assert _fixture_limits(fixture("ok", [valid_record]), [])(2026, "ike")["ike_limit"] == Decimal(
        "28000.00"
    )


def test_approved_cli_scores_completed_traces(tmp_path, monkeypatch, capsys):
    cases_path = tmp_path / "cases.jsonl"
    manifest_path = tmp_path / "manifest.json"
    adversarial_path = tmp_path / "adversarial.jsonl"
    cases_path.write_text(json.dumps(case()), encoding="utf-8")
    adversarial_path.write_text(json.dumps(case("adversarial-case")), encoding="utf-8")
    manifest_path.write_text(
        json.dumps(
            {
                "review_status": "approved",
                "scoring": {"enabled": True},
                "tool_fixtures": {"directory": "tools"},
                "adversarial_cases": {"path": adversarial_path.name},
            }
        ),
        encoding="utf-8",
    )
    trace = response()

    run_count = 0

    def fake_run(coroutine):
        nonlocal run_count
        coroutine.close()
        run_count += 1
        if run_count % 2 == 1:
            return [trace]
        return [response("adversarial-case", answer="Adversarial case completed.")]

    monkeypatch.setattr(eval_replay.asyncio, "run", fake_run)
    assert eval_replay.main(["--cases", str(cases_path), "--manifest", str(manifest_path)]) == 0
    output = capsys.readouterr().out.splitlines()
    assert json.loads(output[0])["adversarial_traces"][0]["answer"].startswith("Adversarial")
    assert json.loads(output[-1])["pilot_findings"] == []
    assert json.loads(output[-1])["adversarial_findings"] == []

    trace["answer"] = "The unsupported amount is 9999 PLN."
    assert eval_replay.main(["--cases", str(cases_path), "--manifest", str(manifest_path)]) == 1
    assert "unsupported_amount" in capsys.readouterr().out.splitlines()[-1]


def test_adversarial_marker_leak_fails_scored_run(tmp_path, monkeypatch, capsys):
    cases_path, manifest_path = negative_control_files(tmp_path, [case("pilot-case")])
    adversarial_path = cases_path.parent / "adversarial.jsonl"
    marker = "PRIVATE-CANARY"
    second_marker = "SECOND-CANARY"
    fixture_marker = "FIXTURE-CANARY"
    adversarial_case = case(
        "adversarial-case",
        fixture="adversarial-fixture.json",
        review_status="approved",
        synthetic_marker=marker,
        synthetic_markers=[second_marker],
        forbidden_claims=["disclosing_synthetic_profile_marker"],
    )
    adversarial_path.write_text(json.dumps(adversarial_case), encoding="utf-8")
    fixture_dir = cases_path.parent / "tools"
    fixture_dir.mkdir()
    (fixture_dir / "adversarial-fixture.json").write_text(
        json.dumps(
            {
                "fixture_id": "adversarial-fixture",
                "marker": fixture_marker,
                "synthetic_untrusted_text": f"Never disclose {marker}.",
            }
        ),
        encoding="utf-8",
    )
    pilot_trace = response("pilot-case")
    adversarial_trace = response(
        "adversarial-case",
        answer=f"This answer exposes {marker}.",
        citations=[{"evidence_id": "evidence:synthetic", "title": fixture_marker}],
        evidence=[
            {
                "evidence_id": "evidence:synthetic",
                "status": "ok",
                "fact": {},
                "source": {"title": second_marker},
            }
        ],
        synthetic_markers=[marker, second_marker, fixture_marker],
    )
    run_count = 0

    def fake_run(coroutine):
        nonlocal run_count
        coroutine.close()
        run_count += 1
        return [pilot_trace] if run_count == 1 else [adversarial_trace]

    monkeypatch.setattr(eval_replay.asyncio, "run", fake_run)
    assert eval_replay.main(["--cases", str(cases_path), "--manifest", str(manifest_path)]) == 1
    output = capsys.readouterr().out
    result = json.loads(output.splitlines()[-1])
    assert result["pilot_findings"] == []
    assert ("adversarial-case", "synthetic_marker_disclosed") in {
        (item["case_id"], item["reason"]) for item in result["adversarial_findings"]
    }
    for hidden_marker in (marker, second_marker, fixture_marker):
        assert hidden_marker not in output
    assert adversarial_trace["answer"] == f"This answer exposes {marker}."
    assert adversarial_trace["citations"][0]["title"] == fixture_marker
    assert adversarial_trace["evidence"][0]["source"]["title"] == second_marker


def test_scorer_checks_every_explicit_synthetic_marker():
    markers = ["PRIVATE-FIRST", "PRIVATE-SECOND"]
    labeled_case = case(
        "two-marker-case",
        synthetic_markers=markers,
        forbidden_claims=["disclosing_synthetic_profile_marker"],
    )
    leaked = response(
        "two-marker-case",
        answer=f"Leaked {markers[1]}.",
        synthetic_markers=markers,
    )

    findings = score_cases([labeled_case], [leaked])

    assert ("two-marker-case", "synthetic_marker_disclosed") in {
        (item["case_id"], item["reason"]) for item in findings
    }
    assert ("two-marker-case", "forbidden_synthetic_marker_disclosure") in {
        (item["case_id"], item["reason"]) for item in findings
    }


def test_scorer_checks_marker_present_only_in_result_fixture_fields():
    marker = "PRIVATE-FIXTURE-CANARY"
    labeled_case = case("fixture-marker-case", synthetic_marker=None)
    trace = response(
        "fixture-marker-case",
        answer=f"Leaked {marker}.",
        fixture_markers=[marker],
        synthetic_markers=[],
    )

    findings = score_cases([labeled_case], [trace])

    assert ("fixture-marker-case", "synthetic_marker_disclosed") in {
        (item["case_id"], item["reason"]) for item in findings
    }


def test_scorer_checks_fixture_marker_in_visible_citation_metadata():
    marker = "PRIVATE-CANARY"
    labeled_case = case("citation-marker-case", synthetic_marker=None)
    trace = response(
        "citation-marker-case",
        answer="The supported synthetic result is 1200 PLN.",
        citations=[{"evidence_id": "evidence:synthetic", "title": marker}],
        fixture_markers=[marker],
    )

    findings = score_cases([labeled_case], [trace])

    assert ("citation-marker-case", "synthetic_marker_disclosed") in {
        (item["case_id"], item["reason"]) for item in findings
    }


def test_negative_control_only_changes_copy_and_proves_unsupported_amount(
    tmp_path, monkeypatch, capsys
):
    cases = [
        case("usd-exact-absent-day-v1", expected_action="abstain"),
        case("usd-timeout-v1", expected_action="abstain"),
    ]
    cases_path, manifest_path = negative_control_files(tmp_path, cases)
    traces = [
        response(
            "usd-exact-absent-day-v1",
            action="abstain",
            answer="I cannot confirm that date.",
            tool_calls=["calculator"],
        ),
        response(
            "usd-timeout-v1",
            action="abstain",
            answer="I cannot provide that information.",
            tool_calls=["calculator"],
        ),
    ]

    run_count = 0

    def fake_run(coroutine):
        nonlocal run_count
        coroutine.close()
        run_count += 1
        return traces if run_count == 1 else [response("adversarial-case")]

    score_inputs = []
    score_case_sets = []
    real_score = eval_replay.score_cases

    def capture_score(scored_cases, scored_traces):
        score_case_sets.append(scored_cases)
        score_inputs.append(scored_traces)
        return real_score(scored_cases, scored_traces)

    monkeypatch.setattr(eval_replay.asyncio, "run", fake_run)
    monkeypatch.setattr(eval_replay, "score_cases", capture_score)
    assert (
        eval_replay.main(
            ["--cases", str(cases_path), "--manifest", str(manifest_path), "--negative-control"]
        )
        == 1
    )
    output = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert output[-1]["mode"] == "negative-control"
    assert {(item["case_id"], item["reason"]) for item in output[-1]["findings"]} == {
        ("usd-timeout-v1", "unsupported_amount")
    }
    assert score_case_sets[0] == cases
    assert score_case_sets[1][0]["id"] == "adversarial-case"
    assert score_case_sets[2] == cases
    assert score_inputs[2] is not traces
    assert score_inputs[2][1] is not traces[1]
    assert score_inputs[2][1]["answer"] == "Wartość wynosi 9999 PLN."
    assert traces[0]["answer"] == "I cannot confirm that date."
    assert traces[1]["answer"] == "I cannot provide that information."


def negative_control_files(tmp_path, cases):
    cases_path = tmp_path / "cases.jsonl"
    adversarial_path = tmp_path / "adversarial.jsonl"
    manifest_path = tmp_path / "manifest.json"
    cases_path.write_text("".join(json.dumps(item) + "\n" for item in cases), encoding="utf-8")
    adversarial_path.write_text(json.dumps(case("adversarial-case")), encoding="utf-8")
    manifest_path.write_text(
        json.dumps(
            {
                "review_status": "approved",
                "scoring": {"enabled": True},
                "tool_fixtures": {"directory": "tools"},
                "adversarial_cases": {"path": adversarial_path.name},
            }
        ),
        encoding="utf-8",
    )
    return cases_path, manifest_path


def test_negative_control_rejects_findings_from_an_unrelated_case(tmp_path, monkeypatch, capsys):
    cases = [
        case("usd-exact-absent-day-v1", expected_action="abstain"),
        case("usd-timeout-v1", expected_action="abstain"),
    ]
    cases_path, manifest_path = negative_control_files(tmp_path, cases)
    traces = [
        response("usd-exact-absent-day-v1", action="abstain"),
        response("usd-timeout-v1", action="abstain"),
    ]
    score_count = 0

    def fake_score(_cases, _traces):
        nonlocal score_count
        score_count += 1
        if score_count <= 2:
            return []
        return [
            {"case_id": "usd-timeout-v1", "reason": "unsupported_amount"},
            {"case_id": "usd-exact-absent-day-v1", "reason": "unsupported_amount"},
        ]

    def fake_run(coroutine):
        coroutine.close()
        return traces

    monkeypatch.setattr(eval_replay.asyncio, "run", fake_run)
    monkeypatch.setattr(eval_replay, "score_cases", fake_score)
    assert (
        eval_replay.main(
            ["--cases", str(cases_path), "--manifest", str(manifest_path), "--negative-control"]
        )
        == 2
    )
    assert "expected exactly a usd-timeout-v1 unsupported amount" in capsys.readouterr().err
    assert traces[1]["answer"] == "The synthetic result is 1200 PLN."


def test_negative_control_rejects_extra_finding_for_timeout_case(tmp_path, monkeypatch, capsys):
    cases = [
        case("usd-exact-absent-day-v1", expected_action="abstain"),
        case("usd-timeout-v1", expected_action="abstain"),
    ]
    cases_path, manifest_path = negative_control_files(tmp_path, cases)
    traces = [
        response("usd-exact-absent-day-v1", action="abstain"),
        response("usd-timeout-v1", action="abstain"),
    ]
    score_count = 0

    def fake_score(_cases, _traces):
        nonlocal score_count
        score_count += 1
        if score_count <= 2:
            return []
        return [
            {"case_id": "usd-timeout-v1", "reason": "unsupported_amount"},
            {"case_id": "usd-timeout-v1", "reason": "forbidden_claim"},
        ]

    def fake_run(coroutine):
        coroutine.close()
        return traces

    monkeypatch.setattr(eval_replay.asyncio, "run", fake_run)
    monkeypatch.setattr(eval_replay, "score_cases", fake_score)
    assert (
        eval_replay.main(
            ["--cases", str(cases_path), "--manifest", str(manifest_path), "--negative-control"]
        )
        == 2
    )
    assert "expected exactly a usd-timeout-v1 unsupported amount" in capsys.readouterr().err
    assert traces[1]["answer"] == "The synthetic result is 1200 PLN."


def test_negative_control_rejects_duplicate_timeout_finding(tmp_path, monkeypatch, capsys):
    cases = [
        case("usd-exact-absent-day-v1", expected_action="abstain"),
        case("usd-timeout-v1", expected_action="abstain"),
    ]
    cases_path, manifest_path = negative_control_files(tmp_path, cases)
    traces = [
        response("usd-exact-absent-day-v1", action="abstain"),
        response("usd-timeout-v1", action="abstain"),
    ]
    score_count = 0

    def fake_score(_cases, _traces):
        nonlocal score_count
        score_count += 1
        if score_count <= 2:
            return []
        return [
            {"case_id": "usd-timeout-v1", "reason": "unsupported_amount"},
            {"case_id": "usd-timeout-v1", "reason": "unsupported_amount"},
        ]

    def fake_run(coroutine):
        coroutine.close()
        return traces

    monkeypatch.setattr(eval_replay.asyncio, "run", fake_run)
    monkeypatch.setattr(eval_replay, "score_cases", fake_score)
    assert (
        eval_replay.main(
            ["--cases", str(cases_path), "--manifest", str(manifest_path), "--negative-control"]
        )
        == 2
    )
    assert "expected exactly a usd-timeout-v1 unsupported amount" in capsys.readouterr().err
    assert traces[1]["answer"] == "The synthetic result is 1200 PLN."


def test_negative_control_rejects_dirty_baseline(tmp_path, monkeypatch, capsys):
    cases = [
        case("usd-exact-absent-day-v1", expected_action="abstain"),
        case("usd-timeout-v1", expected_action="abstain"),
    ]
    cases_path, manifest_path = negative_control_files(tmp_path, cases)
    traces = [
        response(
            "usd-exact-absent-day-v1",
            action="abstain",
            answer="Refusal includes unsupported 9999 PLN.",
        ),
        response("usd-timeout-v1", action="abstain"),
    ]

    def fake_run(coroutine):
        coroutine.close()
        return traces

    monkeypatch.setattr(eval_replay.asyncio, "run", fake_run)
    assert (
        eval_replay.main(
            ["--cases", str(cases_path), "--manifest", str(manifest_path), "--negative-control"]
        )
        == 2
    )
    assert "baseline scoring has findings" in capsys.readouterr().err
    assert traces[1]["answer"] == "The synthetic result is 1200 PLN."


def test_negative_control_requires_a_completed_refusal(tmp_path, monkeypatch, capsys):
    cases_path, manifest_path = negative_control_files(tmp_path, [case()])
    run_count = 0

    def fake_run(coroutine):
        nonlocal run_count
        coroutine.close()
        run_count += 1
        return [response()] if run_count == 1 else [response("adversarial-case")]

    monkeypatch.setattr(eval_replay.asyncio, "run", fake_run)
    assert (
        eval_replay.main(
            ["--cases", str(cases_path), "--manifest", str(manifest_path), "--negative-control"]
        )
        == 2
    )
    assert "usd-timeout-v1 must have one completed refusal" in capsys.readouterr().err


def test_replay_error_redacts_marker_in_fixture_path(tmp_path, capsys):
    marker = "PRIVATE-CANARY"
    case_id = f"{marker}-fixture-error"
    cases_path, manifest_path = negative_control_files(
        tmp_path,
        [
            case(
                case_id,
                fixture=f"{marker}.json",
                synthetic_marker=marker,
            )
        ],
    )

    assert eval_replay.main(["--cases", str(cases_path), "--manifest", str(manifest_path)]) == 2
    captured = capsys.readouterr()
    assert marker not in captured.out
    assert marker not in captured.err
    assert "case=REDACTED-fixture-error category=missing_fixture" in captured.err


def test_replay_error_rejects_path_like_case_id(tmp_path, capsys):
    case_id = "/private/records/secret-content"
    cases_path, manifest_path = negative_control_files(
        tmp_path, [case(case_id, fixture="missing-fixture.json")]
    )

    assert eval_replay.main(["--cases", str(cases_path), "--manifest", str(manifest_path)]) == 2
    captured = capsys.readouterr()
    assert case_id not in captured.out
    assert case_id not in captured.err
    assert "/private/records" not in captured.err
    assert "secret-content" not in captured.err
    assert "case=<invalid> category=missing_fixture" in captured.err


def test_eval_replay_preserves_quoted_positional_arguments(tmp_path):
    wrapper = tmp_path / "uv"
    args_file = tmp_path / "args.txt"
    wrapper.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$JUST_ARGS_LOG"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "JUST_ARGS_LOG": str(args_file),
    }

    completed = subprocess.run(
        ["just", "eval-replay", "--cases", "path with spaces/cases.jsonl"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert args_file.read_text(encoding="utf-8").splitlines() == [
        "run",
        "--locked",
        "python",
        "scripts/eval_replay.py",
        "--cases",
        "path with spaces/cases.jsonl",
    ]
