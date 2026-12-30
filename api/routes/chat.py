from __future__ import annotations

import json
import logging
from string import punctuation
from time import time
from urllib.parse import quote, urlsplit
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError

from api.routes.query import _build_result, _reset_input
from api.schemas import ChatMessage, ChatRequest

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1")
MODEL_ID = "finfortress"
MAX_BODY_BYTES = 1024 * 1024
MAX_QUESTION_LENGTH = 1000
MAX_ASSISTANT_LENGTH = 16000
_MARKDOWN_ESCAPES = str.maketrans({char: f"\\{char}" for char in punctuation if char != "-"})


def _text(message: ChatMessage) -> str:
    if message.role == "assistant" and message.content is None:
        return ""
    limit = MAX_QUESTION_LENGTH if message.role == "user" else MAX_ASSISTANT_LENGTH
    if not isinstance(message.content, str) or len(message.content) > limit:
        raise ValueError
    return message.content.strip()


def _agent_input(messages: list[ChatMessage]) -> dict:
    conversational = [message for message in messages if message.role in {"user", "assistant"}]
    if not conversational or conversational[-1].role != "user":
        raise ValueError("The final conversational message must be a user message.")
    question = _text(conversational[-1])
    if len(question) < 3:
        raise ValueError

    prior = conversational[:-1]
    pairs = []
    while prior and len(pairs) < 5:
        assistant = prior.pop()
        if assistant.role != "assistant":
            continue
        if not prior or prior[-1].role != "user":
            continue
        user = prior.pop()
        if isinstance(assistant.content, str) and assistant.content.strip():
            pairs.append((user, assistant))

    history = []
    for user, assistant in reversed(pairs):
        past_question = _text(user)
        if not isinstance(assistant.content, str):
            continue
        answer = assistant.content.strip()[:MAX_ASSISTANT_LENGTH]
        if past_question and answer:
            history.append({"question": past_question, "answer": answer})
    return {**_reset_input(question), "history": history}


def _citation_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    if "\\" in value or any(char.isspace() or not char.isprintable() for char in value):
        return None
    try:
        parts = urlsplit(value)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.port == 0
        ):
            return None
        return quote(value, safe=":/?#[]@!$&'*+,;=%")
    except ValueError:
        return None


def _citation_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value[:200]).split())


def _citation_line(citation: object) -> str | None:
    if not isinstance(citation, dict):
        return None
    label = _citation_text(citation.get("title")) or _citation_text(citation.get("source"))
    if url := _citation_url(citation.get("url")):
        entry = f"[{(label or 'Źródło').translate(_MARKDOWN_ESCAPES)}]({url})"
    elif label:
        fence = "`"
        while fence in label:
            fence += "`"
        entry = f"{fence} {label} {fence}"
    else:
        return None
    if date := _citation_text(citation.get("date")):
        entry += f" (data: {date.translate(_MARKDOWN_ESCAPES)})"
    return f"- {entry}"


def _format_content(output: dict) -> str:
    result = _build_result(output)
    answer = result["answer"] or ""
    sections = [answer]
    decision = result["decision"]
    if decision in {"answer", "clarify", "abstain"}:
        sections.append(f"**Decyzja:** {decision}")
    if isinstance(result["citations"], list):
        lines = [line for citation in result["citations"] if (line := _citation_line(citation))]
        if lines:
            sections.append("**Źródła:**\n" + "\n".join(lines))
    confidence = result["confidence"]
    if confidence in ("high", "medium", "low"):
        sections.append(f"**Pewność:** {confidence}")
    disclaimer = result["disclaimer"]
    if disclaimer and disclaimer not in answer:
        sections.append(disclaimer)
    return "\n\n".join(filter(None, sections))


def _error(message: str, kind: str, code: str | None = None) -> dict:
    return {"error": {"message": message, "type": kind, "param": None, "code": code}}


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.get("/models")
async def list_models():
    return {
        "object": "list",
        "data": [{"id": MODEL_ID, "object": "model", "created": 0, "owned_by": MODEL_ID}],
    }


@router.post("/chat/completions")
async def chat_completions(request: Request):
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        return JSONResponse(_error("Expected application/json.", "invalid_request_error"), 415)

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            return JSONResponse(_error("Request body is too large.", "invalid_request_error"), 413)
        body.extend(chunk)
    try:
        chat = ChatRequest.model_validate_json(body)
    except ValidationError:
        return JSONResponse(
            _error("Invalid chat completion request.", "invalid_request_error"), 400
        )
    try:
        state = _agent_input(chat.messages)
    except ValueError as exc:
        return JSONResponse(
            _error(
                str(exc) or "Expected text messages and a valid user question.",
                "invalid_request_error",
            ),
            400,
        )
    if chat.model != MODEL_ID:
        return JSONResponse(
            _error("Model not found.", "invalid_request_error", "model_not_found"), 404
        )

    completion = {"id": f"chatcmpl-{uuid4().hex}", "created": int(time()), "model": MODEL_ID}
    failure = _error("Internal error.", "server_error")

    async def generate() -> str:
        output = await request.app.state.chat_agent.ainvoke(state)
        content = _format_content(output)
        if getattr(request.app.state, "synthetic_demo", False):
            content = "**SYNTHETIC DEMO - simulated data, not financial data.**\n\n" + content
        return content

    if not chat.stream:
        try:
            content = await generate()
        except Exception:
            log.error("Chat completion failed")
            return JSONResponse(failure, 500)
        return {
            **completion,
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
        }

    def chunk(delta: dict, finish_reason: str | None = None) -> str:
        return _sse(
            {
                **completion,
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
            }
        )

    async def event_stream():
        yield chunk({"role": "assistant"})
        try:
            content = await generate()
        except Exception:
            log.error("Streaming chat completion failed")
            yield _sse(failure)
        else:
            yield chunk({"content": content})
            yield chunk({}, "stop")
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
