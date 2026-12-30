from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Callable, List, Literal, Optional
from zoneinfo import ZoneInfo

from langchain_core.documents import Document
from typing_extensions import NotRequired, TypedDict


class Citation(TypedDict):
    source: str
    author: str
    url: str
    title: str
    date: str
    evidence_id: NotRequired[str]


class UsdMid(TypedDict):
    kind: Literal["usd_mid"]
    mode: Literal["latest", "exact"]
    requested_date: date | None


class AnnualLimit(TypedDict):
    kind: Literal["annual_limit"]
    year: int
    variant: Literal["ike", "ikze_default", "ikze_self_employed"]


RequiredFact = UsdMid | AnnualLimit


class Evidence(TypedDict):
    evidence_id: str
    required_fact: RequiredFact
    status: Literal["ok", "missing", "unavailable", "invalid", "stale"]
    fact: dict[str, str | int | Decimal] | None
    source: dict[str, str] | None


class Decision(TypedDict):
    action: Literal["answer", "clarify", "abstain"]
    reason: str | None


class RetrievalTrace(TypedDict):
    dense_chunk_ids: list[str]
    sparse_chunk_ids: list[str]
    fused_chunk_ids: list[str]
    sparse_search_ran: bool
    used_fallback_ids: bool


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def warsaw_date(instant: datetime) -> date:
    return instant.astimezone(ZoneInfo("Europe/Warsaw")).date()


def new_turn_state(
    question: str,
    *,
    history: list[dict] | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> AgentState:
    """Create isolated input state for one invocation."""
    state = {
        key: value.copy() if isinstance(value, list) else value
        for key, value in INITIAL_STATE.items()
    }
    state.update(
        question=question,
        history=list(history or []),
        as_of=warsaw_date(clock()).isoformat(),
        required_facts=[],
        evidence=[],
        decision=None,
    )
    return state  # type: ignore[return-value]


class AgentState(TypedDict):
    question: str
    query_type: Literal["factual", "calculation", "comparison", "advice", "profile_update"]
    needs_live_data: bool
    context: List[Document]
    avg_grade: float
    needs_rewrite: bool
    stale_data: bool
    rewrite_count: int
    current_query: Optional[str]  # None = use question; set by rewrite node
    live_data: Optional[str]
    live_sources: list[dict[str, str]]
    answer: Optional[str]
    citations: Optional[List[Citation]]
    confidence: Optional[Literal["high", "medium", "low"]]
    disclaimer: Optional[str]
    give_up: bool
    history: List[dict]  # [{"question": ..., "answer": ...}, ...]
    calc_result: Optional[str]  # formatted output from calculator tool
    as_of: str
    required_facts: list[RequiredFact]
    evidence: list[Evidence]
    decision: Decision | None
    retrieval_trace: RetrievalTrace


INITIAL_STATE: AgentState = {
    "question": "",
    "query_type": "factual",
    "needs_live_data": False,
    "context": [],
    "avg_grade": 0.0,
    "needs_rewrite": False,
    "stale_data": False,
    "rewrite_count": 0,
    "current_query": None,
    "live_data": None,
    "live_sources": [],
    "answer": None,
    "citations": None,
    "confidence": None,
    "disclaimer": None,
    "give_up": False,
    "history": [],
    "calc_result": None,
    "as_of": "",
    "required_facts": [],
    "evidence": [],
    "decision": None,
    "retrieval_trace": {
        "dense_chunk_ids": [],
        "sparse_chunk_ids": [],
        "fused_chunk_ids": [],
        "sparse_search_ran": False,
        "used_fallback_ids": False,
    },
}
