from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field, StrictBool


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=1000)
    thread_id: Optional[str] = None


class CitationModel(BaseModel):
    source: str
    author: str
    url: str
    title: str
    date: str
    evidence_id: Optional[str] = None


class QueryResponse(BaseModel):
    answer: str
    citations: list[CitationModel]
    confidence: Optional[str]
    disclaimer: Optional[str]
    avg_grade: float
    query_type: str
    rewrite_count: int
    give_up: bool
    thread_id: Optional[str] = None
    decision: Optional[Literal["answer", "clarify", "abstain"]] = None


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system", "developer", "tool", "function"]
    content: object = None


class ChatRequest(BaseModel):
    # Unmodeled options (tools, metadata, sampling settings, etc.) have no effect.
    model: str = Field(max_length=100)
    messages: list[ChatMessage] = Field(min_length=1)
    stream: StrictBool = False
    n: int = Field(default=1, strict=True, ge=1, le=1)
