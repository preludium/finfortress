from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import requests

from agent.evidence import validated_required_evidence
from agent.nodes.fetch_live import build_fetch_live_node
from agent.tools.nbp_rates import fetch_nbp_rate


NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)


def response(
    *,
    code="USD",
    mid="4.1234",
    effective="2026-12-28",
    table="200/A/NBP/2026",
    table_type="A",
    currency=None,
):
    result = Mock()
    result.raise_for_status.return_value = None
    result.json.return_value = {
        "code": code,
        "table": table_type,
        "currency": currency or ("dolar amerykański" if code == "USD" else "euro"),
        "rates": [{"mid": mid, "effectiveDate": effective, "no": table}],
    }
    return result


def session_for(result):
    session = Mock()
    session.get.return_value = result
    return session


def test_rejects_wrong_currency_and_malformed_decimal():
    wrong = fetch_nbp_rate(session=session_for(response(code="EUR")), clock=lambda: NOW)
    malformed = fetch_nbp_rate(
        session=session_for(response(mid="not-a-decimal")), clock=lambda: NOW
    )
    assert wrong["status"] == "invalid"
    assert malformed["status"] == "invalid"


def test_rejects_non_string_currency():
    result = fetch_nbp_rate(session=session_for(response(currency=42)), clock=lambda: NOW)
    assert result["status"] == "invalid"
    assert result["rate"] is None


def test_rejects_non_table_a_response():
    result = fetch_nbp_rate(
        session=session_for(response(table="200/B/NBP/2026")), clock=lambda: NOW
    )
    assert result["status"] == "invalid"


def test_rejects_table_b_even_with_a_formatted_table_number():
    result = fetch_nbp_rate(session=session_for(response(table_type="B")), clock=lambda: NOW)
    assert result["status"] == "invalid"


def test_non_string_table_number_is_typed_invalid():
    result = fetch_nbp_rate(session=session_for(response(table=200)), clock=lambda: NOW)
    assert result["status"] == "invalid"
    assert result["rate"] is None


def test_table_number_requires_full_nbpa_format():
    malformed = fetch_nbp_rate(session=session_for(response(table="/A")), clock=lambda: NOW)
    valid = fetch_nbp_rate(session=session_for(response(table="001/A/NBP/2026")), clock=lambda: NOW)
    assert malformed["status"] == "invalid"
    assert valid["status"] == "ok"


def test_latest_inclusive_seven_days_and_rejects_eight_days_or_future():
    def at(effective):
        return fetch_nbp_rate(session=session_for(response(effective=effective)), clock=lambda: NOW)

    assert at("2026-12-21")["status"] == "ok"
    assert at("2026-12-20")["status"] == "stale"
    assert at("2026-12-29")["status"] == "invalid"


def test_freshness_uses_warsaw_date_at_utc_day_boundary():
    boundary = datetime(2026, 12, 27, 23, 30, tzinfo=timezone.utc)

    def at(effective):
        return fetch_nbp_rate(
            session=session_for(response(effective=effective)),
            clock=lambda: boundary,
        )

    assert at("2026-12-21")["status"] == "ok"
    assert at("2026-12-20")["status"] == "stale"
    assert at("2026-12-28")["status"] == "ok"


def test_turn_date_and_utc_fetch_time_survive_warsaw_midnight(monkeypatch):
    from agent.tools import nbp_rates

    warsaw = ZoneInfo("Europe/Warsaw")
    clock_values = iter(
        [
            datetime(2026, 12, 27, 23, 59, tzinfo=warsaw),
            datetime(2026, 12, 28, 0, 1, tzinfo=warsaw),
        ]
    )

    def clock():
        return next(clock_values)

    monkeypatch.setattr(
        nbp_rates._SESSION,
        "get",
        lambda *args, **kwargs: response(effective="2026-12-20"),
    )
    required = {"kind": "usd_mid", "mode": "latest", "requested_date": None}
    result = build_fetch_live_node(clock=clock)(
        {
            "needs_live_data": True,
            "question": "Jaki jest kurs USD?",
            "as_of": "2026-12-27",
            "required_facts": [required],
        }
    )
    evidence = result["evidence"][0]
    assert evidence["status"] == "ok"
    assert evidence["fact"]["fetched_at"] == "2026-12-27T23:01:00+00:00"
    assert validated_required_evidence([required], [evidence], "2026-12-27") == [evidence]


def test_http_errors_and_exact_holiday_are_typed_without_substitution():
    exact_holiday = Mock()
    exact_holiday.raise_for_status.side_effect = requests.HTTPError(
        "not found", response=Mock(status_code=404)
    )
    unavailable = Mock()
    unavailable.raise_for_status.side_effect = requests.HTTPError(
        "server error", response=Mock(status_code=503)
    )
    assert (
        fetch_nbp_rate(
            requested_date=date(2026, 12, 25),
            session=session_for(exact_holiday),
            clock=lambda: NOW,
        )["status"]
        == "missing"
    )
    assert (
        fetch_nbp_rate(session=session_for(unavailable), clock=lambda: NOW)["status"]
        == "unavailable"
    )


def test_exact_historical_match_is_ok_even_when_old_and_requires_equality():
    matched = fetch_nbp_rate(
        requested_date=date(2020, 1, 2),
        session=session_for(response(effective="2020-01-02", table="001/A/NBP/2020")),
        clock=lambda: NOW,
    )
    mismatched = fetch_nbp_rate(
        requested_date=date(2020, 1, 2),
        session=session_for(response(effective="2020-01-03", table="001/A/NBP/2020")),
        clock=lambda: NOW,
    )
    assert matched["status"] == "ok"
    assert matched["rate"]["mid"] == Decimal("4.1234")
    assert mismatched["status"] == "invalid"


def test_fetch_node_uses_one_eur_request_and_returns_typed_evidence(monkeypatch):
    from agent.tools import nbp_rates

    calls = []

    def mocked(code="USD", requested_date=None, *, clock, as_of=None):
        calls.append(code)
        return {
            "status": "ok",
            "rate": {
                "code": code,
                "currency": "euro" if code == "EUR" else "dolar amerykański",
                "mid": Decimal("4.20"),
                "effective_date": date(2026, 12, 28),
                "table_no": "200/A/NBP/2026",
            },
            "fetched_at": NOW,
            "error": None,
        }

    monkeypatch.setattr(nbp_rates, "fetch_nbp_rate", mocked)
    node = build_fetch_live_node(clock=lambda: NOW)
    result = node(
        {
            "needs_live_data": True,
            "question": "Jaki jest kurs USD?",
            "required_facts": [{"kind": "usd_mid", "mode": "latest", "requested_date": None}],
        }
    )
    assert calls == ["USD"]
    assert result["evidence"][0]["status"] == "ok"
    assert result["evidence"][0]["fact"]["mid"] == Decimal("4.20")


def test_required_usd_fact_fetches_for_dolar_without_keyword_match(monkeypatch):
    from agent.tools import nbp_rates

    calls = []

    def mocked(code="USD", requested_date=None, *, clock, as_of=None):
        calls.append(code)
        return {
            "status": "ok",
            "rate": {
                "code": code,
                "currency": "dolar amerykański",
                "mid": Decimal("4.20"),
                "effective_date": date(2026, 12, 28),
                "table_no": "200/A/NBP/2026",
            },
            "fetched_at": NOW,
            "error": None,
        }

    monkeypatch.setattr(nbp_rates, "fetch_nbp_rate", mocked)
    result = build_fetch_live_node(clock=lambda: NOW)(
        {
            "needs_live_data": True,
            "question": "Jaki jest dolar?",
            "required_facts": [{"kind": "usd_mid", "mode": "latest", "requested_date": None}],
        }
    )
    assert calls == ["USD"]
    assert result["evidence"][0]["status"] == "ok"


def test_node_does_not_make_a_second_eur_request_for_etf(monkeypatch):
    from agent.tools import nbp_rates

    calls = []

    def mocked(code="USD", requested_date=None, *, clock, as_of=None):
        calls.append(code)
        return {
            "status": "ok",
            "rate": {
                "code": code,
                "currency": "euro" if code == "EUR" else code,
                "mid": Decimal("4.20"),
                "effective_date": date(2026, 12, 28),
                "table_no": "200/A/NBP/2026",
            },
            "fetched_at": NOW,
            "error": None,
        }

    monkeypatch.setattr(nbp_rates, "fetch_nbp_rate", mocked)
    build_fetch_live_node(
        snapshot={"etf_positions": [{"ticker": "VWCE"}]},
        etf_prices=lambda positions, eur_pln=None: f"EUR={eur_pln}",
        clock=lambda: NOW,
    )({"needs_live_data": True, "question": "Jaki jest kurs USD i wartość VWCE?"})
    assert calls.count("EUR") == 1


def test_usd_and_etf_fetch_usd_and_eur_once_and_reuse_eur(monkeypatch):
    from agent.tools import nbp_rates

    calls = []

    def mocked(code="USD", requested_date=None, *, clock, as_of=None):
        calls.append((code, requested_date, clock()))
        if code == "EUR":
            return {
                "status": "ok",
                "rate": {
                    "code": "EUR",
                    "currency": "euro",
                    "mid": Decimal("4.31"),
                    "effective_date": date(2026, 12, 28),
                    "table_no": "200/A/NBP/2026",
                },
                "fetched_at": NOW,
                "error": None,
            }
        return {
            "status": "ok",
            "rate": {
                "code": "USD",
                "currency": "dolar amerykański",
                "mid": Decimal("4.20"),
                "effective_date": date(2026, 12, 28),
                "table_no": "200/A/NBP/2026",
            },
            "fetched_at": NOW,
            "error": None,
        }

    monkeypatch.setattr(nbp_rates, "fetch_nbp_rate", mocked)
    etf_calls = []
    result = build_fetch_live_node(
        snapshot={"etf_positions": [{"ticker": "VWCE"}]},
        etf_prices=lambda positions, eur_pln=None: etf_calls.append(eur_pln) or "valued",
        clock=lambda: NOW,
    )(
        {
            "needs_live_data": True,
            "question": "Jaki jest kurs USD i wartość VWCE?",
            "required_facts": [{"kind": "usd_mid", "mode": "latest", "requested_date": None}],
        }
    )
    assert [call[0] for call in calls] == ["USD", "EUR"]
    assert all(call[2] == NOW for call in calls)
    assert etf_calls == [4.31]
    assert result["evidence"][0]["status"] == "ok"


def test_eur_failure_does_not_change_usd_evidence_or_call_etf_tool(monkeypatch):
    from agent.tools import nbp_rates

    def mocked(code="USD", requested_date=None, *, clock, as_of=None):
        if code == "EUR":
            return {
                "status": "unavailable",
                "rate": None,
                "fetched_at": clock(),
                "error": "offline",
            }
        return {
            "status": "ok",
            "rate": {
                "code": "USD",
                "currency": "dolar amerykański",
                "mid": Decimal("4.20"),
                "effective_date": date(2026, 12, 28),
                "table_no": "200/A/NBP/2026",
            },
            "fetched_at": clock(),
            "error": None,
        }

    monkeypatch.setattr(nbp_rates, "fetch_nbp_rate", mocked)
    etf_calls = []
    result = build_fetch_live_node(
        snapshot={"etf_positions": [{"ticker": "VWCE"}]},
        etf_prices=lambda *args, **kwargs: etf_calls.append(args) or "should not run",
        clock=lambda: NOW,
    )(
        {
            "needs_live_data": True,
            "question": "Jaki jest kurs USD i wartość VWCE?",
            "required_facts": [{"kind": "usd_mid", "mode": "latest", "requested_date": None}],
        }
    )
    assert result["evidence"][0]["status"] == "ok"
    assert result["evidence"][0]["fact"]["mid"] == Decimal("4.20")
    assert etf_calls == []
    assert "unavailable" in result["live_data"]


def test_eur_only_lookup_does_not_create_usd_evidence(monkeypatch):
    from agent.tools import nbp_rates

    called = []

    def mocked(code="USD", requested_date=None, *, clock, as_of=None):
        called.append(code)
        return {
            "status": "unavailable",
            "rate": None,
            "fetched_at": clock(),
            "error": "offline",
        }

    monkeypatch.setattr(nbp_rates, "fetch_nbp_rate", mocked)
    result = build_fetch_live_node(
        snapshot={"etf_positions": [{"ticker": "VWCE"}]},
        etf_prices=lambda *args, **kwargs: "should not run",
        clock=lambda: NOW,
    )({"needs_live_data": True, "question": "Ile warte jest VWCE?"})
    assert called == ["EUR"]
    assert "evidence" not in result


def test_injected_string_provider_never_makes_hidden_eur_http_call(monkeypatch):
    from agent.tools import nbp_rates

    def reject_http(*args, **kwargs):
        raise AssertionError("injected NBP providers must not trigger HTTP")

    monkeypatch.setattr(nbp_rates._SESSION, "get", reject_http)
    etf_calls = []
    result = build_fetch_live_node(
        nbp_rates=lambda: "USD: 4.20 PLN",
        snapshot={"etf_positions": [{"ticker": "VWCE"}]},
        etf_prices=lambda *args, **kwargs: etf_calls.append(args) or "valued",
        clock=lambda: NOW,
    )(
        {
            "needs_live_data": True,
            "question": "Jaki jest kurs USD i wartość VWCE?",
            "required_facts": [{"kind": "usd_mid", "mode": "latest", "requested_date": None}],
        }
    )
    assert "ETF valuation unavailable" in result["live_data"]
    assert etf_calls == []


def test_default_nbp_render_keeps_wibor_wiron_source_warning(monkeypatch):
    from agent.tools import nbp_rates

    def mocked(code="USD", requested_date=None, *, clock, as_of=None):
        return {
            "status": "unavailable",
            "rate": None,
            "fetched_at": clock(),
            "error": "offline",
        }

    monkeypatch.setattr(nbp_rates, "fetch_nbp_rate", mocked)
    result = build_fetch_live_node(clock=lambda: NOW)(
        {"needs_live_data": True, "question": "Jaki jest WIBOR?"}
    )
    assert "GPW Benchmark" in result["live_data"]
    assert "Stopa referencyjna NBP" in result["live_data"]
