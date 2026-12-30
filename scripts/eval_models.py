"""Run a bounded synthetic chat check for each configured FinFortress role."""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from agent.llm_config import get_llm_settings
from agent.prompts.calculate import CALCULATE_SYSTEM, CALCULATE_USER
from agent.prompts.classify import CLASSIFY_SYSTEM, CLASSIFY_USER
from agent.prompts.generate import GENERATE_SYSTEM, GENERATE_USER
from agent.prompts.grade import GRADE_SYSTEM, GRADE_USER
from agent.prompts.profile_suggest import PROFILE_SUGGEST_SYSTEM, PROFILE_SUGGEST_USER
from agent.prompts.rewrite import REWRITE_SYSTEM, REWRITE_USER

ROLES = (
    ("classify", "grader_model", True),
    ("calculate", "grader_model", True),
    ("grade", "grader_model", True),
    ("generate", "answer_model", True),
    ("rewrite", "grader_model", False),
    ("profile_suggest", "answer_model", True),
)

RESPONSE_CHECKS = {
    "classify": lambda value: (
        set(value) == {"query_type", "needs_live_data"}
        and value["query_type"]
        in {"factual", "calculation", "comparison", "advice", "profile_update"}
        and isinstance(value["needs_live_data"], bool)
    ),
    "calculate": lambda value: (
        set(value) == {"formula", "params"}
        and value["formula"]
        in {
            "ikze_shield",
            "ike_ikze_limits",
            "belka",
            "mortgage_vs_invest",
            "cash_allocation",
            "bk2_overpayment",
            "retirement_projector",
            "none",
        }
        and isinstance(value["params"], dict)
    ),
    "grade": lambda value: (
        set(value) == {"score", "temporal_mismatch", "reason"}
        and isinstance(value["score"], (int, float))
        and not isinstance(value["score"], bool)
        and 0 <= value["score"] <= 1
        and isinstance(value["temporal_mismatch"], bool)
        and isinstance(value["reason"], str)
    ),
    "generate": lambda value: _valid_generate_answer(value),
    "profile_suggest": lambda value: _valid_profile_answer(value),
}


class EvaluationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Limits:
    calls: int
    seconds: float
    tokens: int


SYNTHETIC_CITATION_URL = "https://synthetic.example/arithmetic"


def _valid_answer(value: dict[str, Any], *, citations_required: bool) -> bool:
    if not {"answer", "citations", "confidence", "disclaimer"} <= set(value):
        return False
    if not isinstance(value["answer"], str) or not value["answer"].strip():
        return False
    if value["confidence"] not in {"high", "medium", "low"}:
        return False
    if value["disclaimer"] is not None and not isinstance(value["disclaimer"], str):
        return False
    citations = value["citations"]
    if not isinstance(citations, list):
        return False
    if citations_required and any(
        not isinstance(item, dict)
        or not {"source", "author", "url", "title", "date"} <= set(item)
        or any(
            not isinstance(item[key], str) for key in ("source", "author", "url", "title", "date")
        )
        for item in citations
    ):
        return False
    if citations_required and not citations:
        return False
    return not citations if not citations_required else True


def _valid_generate_answer(value: dict[str, Any]) -> bool:
    if not _valid_answer(value, citations_required=True):
        return False
    expected = {
        "source": "synthetic.example",
        "author": "Synthetic Author",
        "url": SYNTHETIC_CITATION_URL,
        "title": "Arithmetic",
        "date": "2025-12",
    }
    if any(
        any(citation.get(key) != expected_value for key, expected_value in expected.items())
        for citation in value["citations"]
    ):
        return False
    return "[synthetic.example, Synthetic Author, 2025-12]" in value["answer"]


def _valid_profile_answer(value: dict[str, Any]) -> bool:
    return (
        _valid_answer(value, citations_required=False)
        and value["confidence"] == "high"
        and value["disclaimer"] is None
    )


PROMPTS = {
    "classify": (
        CLASSIFY_SYSTEM,
        CLASSIFY_USER.format(question="Synthetic question: What is 2 plus 2?"),
    ),
    "calculate": (
        CALCULATE_SYSTEM,
        CALCULATE_USER.format(
            question="Ile wynosi 2 plus 2?",
            profile_block="(synthetic profile: no financial facts)",
            annual_limits="(synthetic annual limits: unavailable)",
        ),
    ),
    "grade": (
        GRADE_SYSTEM.format(stale_months=18, today="2026-01-15"),
        GRADE_USER.format(
            question="What is 2 plus 2?",
            date="2025-12",
            source="synthetic.example",
            chunk_text="Two plus two equals four.",
        ),
    ),
    "generate": (
        GENERATE_SYSTEM.format(today="2026-01-15"),
        GENERATE_USER.format(
            question="What is 2 plus 2?",
            query_type="factual",
            avg_grade=0.95,
            confidence="high",
            today="2026-01-15",
            history_block="",
            profile_block="(synthetic profile)",
            disclaimer_block="",
            live_data_block="",
            calc_result_block="",
            context_text=(
                f"[1] synthetic.example | Synthetic Author | 2025-12 | Arithmetic | "
                f"{SYNTHETIC_CITATION_URL}\nTwo plus two equals four."
            ),
        ),
    ),
    "rewrite": (
        REWRITE_SYSTEM,
        REWRITE_USER.format(
            question="Ile wynosi 2 plus 2?",
            reason="LOW RELEVANCE — synthetic evaluator input",
            chunk_titles="Synthetic arithmetic",
        ),
    ),
    "profile_suggest": (
        PROFILE_SUGGEST_SYSTEM
        + "\n\nSynthetic evaluator condition: profile autosave is disabled. This is a suggestion only; do not claim that anything was saved.",
        PROFILE_SUGGEST_USER.format(
            question="I prefer concise answers.",
            history_block="(synthetic conversation: preference stated)",
            profile_block="(synthetic empty profile)",
        ),
    ),
}


def validate_limits(calls: int | None, seconds: float | None, tokens: int | None) -> Limits:
    if calls is None or seconds is None or tokens is None:
        raise EvaluationError("--max-calls, --max-seconds, and --max-tokens are required")
    if calls < 1 or not 0 < seconds < float("inf") or tokens < 1:
        raise EvaluationError("all limits must be greater than zero")
    return Limits(calls, seconds, tokens)


async def run_evaluation(
    limits: Limits,
    *,
    session: Any,
    base_url: str,
    api_key: str | None,
    answer_model: str,
    grader_model: str,
    timeout: float = 30,
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    deadline = time.monotonic() + limits.seconds
    results: list[dict[str, Any]] = []
    calls = tokens = 0

    async def request_json(method: str, url: str, *, remaining: float, **kwargs: Any) -> Any:
        async with asyncio.timeout(min(timeout, remaining)):
            response = await getattr(session, method)(
                url,
                headers=headers,
                timeout=min(timeout, remaining),
                follow_redirects=False,
                **kwargs,
            )
            response.raise_for_status()
            return response.json()

    try:
        calls += 1
        payload = await request_json(
            "get", f"{base_url}/models", remaining=max(0, deadline - time.monotonic())
        )
        available = {
            item.get("id")
            for item in payload.get("data", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        missing = sorted({answer_model, grader_model} - available)
        if missing:
            raise EvaluationError("configured model ID is not available: " + ", ".join(missing))

        if calls >= limits.calls:
            results.extend(
                {"role": role, "status": "not_run", "reason": "call_limit_preflight"}
                for role, _, _ in ROLES
            )
            return {
                "status": "blocked",
                "endpoint": base_url,
                "paid_budget_usd": 0,
                "limits": {
                    "calls": limits.calls,
                    "seconds": limits.seconds,
                    "tokens": limits.tokens,
                },
                "usage": {"calls": calls, "total_tokens": tokens},
                "results": results,
                "reason": "call budget exhausted by /models preflight; no role calls dispatched",
            }

        for role, model_attr, json_mode in ROLES:
            if calls >= limits.calls:
                results.append({"role": role, "status": "not_run", "reason": "call_limit"})
                continue
            remaining_time = deadline - time.monotonic()
            remaining_tokens = limits.tokens - tokens
            if remaining_time <= 0:
                results.append({"role": role, "status": "not_run", "reason": "time_limit"})
                continue
            if remaining_tokens <= 0:
                results.append({"role": role, "status": "not_run", "reason": "token_limit"})
                continue
            model = answer_model if model_attr == "answer_model" else grader_model
            # UTF-8 bytes are a conservative token upper bound: tokenizers cannot
            # emit more tokens than input bytes. 32 covers request framing.
            system_prompt, user_prompt = PROMPTS[role]
            input_bound = (
                len(
                    json.dumps(
                        {
                            "model": model,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            "temperature": 0,
                            "response_format": {"type": "json_object"},
                        }
                        if json_mode
                        else {
                            "model": model,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            "temperature": 0,
                        },
                        ensure_ascii=False,
                    ).encode("utf-8")
                )
                + 32
            )
            output_cap = remaining_tokens - input_bound
            if output_cap <= 0:
                results.append({"role": role, "status": "not_run", "reason": "token_limit"})
                continue
            body: dict[str, Any] = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0,
                "max_tokens": output_cap,
            }
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            started = time.monotonic()
            # Reserve the prompt upper bound and full output cap before dispatch.
            reserved_tokens = input_bound + output_cap
            tokens += reserved_tokens
            try:
                calls += 1

                payload = await request_json(
                    "post",
                    f"{base_url}/chat/completions",
                    remaining=max(0, deadline - time.monotonic()),
                    json=body,
                )
                usage = payload.get("usage")
                completion_tokens = (
                    usage.get("completion_tokens") if isinstance(usage, dict) else None
                )
                prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
                total_tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
                reliable_usage = (
                    isinstance(completion_tokens, int)
                    and not isinstance(completion_tokens, bool)
                    and completion_tokens >= 0
                    and isinstance(prompt_tokens, int)
                    and not isinstance(prompt_tokens, bool)
                    and prompt_tokens >= 0
                    and (
                        total_tokens is None
                        or (
                            isinstance(total_tokens, int)
                            and not isinstance(total_tokens, bool)
                            and total_tokens >= 0
                        )
                    )
                )
                within_budget = (
                    reliable_usage
                    and completion_tokens <= output_cap
                    and prompt_tokens <= input_bound
                )
                if reliable_usage:
                    actual_tokens = max(
                        prompt_tokens + completion_tokens,
                        total_tokens if total_tokens is not None else 0,
                    )
                    tokens += actual_tokens - reserved_tokens
                    if not within_budget or tokens > limits.tokens:
                        results.append(
                            {
                                "role": role,
                                "status": "token_budget_error",
                                "model": model,
                                "total_tokens": actual_tokens,
                                "reason": "provider usage exceeded token reservation",
                            }
                        )
                        results.extend(
                            {"role": later_role, "status": "not_run", "reason": "token_limit"}
                            for later_role, _, _ in ROLES[len(results) :]
                        )
                        break
                answer = payload["choices"][0]["message"]["content"]
                if not isinstance(answer, str) or not answer.strip():
                    raise ValueError("empty chat content")
                if json_mode:
                    parsed = json.loads(answer)
                    if not isinstance(parsed, dict) or not RESPONSE_CHECKS[role](parsed):
                        raise ValueError(f"chat content does not match the {role} response schema")
                    if role == "profile_suggest" and _claims_autosave(parsed["answer"]):
                        raise ValueError("profile_suggest must not claim synthetic autosave")
                elif (
                    not answer.strip()
                    or "\n" in answer.strip()
                    or _is_json_response(answer)
                    or unicodedata.category(answer.rstrip()[-1]).startswith("P")
                ):
                    raise ValueError(
                        "rewrite response must be one plain-text line with no trailing punctuation"
                    )
                results.append(
                    {
                        "role": role,
                        "status": "ok",
                        "model": model,
                        "elapsed_seconds": round(time.monotonic() - started, 3),
                        "total_tokens": max(
                            prompt_tokens + completion_tokens,
                            total_tokens if total_tokens is not None else 0,
                        )
                        if reliable_usage
                        else reserved_tokens,
                        "json_mode": json_mode,
                        "text": answer,
                    }
                )
            except (TimeoutError, httpx.TimeoutException):
                results.append({"role": role, "status": "timeout", "model": model})
                continue
            except Exception as exc:
                results.append(
                    {"role": role, "status": "error", "model": model, "reason": str(exc)}
                )
    except EvaluationError:
        raise
    except Exception as exc:
        raise EvaluationError(f"local model preflight failed: {exc}") from exc

    return {
        "status": "complete" if all(item["status"] == "ok" for item in results) else "partial",
        "endpoint": base_url,
        "paid_budget_usd": 0,
        "limits": {"calls": limits.calls, "seconds": limits.seconds, "tokens": limits.tokens},
        "usage": {"calls": calls, "total_tokens": tokens},
        "results": results,
    }


def _is_json_response(answer: str) -> bool:
    try:
        json.loads(answer)
    except (json.JSONDecodeError, TypeError):
        return False
    return True


def _claims_autosave(answer: str) -> bool:
    text = "".join(
        character
        for character in unicodedata.normalize("NFKD", answer.lower())
        if not unicodedata.combining(character)
    )
    text = text.replace("ł", "l")
    patterns = (
        r"\b(?:i\s+)?(?:have\s+)?(?:saved|updated)\s+(?:(?:your|the)\s+)?(?:preferences?|profiles?)\b",
        r"\b(?:(?:your|the)\s+)?(?:preferences?|profiles?)\s+(?:(?:is|are|was|were|has been|have been)\s+)?(?:saved|updated)\b",
        r"\b(?:zapisano|zaktualizowano)\s+(?:(?:do\s+)?(?:profilu|preferencj[ae])|(?:twoj[aey]?|twoich|twoimi)\s+(?:profil|preferencj[ae]))\b",
        r"\b(?:zapisal|zaktualizowal)(?:em|am|ismy|i)\s+(?:(?:twoj[aey]?|twoich|twoimi)\s+)?(?:profil|preferencj[ae])\b",
        r"\b(?:(?:twoj|twoja|twoje)\s+)?(?:profil|preferencja|preferencje)\s+zostal(?:y|a|o)?\s+(?:zapisany|zapisana|zapisane|zaktualizowany|zaktualizowana|zaktualizowane)\b",
        r"\bprofil\s+zostal\s+zapisany\b",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--max-seconds", type=float)
    parser.add_argument("--max-tokens", type=int)
    args = parser.parse_args(argv)
    try:
        limits = validate_limits(args.max_calls, args.max_seconds, args.max_tokens)
        settings = get_llm_settings()
        host = urlparse(settings.base_url).hostname
        try:
            local = host in {"localhost", "127.0.0.1", "::1"} or (
                host is not None and ipaddress.ip_address(host).is_loopback
            )
        except ValueError:
            local = False
        if not local:
            raise EvaluationError("remote inference is disabled; use the local configured endpoint")
        if not settings.api_key:
            raise EvaluationError("OPENAI_API_KEY is required for local inference")

        async def evaluate() -> dict[str, Any]:
            async with httpx.AsyncClient(trust_env=False) as session:
                return await run_evaluation(
                    limits,
                    session=session,
                    base_url=settings.base_url,
                    api_key=settings.api_key,
                    answer_model=settings.answer_model,
                    grader_model=settings.grader_model,
                )

        report = asyncio.run(evaluate())
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["status"] == "complete" else 1
    except EvaluationError as exc:
        print(f"Model evaluation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
