"""Typed live NBP exchange-rate lookups."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Callable, Literal, TypedDict
from zoneinfo import ZoneInfo

import requests

log = logging.getLogger(__name__)

_BASE = "https://api.nbp.pl/api/exchangerates/rates/A"
_TIMEOUT = 10
_TABLE_NUMBER = re.compile(r"(?P<number>[0-9]{3})/A/NBP/(?P<year>[0-9]{4})")
CURRENCIES = ("EUR", "USD", "CHF", "GBP")
_SESSION = requests.Session()
_SESSION.headers.update({"Accept": "application/json"})


class NbpRate(TypedDict):
    code: str
    currency: str
    mid: Decimal
    effective_date: date
    table_no: str


class NbpResult(TypedDict):
    status: Literal["ok", "missing", "unavailable", "invalid", "stale"]
    rate: NbpRate | None
    fetched_at: datetime
    error: str | None


def fetch_nbp_rate(
    code: str = "USD",
    requested_date: date | None = None,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    session: requests.Session | None = None,
    as_of: date | None = None,
) -> NbpResult:
    """Fetch and validate one table A rate, exact when a date is supplied."""
    fetched_at = clock().astimezone(timezone.utc)
    fetched_date = as_of or fetched_at.astimezone(ZoneInfo("Europe/Warsaw")).date()
    endpoint = (
        f"{_BASE}/{code}/{requested_date.isoformat()}" if requested_date else f"{_BASE}/{code}"
    )
    try:
        response = (session or _SESSION).get(f"{endpoint}/?format=json", timeout=_TIMEOUT)
        response.raise_for_status()
        data = response.json()
    except requests.HTTPError as exc:
        status = (
            "missing"
            if requested_date and exc.response is not None and exc.response.status_code == 404
            else "unavailable"
        )
        log.warning("NBP rate fetch failed for %s: %s", code, exc)
        return {"status": status, "rate": None, "fetched_at": fetched_at, "error": str(exc)}
    except (requests.RequestException, ValueError) as exc:
        log.warning("NBP rate fetch failed for %s: %s", code, exc)
        return {"status": "unavailable", "rate": None, "fetched_at": fetched_at, "error": str(exc)}

    try:
        row = data["rates"][0]
        effective_date = date.fromisoformat(row["effectiveDate"])
        table_no = row["no"]
        currency = data["currency"]
        if not isinstance(table_no, str):
            raise ValueError("NBP table number must be a string")
        if not isinstance(currency, str):
            raise ValueError("NBP currency must be a string")
        rate: NbpRate = {
            "code": data["code"],
            "currency": currency,
            "mid": Decimal(str(row["mid"])),
            "effective_date": effective_date,
            "table_no": table_no,
        }
        table_match = _TABLE_NUMBER.fullmatch(rate["table_no"])
        if (
            data["table"] != "A"
            or rate["code"] != code
            or not table_match
            or int(table_match["number"]) == 0
            or int(table_match["year"]) != effective_date.year
            or not rate["mid"].is_finite()
            or rate["mid"] <= 0
            or (requested_date is not None and effective_date != requested_date)
        ):
            raise ValueError("NBP response does not match the requested rate")
    except (KeyError, IndexError, TypeError, ValueError, InvalidOperation) as exc:
        return {"status": "invalid", "rate": None, "fetched_at": fetched_at, "error": str(exc)}

    if effective_date > fetched_date:
        return {
            "status": "invalid",
            "rate": None,
            "fetched_at": fetched_at,
            "error": "future effective date",
        }
    if requested_date is None and (fetched_date - effective_date).days > 7:
        return {
            "status": "stale",
            "rate": rate,
            "fetched_at": fetched_at,
            "error": "rate is older than seven days",
        }
    return {"status": "ok", "rate": rate, "fetched_at": fetched_at, "error": None}


def fetch_exchange_rates(
    *, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
) -> str:
    """Fetch current currencies once each and format them for the prompt."""
    fetched = clock()
    fetched_at = fetched.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    as_of = fetched.astimezone(ZoneInfo("Europe/Warsaw")).date()
    lines = [f"Kursy walut NBP (tabela A, pobrano: {fetched_at})"]
    for code in CURRENCIES:
        result = fetch_nbp_rate(code, clock=clock, as_of=as_of)
        rate = result["rate"] if result["status"] == "ok" else None
        if rate:
            lines.append(
                f"  {rate['code']} ({rate['currency']}): {rate['mid']:.4f} PLN "
                f"[data: {rate['effective_date']}, tabela: {rate['table_no']}]"
            )
        else:
            lines.append(f"  {code}: niedostępny")
    return "\n".join(lines)


def fetch_nbp_rates() -> str:
    """Main entry point - returns all available live NBP data as formatted string."""
    return fetch_exchange_rates() + (
        "\n\nUwaga: Stawki WIBOR i WIRON są publikowane przez GPW Benchmark "
        "(gpwbenchmark.pl), nie przez NBP API. "
        "Stopa referencyjna NBP jest ogłaszana przez Radę Polityki Pieniężnej."
    )


if __name__ == "__main__":
    print(fetch_nbp_rates())
