from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

ROOT = Path(__file__).parent.parent.parent
load_dotenv(ROOT / ".env")

from agent.state import AgentState
from agent.llm_config import create_chat_model, get_llm_settings
from agent.prompts.rewrite import REWRITE_SYSTEM, REWRITE_USER

log = logging.getLogger(__name__)

GRADER_MODEL = get_llm_settings().grader_model


@lru_cache(maxsize=1)
def _get_llm() -> ChatOpenAI:
    return create_chat_model(GRADER_MODEL, temperature=0.3)


def rewrite(state: AgentState, llm: ChatOpenAI | None = None) -> dict:
    llm = llm or _get_llm()
    question = state["question"]
    stale = state.get("stale_data", False)
    rewrite_count = state.get("rewrite_count", 0)
    context = state.get("context", [])

    reason = (
        "STALE DATA — documents are outdated for this question"
        if stale
        else "LOW RELEVANCE — retrieved chunks do not answer the question"
    )
    chunk_titles = ", ".join(doc.metadata.get("title", "?")[:40] for doc in context[:3]) or "none"

    raw = llm.invoke(
        [
            SystemMessage(content=REWRITE_SYSTEM),
            HumanMessage(
                content=REWRITE_USER.format(
                    question=question,
                    reason=reason,
                    chunk_titles=chunk_titles,
                )
            ),
        ]
    ).content

    # Extract first non-empty line — guards against multi-line LLM responses
    lines = [ln.strip().strip('"').strip("'") for ln in raw.splitlines() if ln.strip()]
    new_query = lines[0] if lines else raw.strip()
    log.info("Rewrite [%d]: query updated", rewrite_count + 1)

    return {
        "current_query": new_query,
        "rewrite_count": rewrite_count + 1,
        "needs_rewrite": False,
    }
