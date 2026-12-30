from __future__ import annotations

import asyncio
import logging
import os
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

warnings.filterwarnings("ignore", message="Api key is used with an insecure connection")

import aiosqlite
from dotenv import load_dotenv
from langchain_core.messages import BaseMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel
from qdrant_client import QdrantClient

ROOT = Path(__file__).parent.parent
load_dotenv(ROOT / ".env")

from agent.state import AgentState, new_turn_state, utc_now
from agent.evidence import add_annual_limit_evidence, validated_required_evidence
from agent.nodes.calculate import build_calculate_node
from agent.nodes.classify import classify
from agent.nodes.fallback import fallback
from agent.nodes.fetch_live import build_fetch_live_node
from agent.nodes.generate import build_generate_node, clarify
from agent.nodes.grade import build_grade_node
from agent.nodes.rerank import build_rerank_node
from agent.nodes.retrieve import build_retrieve_node
from agent.nodes.profile_suggest import build_profile_suggest_node
from agent.nodes.rewrite import rewrite
from agent.profile import load_profile, format_profile_block, parse_snapshot
from ingest.utils.embeddings import E5Embeddings

log = logging.getLogger(__name__)

MAX_REWRITES = int(os.getenv("MAX_REWRITES", "2"))
GRADE_THRESHOLD = float(os.getenv("GRADE_THRESHOLD", "0.6"))
QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "polish_finance")
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY") or None
MEMORY_DB = ROOT / "data" / "memory.sqlite"


class StructuredProvider(Protocol):
    def invoke(self, messages: list[BaseMessage]) -> Any: ...

    async def ainvoke(self, messages: list[BaseMessage]) -> Any: ...


class ChatProvider(Protocol):
    def invoke(self, messages: list[BaseMessage]) -> Any: ...

    def with_structured_output(
        self, schema: type[BaseModel], **kwargs: Any
    ) -> StructuredProvider: ...


@dataclass(frozen=True)
class GraphProviders:
    classify: ChatProvider | None = None
    calculate: ChatProvider | None = None
    grade: ChatProvider | None = None
    generate: ChatProvider | None = None
    rewrite: ChatProvider | None = None
    profile_suggest: ChatProvider | None = None
    nbp_rates: Callable[[], str] | None = None
    eur_pln_rate: Callable[[], float] | None = None
    obligacje_rates: Callable[[], str] | None = None
    etf_prices: Callable[..., str] | None = None
    annual_limits: Callable[[int, str], dict] | None = None


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


def _route_after_classify(state: AgentState) -> str:
    if (state.get("decision") or {}).get("action") == "clarify":
        return "clarify"
    if state.get("query_type") == "profile_update":
        return "profile_suggest"
    return "fetch_live"


def _reset_turn(state: AgentState, clock=utc_now) -> AgentState:
    return new_turn_state(state["question"], history=state.get("history"), clock=clock)


def _route_after_grade(state: AgentState) -> str:
    required_facts = state.get("required_facts", [])
    if required_facts:
        if (
            validated_required_evidence(
                required_facts, state.get("evidence", []), state.get("as_of")
            )
            is None
        ):
            log.info("Required evidence is incomplete or conflicting; routing to scoped abstention")
        # A required fact is governed by its typed evidence, not by an unrelated
        # retrieval score or a rewrite budget.
        return "generate"
    if any(item.get("status") != "ok" for item in state.get("evidence", [])):
        return "fallback"
    if not state.get("needs_rewrite", False):
        return "generate"
    # Live data or a calculator result covers the answer — skip rewrite loop.
    # RAG context quality is irrelevant when the primary source is a live API or formula.
    if state.get("live_data"):
        log.info("Live data present — skipping rewrite loop, proceeding to generate")
        return "generate"
    if state.get("calc_result"):
        log.info("Calc result present — skipping rewrite loop, proceeding to generate")
        return "generate"
    if state.get("rewrite_count", 0) >= MAX_REWRITES:
        if state.get("avg_grade", 0.0) >= GRADE_THRESHOLD:
            log.info(
                "Max rewrites reached but avg_grade=%.2f — generating with low confidence",
                state["avg_grade"],
            )
            return "generate"
        log.info("Max rewrites (%d) reached — falling back", MAX_REWRITES)
        return "fallback"
    return "rewrite"


# ---------------------------------------------------------------------------
# Graph builder
# ---------------------------------------------------------------------------


def build_workflow(
    qdrant_client: QdrantClient | None = None,
    embedder: E5Embeddings | None = None,
    clock=utc_now,
    profile: str | None = None,
    retrieval=None,
    providers: GraphProviders | None = None,
    reranker=None,
    replay: bool = False,
) -> StateGraph:
    """Build the workflow with optional pre-built dependencies for testing."""

    profile_was_injected = profile is not None
    if replay and profile is None:
        profile = ""

    if profile is None:
        profile = load_profile()
    if profile:
        log.info("User profile loaded (%d chars)", len(profile))
    else:
        log.info("No user_profile.md found — answering without personal context")

    snapshot = parse_snapshot(profile) if profile else None
    profile_block = format_profile_block(profile)
    if retrieval is None:
        if qdrant_client is None:
            kwargs = {"url": QDRANT_URL}
            if QDRANT_API_KEY:
                kwargs["api_key"] = QDRANT_API_KEY
            qdrant_client = QdrantClient(**kwargs)
        if embedder is None:
            embedder = E5Embeddings()
        retrieve_node = build_retrieve_node(qdrant_client, QDRANT_COLLECTION, embedder)
    else:
        retrieve_node = retrieval
    providers = providers or GraphProviders()
    classify_provider = providers.classify
    grade_provider = providers.grade
    generate_provider = providers.generate
    calculate_provider = providers.calculate
    rewrite_provider = providers.rewrite
    profile_suggest_provider = providers.profile_suggest
    rerank_node = reranker or build_rerank_node()
    grade_node = build_grade_node(grade_provider, clock)
    generate_node = build_generate_node(profile_block, generate_provider, clock)
    calculate_node = build_calculate_node(profile_block, calculate_provider)
    fetch_live_node = build_fetch_live_node(
        profile_text=profile or "",
        snapshot=snapshot,
        nbp_rates=providers.nbp_rates,
        eur_pln_rate=providers.eur_pln_rate,
        obligacje_rates=providers.obligacje_rates,
        etf_prices=providers.etf_prices,
        clock=clock,
    )
    profile_suggest_node = build_profile_suggest_node(
        profile_block,
        profile_suggest_provider,
        autosave=False if profile_was_injected or replay else None,
    )

    graph = StateGraph(AgentState)

    graph.add_node("reset_turn", lambda state: _reset_turn(state, clock))
    graph.add_node(
        "classify",
        lambda state: classify(state, classify_provider),
    )
    graph.add_node("profile_suggest", profile_suggest_node)
    graph.add_node("clarify", clarify)
    graph.add_node("fetch_live", fetch_live_node)
    graph.add_node("calculate", calculate_node)
    graph.add_node(
        "annual_evidence",
        lambda state: add_annual_limit_evidence(state, providers.annual_limits),
    )
    graph.add_node("retrieve", retrieve_node)
    graph.add_node("rerank", rerank_node)
    graph.add_node("grade", grade_node)
    graph.add_node("rewrite", lambda state: rewrite(state, rewrite_provider))
    graph.add_node("generate", generate_node)
    graph.add_node("fallback", fallback)

    graph.add_edge(START, "reset_turn")
    graph.add_edge("reset_turn", "classify")
    graph.add_conditional_edges(
        "classify",
        _route_after_classify,
        {
            "clarify": "clarify",
            "profile_suggest": "profile_suggest",
            "fetch_live": "fetch_live",
        },
    )
    graph.add_edge("profile_suggest", END)
    graph.add_edge("clarify", END)
    graph.add_edge("fetch_live", "calculate")
    graph.add_edge("calculate", "annual_evidence")
    graph.add_edge("annual_evidence", "retrieve")
    graph.add_edge("retrieve", "rerank")
    graph.add_edge("rerank", "grade")
    graph.add_conditional_edges(
        "grade",
        _route_after_grade,
        {"generate": "generate", "rewrite": "rewrite", "fallback": "fallback"},
    )
    graph.add_edge("rewrite", "retrieve")
    graph.add_edge("generate", END)
    graph.add_edge("fallback", END)

    return graph


async def compile_with_memory(workflow: StateGraph):
    conn = await aiosqlite.connect(str(MEMORY_DB))
    checkpointer = AsyncSqliteSaver(conn)
    return workflow.compile(checkpointer=checkpointer)


async def build_graph(
    qdrant_client: QdrantClient | None = None,
    embedder: E5Embeddings | None = None,
    *,
    clock=utc_now,
    profile: str | None = None,
    checkpointer=None,
    retrieval=None,
    providers: GraphProviders | None = None,
    reranker=None,
    replay: bool = False,
):
    workflow = build_workflow(
        qdrant_client, embedder, clock, profile, retrieval, providers, reranker, replay
    )
    if checkpointer is not None:
        return workflow.compile(checkpointer=checkpointer)
    return await compile_with_memory(workflow)


# ---------------------------------------------------------------------------
# Convenience: run a single question
# ---------------------------------------------------------------------------


def ask(question: str, app=None, config: dict | None = None) -> dict:
    """Run a question through the compiled graph. Builds graph if not provided."""

    async def _run():
        nonlocal app
        if app is None:
            app = await build_graph()
        cfg = config or {"configurable": {"thread_id": "default"}}
        state = new_turn_state(question)
        return await app.ainvoke(state, cfg)

    return asyncio.run(_run())
