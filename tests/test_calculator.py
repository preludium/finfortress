from agent.tools.calculator import (
    belka_tax,
    bk2_overpayment,
    cash_allocation,
    ike_ikze_limits,
    ikze_tax_shield,
    mortgage_vs_investment,
    retirement_projector,
)


def test_ikze_shield_caps_contribution_at_annual_limit():
    result = ikze_tax_shield(20_000, 0.12, year=2025)
    assert result["contribution_effective"] == 10_407.60
    assert result["tax_saving_pln"] == 1_248.91


def test_limits_report_remaining_headroom_without_negative_values():
    result = ike_ikze_limits(2026, ytd_ike=30_000, ytd_ikze=1_000)
    assert result["ike_remaining"] == 0.0
    assert result["ikze_remaining_default"] == 10_304.0
    assert result["effective_year"] == 2026
    assert result["source_urls"]["ike"].endswith("/text.pdf")
    assert result["source_urls"]["ikze"] == "https://monitorpolski.gov.pl/M2025000115601.pdf"
    assert result["source_urls"]["ike"] != result["source_urls"]["ikze"]


def test_sourced_limits_cover_2022_and_2026_without_fallback():
    old = ike_ikze_limits(2022)
    current = ike_ikze_limits(2026)

    assert old["ike_limit"] == 17_766.0
    assert old["ikze_limit_default"] == 7_106.40
    assert old["ikze_limit_self_employed"] == 10_659.60
    assert old["effective_year"] == 2022
    assert current["ike_limit"] == 28_260.0
    assert current["ikze_limit_default"] == 11_304.0
    assert current["ikze_limit_self_employed"] == 16_956.0
    assert current["effective_year"] == 2026


def test_ikze_limits_have_distinct_official_provenance_for_each_year():
    expected = {
        2022: (7_106.40, 10_659.60, "M2021000105501.pdf"),
        2023: (8_322.0, 12_483.0, "M2022000100601.pdf"),
        2024: (9_388.80, 14_083.20, "M2023000133901.pdf"),
        2025: (10_407.60, 15_611.40, "M2024000105501.pdf"),
        2026: (11_304.0, 16_956.0, "M2025000115601.pdf"),
    }

    for year, (default, self_employed, pdf) in expected.items():
        limits = ike_ikze_limits(year)
        assert limits["ikze_limit_default"] == default
        assert limits["ikze_limit_self_employed"] == self_employed
        assert limits["source_urls"]["ikze"] == f"https://monitorpolski.gov.pl/{pdf}"
        assert limits["source_urls"]["ike"] != limits["source_urls"]["ikze"]
        shield = ikze_tax_shield(20_000, 0.12, year=year)
        assert shield["source_url"] == limits["source_urls"]["ikze"]


def test_unsupported_2027_has_no_invented_ikze_source():
    result = ike_ikze_limits(2027)

    assert "source_urls" not in result


def test_unsupported_limit_year_is_explicit_and_never_uses_latest_row():
    result = ike_ikze_limits(2027)

    assert result["year"] == 2027
    assert "ike_limit" not in result
    assert "unsupported" in result["note"]


def test_zero_is_an_explicit_unsupported_year():
    result = ike_ikze_limits(0)

    assert result["year"] == 0
    assert "ike_limit" not in result


def test_unsupported_ikze_shield_does_not_apply_another_year_limit():
    result = ikze_tax_shield(20_000, 0.12, year=2027)

    assert "annual_limit" not in result
    assert "unsupported" in result["note"]


def test_cash_allocation_reports_missing_ikze_limit_for_unsupported_year():
    result = cash_allocation(1_000, year=2027)

    assert "ikze_separate" not in result
    assert "unsupported" in result["ikze_limit_note"]


def test_cash_allocation_requires_ikze_category_and_reports_provenance():
    unresolved = cash_allocation(1_000, year=2026)
    assert "ikze_separate" not in unresolved
    assert "category is unresolved" in unresolved["ikze_limit_note"]
    assert "effective year 2026" in unresolved["ikze_limit_note"]

    resolved = cash_allocation(1_000, year=2026, ikze_self_employed=False)
    assert "11 304 PLN" in resolved["ikze_separate"]
    assert "effective year 2026" in resolved["ikze_separate"]
    assert "source: M.P. 2025 poz. 1156" in resolved["ikze_separate"]


def test_cash_allocation_labels_supplied_ikze_as_remaining_headroom_without_limit_source():
    result = cash_allocation(1_000, ikze_remaining=2_500, year=2026)

    assert "caller-supplied remaining headroom (2 500 PLN)" in result["ikze_separate"]
    assert "PLN limit" not in result["ikze_separate"]
    assert "M.P. 2025 poz. 1156" not in result["ikze_separate"]
    assert "monitorpolski.gov.pl" not in result["ikze_separate"]


def test_belka_tax_is_exempt_inside_ike_and_applied_outside():
    assert belka_tax(100, in_ike=True)["tax"] == 0.0
    assert belka_tax(100)["net_gain"] == 81.0


def test_ikze_tax_result_does_not_conflate_payout_and_early_return():
    result = belka_tax(100, in_ikze=True)

    assert result["tax"] == 0.0
    assert "payout and early return have different rules" in result["note"]
    assert "marginal rate" not in result["note"]


def test_mortgage_comparison_uses_after_tax_return():
    result = mortgage_vs_investment(100_000, 0.075, 0.08)
    assert result["effective_investment_return"] == 0.0648
    assert result["recommendation"] == "overpay mortgage"


def test_cash_allocation_fills_ike_before_remainder():
    result = cash_allocation(30_000, ike_remaining=26_019, ikze_remaining=0)
    assert "IKE" in result["step1"]
    assert "COI obligacje" in result["step2"]


def test_bk2_overpayment_flags_unsafe_lockup_payment():
    result = bk2_overpayment(
        balance=400_000,
        full_monthly_rate=0.06 / 12,
        overpayment=50_000,
        subsidy_end="2030-01-01",
        loan_end="2045-01-01",
        origination_date="2025-01-01",
        own_contribution=160_000,
    )
    assert result["subsidy_at_risk"] is True
    assert result["recommendation"] in {"overpay", "invest"}


def test_retirement_projector_rejects_non_positive_horizon():
    assert retirement_projector(100_000, 0) == {"note": "years must be > 0"}
