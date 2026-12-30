from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime, timezone
from typing import Callable

from agent.state import AgentState, Evidence, UsdMid, warsaw_date
from agent.tools.nbp_rates import NbpResult

log = logging.getLogger(__name__)

_OBLIGACJE_KEYWORDS = re.compile(
    r"\b(obligacje?|COI|EDO|OTS|ROR|DOR|TOS|ROS|ROD|skarbowe|oprocentowanie obligacji)\b",
    re.IGNORECASE,
)
_NBP_KEYWORDS = re.compile(
    r"\b(kurs|walut[ay]|EUR|USD|CHF|GBP|wymiana|WIBOR|WIRON|stopa referencyjna|NBP)\b",
    re.IGNORECASE,
)
_ETF_KEYWORDS = re.compile(
    r"\b(portfel|pozycj[aęi]|wart[oó]ść|ile warte|zysk|strat[aę]|ETF|VWCE|IWDA|ISAC|CSPX|EUNL|AGGH|VAGP)\b",
    re.IGNORECASE,
)


def build_fetch_live_node(
    profile_text: str = "",
    snapshot: dict | None = None,
    *,
    nbp_rates: Callable[[], str | dict[str, NbpResult]] | None = None,
    eur_pln_rate: Callable[[], float] | None = None,
    obligacje_rates: Callable[[], str] | None = None,
    etf_prices: Callable[..., str] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> Callable[[AgentState], dict]:

    def fetch_live(state: AgentState) -> dict:
        """Fetch live data when classify flagged needs_live_data=True."""
        if not state.get("needs_live_data"):
            return {"live_data": None}

        question = state["question"]
        parts: list[str] = []
        live_sources: list[dict[str, str]] = []
        evidence: list[Evidence] = []
        eur_pln: float | None = None

        def append_live(text: str, source: str, url: str) -> None:
            if text:
                parts.append(text)
                live_sources.append(
                    {
                        "evidence_id": f"live:{len(live_sources) + 1}",
                        "source": source,
                        "author": "",
                        "url": url,
                        "title": source,
                        "date": as_of.isoformat(),
                        "content": text,
                    }
                )

        requested = next(
            (fact for fact in state.get("required_facts", []) if fact.get("kind") == "usd_mid"),
            None,
        )
        as_of = date.fromisoformat(state["as_of"]) if state.get("as_of") else warsaw_date(clock())
        needs_nbp = bool(_NBP_KEYWORDS.search(question)) or requested is not None
        needs_etf = bool(_ETF_KEYWORDS.search(question))
        if needs_nbp or needs_etf:
            log.info("fetch_live: fetching NBP rates")
            try:
                provider_rates: dict[str, NbpResult] | None = None
                if nbp_rates is not None and needs_nbp:
                    supplied = nbp_rates()
                    if isinstance(supplied, str):
                        append_live(
                            supplied,
                            "NBP",
                            "https://api.nbp.pl/api/exchangerates/",
                        )
                    else:
                        provider_rates = supplied

                from agent.tools.nbp_rates import CURRENCIES, fetch_nbp_rate

                requested_date = (
                    requested.get("requested_date")
                    if requested and requested.get("mode") == "exact"
                    else None
                )
                if nbp_rates is not None and needs_etf and eur_pln_rate is not None:
                    try:
                        candidate = eur_pln_rate()
                        if math.isfinite(candidate) and candidate > 0:
                            eur_pln = candidate
                    except Exception as exc:
                        log.warning("NBP EUR fetch failed (%s)", type(exc).__name__)
                if provider_rates is not None:
                    codes = list(provider_rates)
                elif nbp_rates is not None:
                    codes = []
                elif needs_etf and not needs_nbp:
                    codes = ["EUR"]
                else:
                    codes = ["USD"] if requested else list(CURRENCIES)
                if (
                    provider_rates is None
                    and nbp_rates is None
                    and needs_etf
                    and "EUR" not in codes
                ):
                    codes.append("EUR")
                rendered = [f"Kursy walut NBP (tabela A, pobrano: {clock().isoformat()})"]
                usd_result: NbpResult | None = None
                for code in codes:
                    rate_result = (
                        provider_rates[code]
                        if provider_rates is not None
                        else fetch_nbp_rate(
                            code,
                            requested_date if code == "USD" else None,
                            clock=clock,
                            as_of=as_of,
                        )
                    )
                    if code == "USD":
                        usd_result = rate_result
                    rate = rate_result["rate"] if rate_result["status"] == "ok" else None
                    if rate:
                        rendered.append(
                            f"  {code} ({rate['currency']}): {rate['mid']:.4f} PLN "
                            f"[data: {rate['effective_date']}, tabela: {rate['table_no']}]"
                        )
                        if code == "EUR":
                            eur_pln = float(rate["mid"])
                    else:
                        rendered.append(f"  {code}: niedostępny")
                if provider_rates is not None or nbp_rates is None or not needs_nbp:
                    rendered.append(
                        "\nUwaga: Stawki WIBOR i WIRON są publikowane przez GPW Benchmark "
                        "(gpwbenchmark.pl), nie przez NBP API. "
                        "Stopa referencyjna NBP jest ogłaszana przez Radę Polityki Pieniężnej."
                    )
                    append_live(
                        "\n".join(rendered),
                        "NBP",
                        "https://api.nbp.pl/api/exchangerates/",
                    )
                if requested and usd_result is not None:
                    evidence.append(_usd_evidence(requested, usd_result))
            except Exception as exc:
                log.warning("NBP fetch failed (%s)", type(exc).__name__)

        if _OBLIGACJE_KEYWORDS.search(question):
            log.info("fetch_live: fetching obligacje rates")
            try:
                bond_provider = obligacje_rates
                if bond_provider is None:
                    from agent.tools.obligacje_rates import fetch_obligacje_rates

                    bond_provider = fetch_obligacje_rates
                append_live(
                    bond_provider(),
                    "obligacjeskarbowe.pl",
                    "https://www.obligacjeskarbowe.pl/",
                )
            except Exception as exc:
                log.warning("Obligacje fetch failed (%s)", type(exc).__name__)

        if _ETF_KEYWORDS.search(question):
            log.info("fetch_live: fetching ETF portfolio prices")
            try:
                from agent.tools.etf_prices import parse_etf_positions

                price_provider = etf_prices
                if price_provider is None:
                    from agent.tools.etf_prices import fetch_etf_prices

                    price_provider = fetch_etf_prices
                # Prefer structured snapshot parser; fall back to regex on raw text
                if snapshot and snapshot.get("etf_positions"):
                    positions = snapshot["etf_positions"]
                    log.info("fetch_live: using %d position(s) from snapshot", len(positions))
                elif profile_text:
                    positions = parse_etf_positions(profile_text)
                else:
                    positions = []
                if positions and eur_pln is not None:
                    append_live(
                        price_provider(positions, eur_pln=eur_pln),
                        "Yahoo Finance",
                        "https://finance.yahoo.com/",
                    )
                elif positions:
                    parts.append("ETF valuation unavailable: NBP EUR/PLN unavailable.")
                else:
                    log.info("fetch_live: no ETF positions found in profile")
            except Exception as exc:
                log.warning("ETF price fetch failed (%s)", type(exc).__name__)

        live_data = "\n\n".join(p for p in parts if p) or None
        if live_data:
            log.info("fetch_live: got %d chars of live data", len(live_data))
        else:
            log.warning(
                "fetch_live: needs_live_data=True but no keyword matched — confidence will be low"
            )

        result = {"live_data": live_data, "needs_live_data": bool(live_data)}
        if live_sources:
            result["live_sources"] = live_sources
        if evidence:
            result["evidence"] = evidence
        return result

    return fetch_live


def _usd_evidence(required: UsdMid, result: NbpResult) -> Evidence:
    rate = result["rate"]
    effective_date = rate["effective_date"] if rate else required.get("requested_date")
    evidence_id = (
        f"nbp:A:USD:{effective_date}:{rate['table_no']}"
        if rate
        else f"nbp:A:USD:{effective_date or 'latest'}"
    )
    source = (
        {
            "source": "NBP",
            "author": "NBP",
            "url": f"https://api.nbp.pl/api/exchangerates/rates/A/USD/{effective_date}/",
            "title": f"NBP table A {rate['table_no']}",
            "date": effective_date.isoformat(),
        }
        if rate
        else None
    )
    fact = (
        {
            "currency": "USD",
            "mid": rate["mid"],
            "effective_date": rate["effective_date"].isoformat(),
            "table_no": rate["table_no"],
            "fetched_at": result["fetched_at"].isoformat(),
        }
        if rate and result["status"] == "ok"
        else None
    )
    return {
        "evidence_id": evidence_id,
        "required_fact": required,
        "status": result["status"],
        "fact": fact,
        "source": source if fact else None,
    }
