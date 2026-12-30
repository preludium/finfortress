from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

ROOT = Path(__file__).parent.parent.parent
load_dotenv(ROOT / ".env")

from agent.state import AgentState, Citation
from agent.llm_config import create_chat_model, get_llm_settings
from agent.evidence import validated_required_evidence
from agent.prompts.generate import GENERATE_SYSTEM, GENERATE_USER, ADVICE_DISCLAIMER

log = logging.getLogger(__name__)

LLM_MODEL = get_llm_settings().answer_model
GRADE_THRESHOLD = float(os.getenv("GRADE_THRESHOLD", "0.6"))


class _CitationModel(BaseModel):
    evidence_id: str = ""
    source: str = ""
    author: str = ""
    url: str = ""
    title: str = ""
    date: str = ""


class _GenerateResult(BaseModel):
    answer: str = ""
    citations: list[_CitationModel] = Field(default_factory=list)
    confidence: str = "low"
    disclaimer: Optional[str] = None


@lru_cache(maxsize=1)
def _get_llm() -> ChatOpenAI:
    return create_chat_model(LLM_MODEL, temperature=0.2)


def _confidence(avg_grade: float) -> str:
    if avg_grade >= 0.8:
        return "high"
    if avg_grade >= GRADE_THRESHOLD:
        return "medium"
    return "low"


def _format_history(history: list) -> str:
    if not history:
        return ""
    turns = history[-5:]
    lines = ["HISTORIA ROZMOWY (ostatnie tury — uwzględnij przy odpowiedzi):"]
    for turn in turns:
        lines.append(f"Użytkownik: {turn['question']}")
        answer_preview = turn["answer"][:400]
        if len(turn["answer"]) > 400:
            answer_preview += "…"
        lines.append(f"Asystent: {answer_preview}")
    return "\n".join(lines)


def _format_context(chunks) -> str:
    parts = []
    for i, doc in enumerate(chunks, 1):
        meta = doc.metadata
        fields = [
            f"{key}={meta[key]}"
            for key in ("source", "author", "date", "title", "url")
            if isinstance(meta.get(key), str) and meta[key].strip()
        ]
        header = " | ".join(fields) or "metadata unavailable"
        parts.append(f"[context:{i}] {header}\n{doc.page_content[:800]}")
    return "\n\n".join(parts)


def build_generate_node(
    profile_block: str = "",
    llm: ChatOpenAI | None = None,
    clock: Callable = lambda: datetime.now(timezone.utc),
) -> Callable[[AgentState], dict]:

    def generate(state: AgentState) -> dict:
        if (state.get("decision") or {}).get("action") == "clarify":
            return clarify(state)
        scoped_evidence = validated_required_evidence(
            state.get("required_facts", []),
            state.get("evidence", []),
            state.get("as_of"),
        )
        if state.get("required_facts") and scoped_evidence is None:
            return _refusal(state, "Required financial evidence is unavailable or conflicting.")
        provider = llm or _get_llm()
        question = state["question"]
        context = state.get("context", [])
        query_type = state.get("query_type", "factual")
        avg_grade = state.get("avg_grade", 0.0)
        live_data = state.get("live_data")
        live_sources = state.get("live_sources", [])
        history = list(state.get("history") or [])
        calc_result = state.get("calc_result")
        if calc_result and not _supported_calc_result(calc_result):
            return _ordinary_refusal(state, "Calculator result was not verified.")
        if live_data and not _valid_live_sources(live_data, live_sources):
            return _ordinary_refusal(state, "Live data has no validated source evidence.")
        today = state.get("as_of") or clock().strftime("%Y-%m-%d")
        # Calculator and live data are deterministic — RAG grade is irrelevant for confidence
        if calc_result or live_data:
            confidence = "high"
        else:
            confidence = _confidence(avg_grade)

        disclaimer_block = (
            f"Disclaimer to include: {ADVICE_DISCLAIMER}" if query_type == "advice" else ""
        )
        live_data_block = _format_live_data(live_data, live_sources)
        calc_result_block = (
            f"Calculator result (exact — use these numbers, do not recalculate): {calc_result}"
            if calc_result
            else ""
        )
        evidence_block = ""
        if scoped_evidence:
            evidence_block = (
                "Validated required evidence (cite evidence_id exactly):\n"
                + "\n".join(
                    f"{item['evidence_id']}: fact={item['fact']}; source={item['source']}"
                    for item in scoped_evidence
                )
            )

        system = GENERATE_SYSTEM.format(today=today)
        user = GENERATE_USER.format(
            question=question,
            query_type=query_type,
            avg_grade=avg_grade,
            confidence=confidence,
            today=today,
            history_block=_format_history(history),
            profile_block=profile_block,
            disclaimer_block=disclaimer_block,
            live_data_block=live_data_block,
            calc_result_block=calc_result_block,
            context_text="\n\n".join(
                part for part in (evidence_block, _format_context(context)) if part
            ),
        )

        log.info("Generate | model=%s confidence=%s chunks=%d", LLM_MODEL, confidence, len(context))
        messages = [SystemMessage(content=system), HumanMessage(content=user)]
        try:
            result: _GenerateResult = provider.with_structured_output(
                _GenerateResult, method="json_mode"
            ).invoke(messages)
            answer = result.answer
            citations: list[Citation] = []
            if scoped_evidence:
                evidence_by_id = {item["evidence_id"]: item for item in scoped_evidence}
                requested_ids = list(
                    dict.fromkeys(citation.evidence_id for citation in result.citations)
                )
                if (
                    not requested_ids
                    or any(evidence_id not in evidence_by_id for evidence_id in requested_ids)
                    or not {item["evidence_id"] for item in scoped_evidence}.issubset(requested_ids)
                ):
                    return _refusal(state, "Generated answer did not cite validated evidence.")
                citations = [
                    {
                        **{
                            key: value
                            for key, value in evidence_by_id[evidence_id]["source"].items()
                            if key in {"source", "author", "url", "title", "date"}
                        },
                        "evidence_id": evidence_id,
                    }
                    for evidence_id in requested_ids
                ]
                answer = _render_required_facts(state["required_facts"], scoped_evidence)
                if calc_result:
                    answer += f"\n\nWynik obliczenia: {calc_result}"
                    citations.append(_calculator_citation(today))
            else:
                citations = _validated_context_citations(result.citations, context, live_sources)
                requested_ids = list(dict.fromkeys(c.evidence_id for c in result.citations))
                inline_ids = re.findall(r"\[((?:context|live):\d+)\]", result.answer)
                inline_refs = re.findall(r"\[([^\[\]]+)\]", result.answer)
                allowed_calc_ref = f"Kalkulator FinFortress, {today}"
                if (
                    (context and not requested_ids and not calc_result)
                    or (live_data and not any(ref.startswith("live:") for ref in inline_ids))
                    or len(citations) != len(requested_ids)
                    or set(inline_ids) != set(requested_ids)
                    or any(
                        "," in token and not (calc_result and token == allowed_calc_ref)
                        for token in inline_refs
                    )
                    or re.search(r"https?://", result.answer, re.IGNORECASE)
                ):
                    return _ordinary_refusal(state, "Generated answer cited unavailable sources.")
                if not result.answer.strip():
                    return _ordinary_refusal(state, "Generated answer was empty.")
                answer = _render_context_references(result.answer, citations)
                if calc_result:
                    citations.append(_calculator_citation(today))
        except Exception as exc:
            log.warning("Generate structured output failed (%s)", type(exc).__name__)
            return (
                _refusal(state, "Structured answer validation failed.")
                if scoped_evidence
                else _ordinary_refusal(state, "Structured answer validation failed.")
            )

        disclaimer = ADVICE_DISCLAIMER if query_type == "advice" else None
        history.append({"question": question, "answer": answer})
        log.info("Generated answer (%d chars), history now %d turns", len(answer), len(history))

        output = {
            "answer": answer,
            "citations": citations,
            "confidence": confidence,
            "disclaimer": disclaimer,
            "history": history[-10:],
        }
        if scoped_evidence:
            output.update(decision={"action": "answer", "reason": None}, give_up=False)
        return output

    return generate


def _refusal(state: AgentState, reason: str) -> dict:
    missing = [
        _required_fact_label(fact)
        for fact in state.get("required_facts", [])
        if validated_required_evidence([fact], state.get("evidence", []), state.get("as_of"))
        is None
    ]
    answer = "Nie mogę udzielić odpowiedzi, ponieważ nie mam zweryfikowanych danych dla wymaganych faktów."
    if missing:
        answer += "\nBrak zweryfikowanego wsparcia dla: " + ", ".join(missing) + "."
    return {
        "answer": answer,
        "citations": [],
        "confidence": "low",
        "disclaimer": ADVICE_DISCLAIMER if state.get("query_type") == "advice" else None,
        "give_up": True,
        "decision": {"action": "abstain", "reason": reason},
    }


def _ordinary_refusal(state: AgentState, reason: str) -> dict:
    return {
        "answer": "Nie mogę bezpiecznie przygotować odpowiedzi na podstawie zweryfikowanych źródeł.",
        "citations": [],
        "confidence": "low",
        "disclaimer": ADVICE_DISCLAIMER if state.get("query_type") == "advice" else None,
        "give_up": True,
        "decision": {"action": "abstain", "reason": reason},
    }


def _validated_context_citations(model_citations, context, live_sources=None) -> list[Citation]:
    live_sources = live_sources or []
    available: dict[str, Citation] = {}
    for i, doc in enumerate(context, 1):
        metadata = doc.metadata
        source = _metadata_text(metadata, "source")
        if source:
            available[f"context:{i}"] = {
                "source": source,
                "author": _metadata_text(metadata, "author"),
                "url": _metadata_text(metadata, "url"),
                "title": _metadata_text(metadata, "title"),
                "date": _metadata_text(metadata, "date"),
                "evidence_id": f"context:{i}",
            }
    for source in live_sources:
        evidence_id = source.get("evidence_id", "")
        if evidence_id and _metadata_text(source, "source"):
            available[evidence_id] = {
                "source": _metadata_text(source, "source"),
                "author": _metadata_text(source, "author"),
                "url": _metadata_text(source, "url"),
                "title": _metadata_text(source, "title"),
                "date": _metadata_text(source, "date"),
                "evidence_id": evidence_id,
            }
    citations = []
    seen = set()
    for citation in model_citations:
        evidence_id = citation.evidence_id
        if evidence_id not in available:
            continue
        if evidence_id not in seen:
            citations.append(available[evidence_id])
            seen.add(evidence_id)
    return citations


def _metadata_text(metadata: dict, key: str) -> str:
    value = metadata.get(key)
    return value.strip() if isinstance(value, str) else ""


def _valid_live_sources(live_data, live_sources) -> bool:
    return bool(
        isinstance(live_data, str)
        and live_data.strip()
        and live_sources
        and all(
            isinstance(item, dict)
            and all(
                _metadata_text(item, key)
                for key in ("evidence_id", "source", "url", "date", "content")
            )
            for item in live_sources
        )
        and "\n\n".join(item["content"] for item in live_sources) == live_data
    )


def _format_live_data(live_data, live_sources) -> str:
    if not live_data or not _valid_live_sources(live_data, live_sources):
        return ""
    return "\n\n".join(
        f"[{source['evidence_id']}] {source['source']} | {source['date']} | {source['url']}\n{source['content']}"
        for source in live_sources
    )


def _render_context_references(answer: str, citations: list[Citation]) -> str:
    rendered = answer
    for citation in citations:
        evidence_id = citation["evidence_id"]
        details = ", ".join(
            item for item in (citation["source"], citation["author"], citation["date"]) if item
        )
        rendered = rendered.replace(f"[{evidence_id}]", f"[{details}]")
    return rendered


def _calculator_citation(today: str) -> Citation:
    return {
        "source": "Kalkulator FinFortress",
        "author": "FinFortress",
        "url": "",
        "title": "Wynik obliczenia",
        "date": today,
    }


def _supported_calc_result(value) -> bool:
    if not isinstance(value, str) or not value.startswith("Calculator (") or len(value) > 4000:
        return False
    numbers = re.findall(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?", value)
    return bool(numbers) and not re.search(r"\b(?:nan|inf|infinity)\b", value, re.IGNORECASE)


def _required_fact_label(fact) -> str:
    if fact["kind"] == "usd_mid":
        return "kursu USD"
    variant = {
        "ike": "IKE",
        "ikze_default": "IKZE (limit podstawowy)",
        "ikze_self_employed": "IKZE (limit osoby prowadzącej działalność)",
    }.get(fact["variant"], "nieznanej kategorii limitu")
    return f"limitu {variant} w {fact['year']} roku"


def clarify(state: AgentState) -> dict:
    reason = (state.get("decision") or {}).get("reason")
    questions = {
        "invalid_usd_date": "Podaj poprawną datę w formacie RRRR-MM-DD.",
        "invalid_limit_date": "Podaj poprawną datę dla limitu.",
        "invalid_as_of_date": "Nie mogę ustalić daty. Spróbuj ponownie później.",
        "conflicting_limit_years": "Którego roku limitu dotyczy pytanie?",
        "missing_limit_year": "Dla którego roku chcesz poznać limit?",
        "missing_ikze_category": "Czy prowadzisz działalność gospodarczą?",
    }
    return {
        "answer": questions.get(reason, "Doprecyzuj proszę swoje pytanie."),
        "citations": [],
        "confidence": "low",
        "disclaimer": ADVICE_DISCLAIMER if state.get("query_type") == "advice" else None,
        "give_up": False,
        "decision": {"action": "clarify", "reason": reason},
    }


def _render_required_facts(required_facts, evidence) -> str:
    lines = []
    for required in required_facts:
        item = next(
            evidence_item
            for evidence_item in evidence
            if evidence_item["required_fact"] == required
        )
        fact = item["fact"]
        if required["kind"] == "usd_mid":
            if str(fact["table_no"]).startswith("SIM-"):
                lines.append(
                    f"Symulowany kurs USD z {fact['effective_date']}: "
                    f"{fact['mid']} PLN za 1 USD (wartość testowa, nieoficjalna)."
                )
            else:
                lines.append(
                    f"Kurs średni NBP z {fact['effective_date']}: {fact['mid']} PLN za 1 USD."
                )
        else:
            variant = {
                "ike": "IKE",
                "ikze_default": "IKZE (limit podstawowy)",
                "ikze_self_employed": "IKZE (osoba prowadząca działalność)",
            }[required["variant"]]
            if str(item["source"]["source"]).startswith("SIMULATED"):
                lines.append(
                    f"Symulowany limit {variant} w {required['year']} roku: "
                    f"{fact['amount']} PLN (wartość testowa, nieoficjalna)."
                )
            else:
                lines.append(f"Limit {variant} w {required['year']} roku: {fact['amount']} PLN.")
    return "\n".join(lines)
