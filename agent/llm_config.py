"""Shared endpoint configuration and compatibility checks for chat models."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
import requests
from langchain_openai import ChatOpenAI

DEFAULT_LOCAL_BASE_URL = "http://127.0.0.1:8000/v1"
REMOTE_OPT_IN = "FINFORTRESS_ALLOW_REMOTE_LLM"


@dataclass(frozen=True)
class LLMSettings:
    base_url: str
    api_key: str | None
    answer_model: str
    grader_model: str


def _enabled(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def get_llm_settings() -> LLMSettings:
    base_url = os.getenv("OPENAI_BASE_URL", DEFAULT_LOCAL_BASE_URL).rstrip("/")
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("OPENAI_BASE_URL must be an absolute HTTP(S) URL")
    local_hosts = {"127.0.0.1", "localhost", "::1"}
    if parsed.hostname not in local_hosts and not _enabled(os.getenv(REMOTE_OPT_IN)):
        raise ValueError(f"Remote LLM endpoint requires {REMOTE_OPT_IN}=true")
    return LLMSettings(
        base_url=base_url,
        api_key=os.getenv("OPENAI_API_KEY") or None,
        answer_model=os.getenv("LLM_MODEL", "gpt-4o"),
        grader_model=os.getenv("GRADER_MODEL", "gpt-4o-mini"),
    )


def create_chat_model(model: str, temperature: float) -> ChatOpenAI:
    settings = get_llm_settings()
    return ChatOpenAI(
        model=model,
        temperature=temperature,
        api_key=settings.api_key,
        base_url=settings.base_url,
        http_client=httpx.Client(follow_redirects=False, trust_env=False),
        http_async_client=httpx.AsyncClient(follow_redirects=False, trust_env=False),
    )


def preflight(settings: LLMSettings | None = None, *, session=None) -> list[str]:
    """Verify configured models support chat JSON mode using a synthetic prompt."""
    settings = settings or get_llm_settings()
    if not settings.api_key:
        raise ValueError("OPENAI_API_KEY is required for model preflight")

    client = session or requests.Session()
    client.trust_env = False
    headers = {"Authorization": f"Bearer {settings.api_key}"}
    try:
        listing = client.get(
            f"{settings.base_url}/models",
            headers=headers,
            timeout=5,
            allow_redirects=False,
        )
        listing.raise_for_status()
        models = listing.json().get("data", [])
        model_ids = {item.get("id") for item in models if isinstance(item, dict)}
        roles = list(dict.fromkeys((settings.answer_model, settings.grader_model)))
        missing = [model for model in roles if model not in model_ids]
        if missing:
            raise ValueError(f"Configured model ID is not available: {', '.join(missing)}")
        for model in roles:
            response = client.post(
                f"{settings.base_url}/chat/completions",
                headers=headers,
                timeout=10,
                allow_redirects=False,
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": "Return a JSON object with ok=true."}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0,
                    "max_tokens": 20,
                },
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload.get("choices"), list) or not payload["choices"]:
                raise ValueError(f"Model did not return a chat completion: {model}")
            content = payload["choices"][0].get("message", {}).get("content")
            if not isinstance(content, str) or not content:
                raise ValueError(f"Model returned no chat content: {model}")
            try:
                result = json.loads(content)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Model did not honor JSON mode: {model}") from exc
            if not isinstance(result, dict):
                raise ValueError(f"Model did not return a JSON object: {model}")
        return roles
    except requests.RequestException as exc:
        raise ValueError(f"Model preflight failed at configured endpoint: {exc}") from exc
    finally:
        if session is None:
            client.close()
