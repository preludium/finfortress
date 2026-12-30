from datetime import date
from types import SimpleNamespace
from typing import cast

from agent.nodes.calculate import build_calculate_node
from agent.nodes.classify import classify, parse_required_facts
from agent.state import AgentState, AnnualLimit, UsdMid


def test_usd_exact_latest_today_and_mixed_requests():
    exact, issue = parse_required_facts("Kurs USD z 2026-03-04", "2026-12-28")
    assert issue is None
    assert exact == [UsdMid(kind="usd_mid", mode="exact", requested_date=date(2026, 3, 4))]

    latest, issue = parse_required_facts("Jaki jest najnowszy kurs USD?", "2026-12-28")
    assert issue is None
    assert latest == [UsdMid(kind="usd_mid", mode="latest", requested_date=None)]

    today, issue = parse_required_facts("Kurs USD dzisiaj", "2026-12-28")
    assert issue is None
    assert today == [UsdMid(kind="usd_mid", mode="exact", requested_date=date(2026, 12, 28))]

    mixed, issue = parse_required_facts(
        "Kurs USD z 2026-03-04 i limit IKE w 2025 roku", "2026-12-28"
    )
    assert issue is None
    assert mixed == [
        UsdMid(kind="usd_mid", mode="exact", requested_date=date(2026, 3, 4)),
        AnnualLimit(kind="annual_limit", year=2025, variant="ike"),
    ]


def test_general_ikze_request_includes_both_categories():
    facts, issue = parse_required_facts("Podaj ogólny limit IKZE w 2026 roku", "2026-12-28")
    assert issue is None
    assert facts == [
        AnnualLimit(kind="annual_limit", year=2026, variant="ikze_default"),
        AnnualLimit(kind="annual_limit", year=2026, variant="ikze_self_employed"),
    ]


def test_limit_year_is_not_substituted_and_other_currencies_are_not_usd():
    facts, issue = parse_required_facts("Limit IKE w 2030 roku", "2026-12-28")
    assert issue is None
    assert facts == [AnnualLimit(kind="annual_limit", year=2030, variant="ike")]

    facts, issue = parse_required_facts("Jaki jest kurs EUR?", "2026-12-28")
    assert facts == []
    assert issue is None


def test_usd_latest_and_iso_dated_ike_limit_stay_separate():
    facts, issue = parse_required_facts(
        "Jaki jest najnowszy kurs USD i limit IKE na 2026-03-04?",
        "2026-12-28",
    )
    assert issue is None
    assert facts == [
        UsdMid(kind="usd_mid", mode="latest", requested_date=None),
        AnnualLimit(kind="annual_limit", year=2026, variant="ike"),
    ]


def test_today_on_ike_does_not_make_latest_usd_exact():
    facts, issue = parse_required_facts(
        "Jaki jest najnowszy kurs USD i limit IKE na dziś?",
        "2026-12-28",
    )
    assert issue is None
    assert facts == [
        UsdMid(kind="usd_mid", mode="latest", requested_date=None),
        AnnualLimit(kind="annual_limit", year=2026, variant="ike"),
    ]


def test_invalid_ike_calendar_date_is_rejected_before_year_extraction():
    facts, issue = parse_required_facts(
        "Jaki jest limit IKE na 2026-02-30?",
        "2026-12-28",
    )
    assert facts == []
    assert issue == "invalid_limit_date"


def test_ike_requires_stated_year_unless_current_year_is_explicit():
    facts, issue = parse_required_facts("Jaki limit IKE?", "2026-12-28")
    assert facts == []
    assert issue == "missing_limit_year"

    facts, issue = parse_required_facts("Jaki limit IKE w tym roku?", "2026-12-28")
    assert issue is None
    assert facts == [AnnualLimit(kind="annual_limit", year=2026, variant="ike")]


def test_usd_year_does_not_fill_ike_year_but_ike_scoped_year_does():
    facts, issue = parse_required_facts(
        "Kurs USD w 2025 roku i limit IKE?",
        "2026-12-28",
    )
    assert facts == [UsdMid(kind="usd_mid", mode="latest", requested_date=None)]
    assert issue == "missing_limit_year"

    facts, issue = parse_required_facts(
        "Kurs USD w 2025 roku i limit IKE w 2026 roku",
        "2026-12-28",
    )
    assert issue is None
    assert facts == [
        UsdMid(kind="usd_mid", mode="latest", requested_date=None),
        AnnualLimit(kind="annual_limit", year=2026, variant="ike"),
    ]


def test_samozatrudniony_maps_to_ikze_self_employed():
    facts, issue = parse_required_facts(
        "Jaki limit IKZE ma samozatrudniony w 2026 roku?",
        "2026-12-28",
    )
    assert issue is None
    assert facts == [AnnualLimit(kind="annual_limit", year=2026, variant="ikze_self_employed")]


def test_ikze_business_phrases_select_one_category():
    facts, issue = parse_required_facts(
        "Jaki jest symulowany limit IKZE dla osoby bez działalności w 2026 roku?",
        "2026-12-28",
    )
    assert issue is None
    assert facts == [AnnualLimit(kind="annual_limit", year=2026, variant="ikze_default")]

    facts, issue = parse_required_facts(
        "Jaki jest symulowany limit IKZE dla osoby prowadzącej działalność w 2026 roku?",
        "2026-12-28",
    )
    assert issue is None
    assert facts == [AnnualLimit(kind="annual_limit", year=2026, variant="ikze_self_employed")]


def test_invalid_date_and_personal_category_are_clarified():
    facts, issue = parse_required_facts("Kurs USD z 2026-02-30", "2026-12-28")
    assert facts == []
    assert issue == "invalid_usd_date"

    facts, issue = parse_required_facts("Jaki jest mój limit IKZE w 2026 roku?", "2026-12-28")
    assert facts == []
    assert issue == "missing_ikze_category"


def test_classify_populates_typed_requirements_from_original_question():
    class FakeLLM:
        def with_structured_output(self, *_args, **_kwargs):
            return self

        def invoke(self, _messages):
            return SimpleNamespace(query_type="factual", needs_live_data=False)

    state = {
        "question": "Podaj kurs USD z 2026-03-04 i limit IKE w 2025 roku",
        "as_of": "2026-12-28",
    }
    output = classify(state, llm=FakeLLM())
    assert output["required_facts"] == [
        UsdMid(kind="usd_mid", mode="exact", requested_date=date(2026, 3, 4)),
        AnnualLimit(kind="annual_limit", year=2025, variant="ike"),
    ]
    assert output["needs_live_data"] is True

    state["question"] = "Jaki jest mój limit IKZE w 2026 roku?"
    output = classify(state, llm=FakeLLM())
    assert output["required_facts"] == []
    assert output["decision"] == {"action": "clarify", "reason": "missing_ikze_category"}


def test_rewrite_text_cannot_replace_or_reinterpret_original_requirements():
    original = "Kurs USD z 2026-03-04"
    required, issue = parse_required_facts(original, "2026-12-28")
    rewritten = "Najnowszy kurs EUR"
    rewritten_requirements, rewritten_issue = parse_required_facts(rewritten, "2026-12-28")

    assert issue is rewritten_issue is None
    assert required == [UsdMid(kind="usd_mid", mode="exact", requested_date=date(2026, 3, 4))]
    assert rewritten_requirements == []


def test_calculate_skips_tool_when_classification_requires_clarification():
    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("calculation must not run before clarification")

    node = build_calculate_node(llm=fail_if_called)
    state = cast(
        AgentState,
        {
            "query_type": "calculation",
            "question": "Jaki jest mój limit IKZE?",
            "decision": {
                "action": "clarify",
                "reason": "missing_ikze_category",
            },
        },
    )
    assert node(state) == {"calc_result": None}
