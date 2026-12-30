from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from agent.state import AgentState, Evidence, RequiredFact


def validated_required_evidence(
    required_facts: list[RequiredFact],
    evidence: list[Evidence],
    as_of: str | None = None,
) -> list[Evidence] | None:
    if not required_facts:
        return []

    selected = []
    for required in required_facts:
        matches = [item for item in evidence if item["required_fact"] == required]
        valid = [item for item in matches if item["status"] == "ok" and item["fact"]]
        if not valid or any(item["status"] != "ok" for item in matches):
            return None
        if any(not _fact_matches(required, item["fact"], item, as_of) for item in valid):
            return None
        if len({repr(sorted(item["fact"].items())) for item in valid}) != 1:
            return None
        if any(not item["source"] for item in valid):
            return None
        selected.extend(valid)
    return selected


def _fact_matches(
    required: RequiredFact, fact: dict, evidence: Evidence, as_of: str | None
) -> bool:
    source = evidence["source"]
    if source is None:
        return False

    if required["kind"] == "usd_mid":
        mid = _positive_decimal(fact.get("mid"))
        if fact.get("currency") != "USD" or mid is None:
            return False
        effective_date = fact.get("effective_date")
        try:
            observed = date.fromisoformat(effective_date)
        except (TypeError, ValueError):
            return False
        table_no = fact.get("table_no")
        fetched_at = fact.get("fetched_at")
        try:
            fetched = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
        except (AttributeError, TypeError, ValueError):
            return False
        if (
            not isinstance(table_no, str)
            or not table_no
            or fetched.tzinfo is None
            or fetched.utcoffset() != timezone.utc.utcoffset(fetched)
        ):
            return False
        if (
            evidence["evidence_id"] != f"nbp:A:USD:{observed}:{table_no}"
            or source.get("source") != "NBP"
            or source.get("author") != "NBP"
            or source.get("date") != observed.isoformat()
            or source.get("url") != f"https://api.nbp.pl/api/exchangerates/rates/A/USD/{observed}/"
        ):
            return False
        if required["mode"] == "exact":
            return required["requested_date"] == observed
        if required["requested_date"] is not None or as_of is None:
            return False
        try:
            age_days = (date.fromisoformat(as_of) - observed).days
        except (TypeError, ValueError):
            return False
        return 0 <= age_days <= 7

    amount = _positive_decimal(fact.get("amount"))
    year = required["year"]
    variant = required["variant"]
    revision = source.get("revision")
    prefix = f"limit:{year}:{variant}:"
    return (
        amount is not None
        and type(fact.get("year")) is int
        and fact.get("year") == year
        and fact.get("variant") == variant
        and source.get("date") == str(year)
        and bool(revision)
        and evidence["evidence_id"] == f"{prefix}{revision}"
        and bool(source.get("source"))
        and bool(source.get("author"))
        and bool(source.get("title"))
        and bool(source.get("url"))
    )


def _positive_decimal(value) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number > 0 else None


def build_annual_limit_evidence(
    required_facts: list[RequiredFact], limits_provider=None
) -> list[Evidence]:
    from agent.tools.calculator import ike_ikze_limits

    evidence = []
    for required in required_facts:
        if required["kind"] != "annual_limit":
            continue
        row = (
            limits_provider(required["year"], required["variant"])
            if limits_provider is not None
            else ike_ikze_limits(required["year"])
        )
        if row.get("effective_year") != required["year"]:
            evidence.append(
                {
                    "evidence_id": f"limit:{required['year']}:{required['variant']}:missing",
                    "required_fact": required,
                    "status": "missing",
                    "fact": None,
                    "source": None,
                }
            )
            continue

        category = required["variant"]
        fields = {
            "ike": ("ike_limit", "ike"),
            "ikze_default": ("ikze_limit_default", "ikze"),
            "ikze_self_employed": ("ikze_limit_self_employed", "ikze"),
        }.get(category)
        if fields is None:
            evidence.append(
                {
                    "evidence_id": f"limit:{required['year']}:{category}:invalid",
                    "required_fact": required,
                    "status": "invalid",
                    "fact": None,
                    "source": None,
                }
            )
            continue
        amount_key, source_key = fields
        source_text = row["sources"][source_key]
        if "source_metadata" in row:
            metadata_by_source = row["source_metadata"]
            if not isinstance(metadata_by_source, dict) or source_key not in metadata_by_source:
                raise ValueError("Annual limit source metadata is missing")
            source_metadata = metadata_by_source[source_key]
        else:
            source_metadata = {
                "source": "Monitor Polski",
                "author": "Rzeczpospolita Polska",
                "title": f"Roczny limit {category}",
                "url": row["source_urls"][source_key],
                "revision": source_text,
            }
        if not isinstance(source_metadata, dict) or any(
            not isinstance(source_metadata.get(key), str) or not source_metadata[key]
            for key in ("source", "author", "title", "url", "revision")
        ):
            raise ValueError("Annual limit source metadata is incomplete")
        revision = source_metadata["revision"]
        evidence.append(
            {
                "evidence_id": f"limit:{required['year']}:{category}:{revision}",
                "required_fact": required,
                "status": "ok",
                "fact": {
                    "amount": Decimal(str(row[amount_key])),
                    "year": row["effective_year"],
                    "variant": category,
                },
                "source": {**source_metadata, "date": str(required["year"])},
            }
        )
    return evidence


def add_annual_limit_evidence(state: AgentState, limits_provider=None) -> dict:
    annual_facts = [
        fact for fact in state.get("required_facts", []) if fact["kind"] == "annual_limit"
    ]
    return {
        "evidence": state.get("evidence", [])
        + build_annual_limit_evidence(annual_facts, limits_provider)
    }
