from __future__ import annotations

import logging
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

ROOT = Path(__file__).parent.parent.parent
load_dotenv(ROOT / ".env")

from agent.state import AgentState, AnnualLimit, RequiredFact, UsdMid
from agent.llm_config import create_chat_model, get_llm_settings
from agent.prompts.classify import CLASSIFY_SYSTEM, CLASSIFY_USER

log = logging.getLogger(__name__)

GRADER_MODEL = get_llm_settings().grader_model


class ClassifyResult(BaseModel):
    query_type: Literal["factual", "calculation", "comparison", "advice", "profile_update"] = (
        "factual"
    )
    needs_live_data: bool = False


@lru_cache(maxsize=1)
def _get_llm() -> ChatOpenAI:
    return create_chat_model(GRADER_MODEL, temperature=0)


def classify(state: AgentState, llm: ChatOpenAI | None = None) -> dict:
    llm = llm or _get_llm()
    question = state["question"]
    try:
        result: ClassifyResult = llm.with_structured_output(
            ClassifyResult, method="json_mode"
        ).invoke(
            [
                SystemMessage(content=CLASSIFY_SYSTEM),
                HumanMessage(content=CLASSIFY_USER.format(question=question)),
            ]
        )
        query_type = result.query_type
        needs_live = result.needs_live_data
    except Exception as exc:
        # Visible error — not silent. Fallback keeps the graph alive but
        # "factual, no live data" is wrong for most questions, so log at ERROR
        # so LangSmith and local logs both surface this.
        log.error(
            "Classify structured output failed (%s) — defaulting to factual",
            type(exc).__name__,
        )
        query_type = "factual"
        needs_live = False

    required_facts, clarification = parse_required_facts(question, state.get("as_of", ""))
    if required_facts:
        needs_live = needs_live or any(fact["kind"] == "usd_mid" for fact in required_facts)
    log.info("Classify: query_type=%s needs_live_data=%s", query_type, needs_live)
    output = {
        "query_type": query_type,
        "needs_live_data": needs_live,
        "required_facts": required_facts,
    }
    if clarification:
        output["decision"] = {"action": "clarify", "reason": clarification}
    return output


_USD = re.compile(r"\b(?:usd|dolar(?:a|y|ów)?|dollar)\b", re.IGNORECASE)
_LIMIT = re.compile(r"\b(?:limit(?:y|u|ów)?|wpłacić|wpłata|składk[aię]|roczny)\b", re.I)
_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_YEAR = re.compile(r"\b(?:w\s+)?(20\d{2})\s*(?:r(?:oku)?\.?)?\b", re.I)
_TODAY = re.compile(r"\b(?:today|dziś|dzisiaj)\b", re.I)
_CURRENT_YEAR = re.compile(
    r"\b(?:w\s+tym\s+roku|w\s+bieżącym\s+roku|w\s+obecnym\s+roku|"
    r"roku\s+bieżąc\w*|tegoroczn\w*|"
    r"this\s+year|current\s+year|aktualn\w*\s+rok\w*)\b",
    re.I,
)


def _belongs_to_usd(question: str, position: int) -> bool:
    usd_positions = [match.start() for match in _USD.finditer(question)]
    limit_positions = [match.start() for match in re.finditer(r"\b(?:IKE|IKZE)\b", question, re.I)]
    closest_usd = min((abs(position - item) for item in usd_positions), default=None)
    closest_limit = min((abs(position - item) for item in limit_positions), default=None)
    return closest_usd is not None and (closest_limit is None or closest_usd < closest_limit)


def parse_required_facts(question: str, as_of: str) -> tuple[list[RequiredFact], str | None]:
    """Extract only the supported, explicitly requested facts from the original question."""
    facts: list[RequiredFact] = []
    clarification = None

    if _USD.search(question):
        explicit_dates = [
            match.group(0)
            for match in _DATE.finditer(question)
            if _belongs_to_usd(question, match.start())
        ]
        if explicit_dates:
            try:
                requested_date = date.fromisoformat(explicit_dates[0])
                if len(set(explicit_dates)) > 1:
                    raise ValueError("conflicting dates")
                facts.append(UsdMid(kind="usd_mid", mode="exact", requested_date=requested_date))
            except ValueError:
                clarification = "invalid_usd_date"
        elif any(_belongs_to_usd(question, match.start()) for match in _TODAY.finditer(question)):
            try:
                requested_date = date.fromisoformat(as_of)
            except ValueError:
                clarification = "invalid_as_of_date"
            else:
                facts.append(UsdMid(kind="usd_mid", mode="exact", requested_date=requested_date))
        else:
            facts.append(UsdMid(kind="usd_mid", mode="latest", requested_date=None))

    ikze = bool(re.search(r"\bIKZE\b", question, re.I))
    ike = bool(re.search(r"\bIKE\b", question, re.I))
    if (ikze or ike) and _LIMIT.search(question):
        limit_dates = [
            match
            for match in _DATE.finditer(question)
            if not _belongs_to_usd(question, match.start())
        ]
        try:
            for match in limit_dates:
                date.fromisoformat(match.group(0))
        except ValueError:
            return facts, "invalid_limit_date"
        years = [
            match.group(1)
            for match in _YEAR.finditer(question)
            if not _belongs_to_usd(question, match.start())
        ]
        if len(set(years)) > 1:
            clarification = clarification or "conflicting_limit_years"
            return facts, clarification
        if years:
            year = int(years[0])
        elif any(
            not _belongs_to_usd(question, match.start())
            for match in _CURRENT_YEAR.finditer(question)
        ) or any(
            not _belongs_to_usd(question, match.start()) for match in _TODAY.finditer(question)
        ):
            try:
                year = date.fromisoformat(as_of).year
            except ValueError:
                clarification = clarification or "invalid_as_of_date"
                return facts, clarification
        else:
            return facts, "missing_limit_year"
        if ikze:
            self_employed = bool(
                re.search(
                    r"\b(?:JDG|samozatrudn\w*|działalnoś[ćc] gospodarcza|"
                    r"prowadząc\w*\s+działalnoś[ćc]|self-employed)\b",
                    question,
                    re.I,
                )
            )
            no_business = bool(
                re.search(
                    r"\b(?:bez|nieprowadząc\w*)\s+działalnoś(?:ć|ci)\b",
                    question,
                    re.I,
                )
            )
            general = bool(re.search(r"\b(?:ogóln\w*|oba|obie|both|wszystk\w*)\b", question, re.I))
            personal = bool(
                re.search(
                    r"\b(?:mój|moje|moja|osobist\w*|personal|dla mnie|w moim przypadku)\b",
                    question,
                    re.I,
                )
            )
            if self_employed:
                variants = ["ikze_self_employed"]
            elif no_business:
                variants = ["ikze_default"]
            elif general:
                variants = ["ikze_default", "ikze_self_employed"]
            elif personal:
                clarification = clarification or "missing_ikze_category"
                variants = []
            else:
                variants = ["ikze_default", "ikze_self_employed"]
            facts.extend(
                AnnualLimit(kind="annual_limit", year=year, variant=variant) for variant in variants
            )
        if ike:
            facts.append(AnnualLimit(kind="annual_limit", year=year, variant="ike"))
    return facts, clarification
