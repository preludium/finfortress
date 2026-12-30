from __future__ import annotations

import asyncio

import pytest
import requests

from agent.llm_config import (
    DEFAULT_LOCAL_BASE_URL,
    LLMSettings,
    create_chat_model,
    get_llm_settings,
    preflight,
)


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"status {self.status}")

    def json(self):
        return self.payload


class FakeSession:
    trust_env = True

    def __init__(self, *, models=None, post_response=None, get_error=None):
        self.models = models if models is not None else ["answer", "grader"]
        self.post_response = post_response or FakeResponse(
            {"choices": [{"message": {"content": '{"ok": true}'}}]}
        )
        self.get_error = get_error
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("get", url, kwargs))
        if self.get_error:
            raise self.get_error
        return FakeResponse({"data": [{"id": model} for model in self.models]})

    def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))
        return self.post_response


def settings(**overrides):
    values = {
        "base_url": DEFAULT_LOCAL_BASE_URL,
        "api_key": "test-key",
        "answer_model": "answer",
        "grader_model": "grader",
    }
    return LLMSettings(**(values | overrides))


def test_local_endpoint_is_default_and_remote_requires_opt_in(monkeypatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("FINFORTRESS_ALLOW_REMOTE_LLM", raising=False)
    assert get_llm_settings().base_url == DEFAULT_LOCAL_BASE_URL

    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.example.test/v1")
    with pytest.raises(ValueError, match="requires FINFORTRESS_ALLOW_REMOTE_LLM"):
        get_llm_settings()
    monkeypatch.setenv("FINFORTRESS_ALLOW_REMOTE_LLM", "true")
    assert get_llm_settings().base_url == "https://api.example.test/v1"


def test_runtime_client_disables_redirects_and_environment_proxies(monkeypatch):
    created = {}

    def fake_chat_openai(**kwargs):
        created.update(kwargs)
        return kwargs

    monkeypatch.setattr("agent.llm_config.ChatOpenAI", fake_chat_openai)
    monkeypatch.setenv("OPENAI_BASE_URL", DEFAULT_LOCAL_BASE_URL)
    monkeypatch.setenv("OPENAI_API_KEY", "local-test-key")

    client = create_chat_model("answer", temperature=0)

    assert client["base_url"] == DEFAULT_LOCAL_BASE_URL
    assert client["api_key"] == "local-test-key"
    assert client["model"] == "answer"
    assert client["http_client"].follow_redirects is False
    assert client["http_client"].trust_env is False
    assert client["http_async_client"].follow_redirects is False
    assert client["http_async_client"].trust_env is False
    client["http_client"].close()
    asyncio.run(client["http_async_client"].aclose())


def test_preflight_succeeds_using_only_configured_endpoint_and_synthetic_chat():
    session = FakeSession()
    assert preflight(settings(), session=session) == ["answer", "grader"]
    assert session.trust_env is False
    assert [call[0] for call in session.calls] == ["get", "post", "post"]
    assert all(call[1].startswith(DEFAULT_LOCAL_BASE_URL) for call in session.calls)
    assert all(
        call[2]["json"]["response_format"] == {"type": "json_object"} for call in session.calls[1:]
    )


def test_inaccessible_server_fails_without_fallback():
    session = FakeSession(get_error=requests.ConnectionError("offline"))
    with pytest.raises(ValueError, match="preflight failed"):
        preflight(settings(), session=session)
    assert [call[1] for call in session.calls] == [f"{DEFAULT_LOCAL_BASE_URL}/models"]


def test_wrong_model_id_fails_without_chat_request():
    session = FakeSession(models=["answer"])
    with pytest.raises(ValueError, match="model ID is not available: grader"):
        preflight(settings(), session=session)
    assert len(session.calls) == 1


@pytest.mark.parametrize(
    "response, message",
    [
        (FakeResponse({}, status=404), "status 404"),
        (FakeResponse({}, status=400), "status 400"),
        (
            FakeResponse({"choices": [{"message": {"content": "not JSON"}}]}),
            "did not honor JSON mode",
        ),
    ],
)
def test_non_chat_endpoint_and_unsupported_json_mode_fail_closed(response, message):
    session = FakeSession(post_response=response)
    with pytest.raises(ValueError, match=message):
        preflight(settings(), session=session)
    assert session.calls[-1][1] == f"{DEFAULT_LOCAL_BASE_URL}/chat/completions"


def test_missing_credentials_fails_before_network_request():
    session = FakeSession()
    with pytest.raises(ValueError, match="OPENAI_API_KEY is required"):
        preflight(settings(api_key=None), session=session)
    assert session.calls == []
