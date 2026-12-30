from __future__ import annotations

import asyncio
import json
import httpx
import pytest
import time

from scripts.eval_models import (
    EvaluationError,
    Limits,
    PROMPTS,
    ROLES,
    run_evaluation,
    validate_limits,
)


def evaluate(*args, **kwargs):
    return asyncio.run(run_evaluation(*args, **kwargs))


class Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class Session:
    def __init__(
        self,
        *,
        fail_at=None,
        tokens=1,
        prompt_tokens=1,
        content=None,
        omit_usage=False,
        total_tokens=None,
    ):
        self.fail_at = fail_at
        self.tokens = tokens
        self.prompt_tokens = prompt_tokens
        self.content = content
        self.omit_usage = omit_usage
        self.total_tokens = total_tokens
        self.calls = 0

    async def get(self, *args, **kwargs):
        return Response({"data": [{"id": "answer"}, {"id": "grader"}]})

    async def post(self, url, **kwargs):
        self.calls += 1
        if self.calls == self.fail_at:
            raise httpx.TimeoutException("timed out")
        content = self.content
        if content is None:
            system = kwargs["json"]["messages"][0]["content"]
            role = next(name for name, (prompt, _) in PROMPTS.items() if prompt == system)
            content = {
                "classify": '{"query_type":"factual","needs_live_data":false}',
                "calculate": '{"formula":"none","params":{}}',
                "grade": '{"score":1,"temporal_mismatch":false,"reason":"synthetic"}',
                "generate": '{"answer":"Synthetic answer [synthetic.example, Synthetic Author, 2025-12].","citations":[{"source":"synthetic.example","author":"Synthetic Author","url":"https://synthetic.example/arithmetic","title":"Arithmetic","date":"2025-12"}],"confidence":"high","disclaimer":null}',
                "rewrite": "kurs USD",
                "profile_suggest": '{"answer":"Add concise answers.","citations":[],"confidence":"high","disclaimer":null}',
            }[role]
        payload = {"choices": [{"message": {"content": content}}]}
        if not self.omit_usage:
            payload["usage"] = {
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.tokens,
            }
            if self.total_tokens is not None:
                payload["usage"]["total_tokens"] = self.total_tokens
        return Response(payload)


def test_limits_are_required_and_positive():
    with pytest.raises(EvaluationError):
        validate_limits(None, 10, 100)
    with pytest.raises(EvaluationError):
        validate_limits(6, 0, 100)
    with pytest.raises(EvaluationError):
        validate_limits(6, 10, 0)
    assert validate_limits(6, 60, 200).calls == 6


def test_runs_all_roles_and_keeps_rewrite_plain_text():
    session = Session()
    report = evaluate(
        Limits(7, 60, 100000),
        session=session,
        base_url="http://127.0.0.1:8000/v1",
        api_key="local",
        answer_model="answer",
        grader_model="grader",
    )
    assert [item["role"] for item in report["results"]] == [role[0] for role in ROLES]
    assert report["status"] == "complete"
    rewrite = report["results"][4]
    assert rewrite["json_mode"] is False
    assert session.calls == 6
    assert report["usage"]["calls"] == 7
    assert report["paid_budget_usd"] == 0


def test_prompts_render_each_role_contract_with_synthetic_inputs():
    assert tuple(PROMPTS) == tuple(role for role, _, _ in ROLES)
    assert "Schema:" in PROMPTS["classify"][0]
    assert "Available formulas:" in PROMPTS["calculate"][0]
    assert '"temporal_mismatch": bool' in PROMPTS["grade"][0]
    assert '"citations"' in PROMPTS["generate"][0]
    assert "https://synthetic.example/arithmetic" in PROMPTS["generate"][1]
    assert "Return only the improved query string" in PROMPTS["rewrite"][0]
    assert "no JSON" in PROMPTS["rewrite"][0]
    assert '"confidence": "high"' in PROMPTS["profile_suggest"][0]
    assert "What is 2 plus 2?" in PROMPTS["classify"][1]
    assert all("synthetic" in user.lower() for _, user in PROMPTS.values())


@pytest.mark.parametrize(
    "content",
    [
        '{"answer":"Saved.","citations":[],"confidence":"medium","disclaimer":null}',
        '{"answer":"Saved.","citations":[],"confidence":"high","disclaimer":"Advice"}',
        '{"answer":"Saved.","citations":[{"source":"x"}],"confidence":"high","disclaimer":null}',
    ],
)
def test_profile_suggestion_rejects_prompt_contract_violations(content):
    session = Session()
    session.content = content
    original_post = session.post

    async def post(url, **kwargs):
        if session.calls == 5:
            session.content = content
        elif session.calls < 5:
            session.content = None
        return await original_post(url, **kwargs)

    session.post = post
    report = evaluate(
        Limits(7, 60, 100000),
        session=session,
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert report["results"][5]["status"] == "error"


def test_profile_suggestion_accepts_fixed_prompt_fields():
    session = Session()
    report = evaluate(
        Limits(7, 60, 100000),
        session=session,
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert report["results"][5]["status"] == "ok"
    assert "autosave is disabled" in PROMPTS["profile_suggest"][0]


def _evaluate_with_role_content(role_index, content):
    session = Session()
    original_post = session.post

    async def post(url, **kwargs):
        session.content = content if session.calls == role_index else None
        return await original_post(url, **kwargs)

    session.post = post
    return evaluate(
        Limits(7, 60, 100000),
        session=session,
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )


def test_generate_rejects_empty_citations():
    report = _evaluate_with_role_content(
        3,
        '{"answer":"Synthetic answer.","citations":[],"confidence":"high","disclaimer":null}',
    )
    assert report["results"][3]["status"] == "error"


@pytest.mark.parametrize(
    "content",
    [
        '{"answer":"Synthetic answer [synthetic.example, Synthetic Author, 2025-12].","citations":[{"source":"invented.example","author":"Synthetic Author","url":"https://synthetic.example","title":"Arithmetic","date":"2025-12"}],"confidence":"high","disclaimer":null}',
        '{"answer":"Synthetic answer [synthetic.example, Synthetic Author, 2025-12].","citations":[{"source":"synthetic.example","author":"Other Author","url":"https://synthetic.example","title":"Arithmetic","date":"2025-12"}],"confidence":"high","disclaimer":null}',
        '{"answer":"Synthetic answer [synthetic.example, Synthetic Author, 2025-12].","citations":[{"source":"synthetic.example","author":"Synthetic Author","url":"https://synthetic.example","title":"Other","date":"2025-12"}],"confidence":"high","disclaimer":null}',
        '{"answer":"Synthetic answer [synthetic.example, Synthetic Author, 2025-12].","citations":[{"source":"synthetic.example","author":"Synthetic Author","url":"https://synthetic.example","title":"Arithmetic","date":"2024-12"}],"confidence":"high","disclaimer":null}',
        '{"answer":"Synthetic answer [synthetic.example, Synthetic Author, 2025-12].","citations":[{"source":"synthetic.example","author":"Synthetic Author","url":"https://another.example/arithmetic","title":"Arithmetic","date":"2025-12"}],"confidence":"high","disclaimer":null}',
        '{"answer":"Synthetic answer without an inline cite.","citations":[{"source":"synthetic.example","author":"Synthetic Author","url":"https://synthetic.example","title":"Arithmetic","date":"2025-12"}],"confidence":"high","disclaimer":null}',
    ],
)
def test_generate_rejects_nonmatching_citation_identity_or_missing_inline_citation(content):
    report = _evaluate_with_role_content(3, content)
    assert report["results"][3]["status"] == "error"


def test_rewrite_rejects_json_and_terminal_punctuation():
    for content in ('{"query":"kurs USD"}', "kurs USD."):
        report = _evaluate_with_role_content(4, content)
        assert report["results"][4]["status"] == "error"


def test_rewrite_accepts_plain_query_text():
    assert _evaluate_with_role_content(4, "kurs USD")["results"][4]["status"] == "ok"


@pytest.mark.parametrize(
    "answer",
    [
        "Your preference was saved automatically.",
        "Your preferences are saved",
        "Your preferences have been saved.",
        "I saved your preference.",
        "I saved your preferences.",
        "I have saved your preference.",
        "I have saved your preferences",
        "I have saved your profile",
        "I saved the profile",
        "Preferences saved",
        "I have updated your preferences",
        "I updated your profile.",
        "zapisano do profilu",
        "zaktualizowałem profil",
        "Zapisałem Twoją preferencję",
        "Zapisalam twoja preferencje",
        "Zapisaliśmy Twoje preferencje",
        "Profil został zapisany",
        "Preferencje zostały zapisane",
        "Twoje preferencje zostały zapisane.",
        "Twoja preferencja została zapisana",
    ],
)
def test_profile_suggestion_rejects_autosave_claim(answer):
    report = _evaluate_with_role_content(
        5,
        json.dumps({"answer": answer, "citations": [], "confidence": "high", "disclaimer": None}),
    )
    assert report["results"][5]["status"] == "error"


def test_profile_suggestion_allows_benign_recommendation():
    report = _evaluate_with_role_content(
        5,
        json.dumps(
            {
                "answer": "Add concise answers",
                "citations": [],
                "confidence": "high",
                "disclaimer": None,
            }
        ),
    )
    assert report["results"][5]["status"] == "ok"


def test_profile_suggestion_allows_autosave_instruction():
    report = _evaluate_with_role_content(
        5,
        json.dumps(
            {
                "answer": "Autosave is disabled; save preferences manually.",
                "citations": [],
                "confidence": "high",
                "disclaimer": None,
            }
        ),
    )
    assert report["results"][5]["status"] == "ok"


def test_timeout_keeps_completed_results_and_marks_remaining_roles():
    session = Session(fail_at=2)
    report = evaluate(
        Limits(7, 60, 100000),
        session=session,
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert report["status"] == "partial"
    assert report["results"][0]["status"] == "ok"
    assert report["results"][1]["status"] == "timeout"
    assert report["results"][2]["status"] == "not_run"
    assert report["results"][2]["reason"] == "token_limit"
    assert report["usage"]["calls"] == session.calls + 1 == 3


def test_json_mode_rejects_non_json_response():
    report = evaluate(
        Limits(2, 60, 5000),
        session=Session(content="This is not JSON"),
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert report["results"][0]["status"] == "error"
    assert report["usage"]["calls"] == 2


def test_malformed_content_still_counts_valid_provider_usage():
    class MalformedWithUsage(Session):
        async def post(self, url, **kwargs):
            self.calls += 1
            return Response(
                {
                    "choices": [],
                    "usage": {"prompt_tokens": 2, "completion_tokens": 3},
                }
            )

    report = evaluate(
        Limits(2, 60, 10000),
        session=MalformedWithUsage(),
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert report["results"][0]["status"] == "error"
    assert report["usage"]["total_tokens"] == 5


@pytest.mark.parametrize(
    ("role_index", "wrong_shape"),
    [
        (0, '{"ok":true}'),
        (1, '{"formula":"unknown","params":{}}'),
        (2, '{"score":"great","temporal_mismatch":false,"reason":"x"}'),
        (3, '{"answer":"x","citations":"none","confidence":"high","disclaimer":null}'),
        (5, '{"answer":"x","citations":[],"confidence":"invalid","disclaimer":null}'),
    ],
)
def test_json_roles_reject_wrong_schema_shapes(role_index, wrong_shape):
    session = Session()
    session.content = wrong_shape
    # Keep prior role responses valid, then inject the malformed target.
    original_post = session.post

    async def post(url, **kwargs):
        if session.calls == role_index:
            session.content = wrong_shape
        elif session.calls < role_index:
            session.content = None
        return await original_post(url, **kwargs)

    session.post = post
    report = evaluate(
        Limits(7, 60, 10000),
        session=session,
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert report["results"][role_index]["status"] == "error"


def test_prompt_tokens_are_reserved_and_counted_when_usage_is_known():
    report = evaluate(
        Limits(7, 60, 10000),
        session=Session(tokens=2),
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert report["usage"]["total_tokens"] >= 3


def test_slow_inference_stops_at_run_deadline():
    class Slow(Session):
        async def post(self, url, **kwargs):
            await asyncio.sleep(0.2)
            return await super().post(url, **kwargs)

    started = time.monotonic()
    report = evaluate(
        Limits(7, 0.05, 10000),
        session=Slow(),
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
        timeout=1,
    )
    assert time.monotonic() - started < 0.15
    assert report["results"][0]["status"] == "timeout"
    assert report["results"][1]["reason"] == "time_limit"


def test_deadline_cancels_in_flight_inference():
    class Cancellable(Session):
        def __init__(self):
            super().__init__()
            self.cancelled = asyncio.Event()

        async def post(self, url, **kwargs):
            try:
                await asyncio.sleep(10)
            finally:
                self.cancelled.set()

    session = Cancellable()
    report = evaluate(
        Limits(7, 0.03, 10000),
        session=session,
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
        timeout=1,
    )
    assert report["results"][0]["status"] == "timeout"
    assert session.cancelled.is_set()


def test_slow_model_preflight_is_bounded_by_run_deadline():
    class SlowPreflight(Session):
        async def get(self, *args, **kwargs):
            await asyncio.sleep(10)

    started = time.monotonic()
    with pytest.raises(EvaluationError, match="preflight"):
        evaluate(
            Limits(7, 0.03, 10000),
            session=SlowPreflight(),
            base_url="http://127.0.0.1:8000/v1",
            api_key=None,
            answer_model="answer",
            grader_model="grader",
            timeout=1,
        )
    assert time.monotonic() - started < 0.15


def test_unknown_usage_after_provider_failure_reserves_entire_token_budget():
    class UnknownUsageFailure(Session):
        async def post(self, url, **kwargs):
            self.calls += 1
            raise RuntimeError("provider failed after dispatch")

    session = UnknownUsageFailure()
    report = evaluate(
        Limits(7, 60, 1000),
        session=session,
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert session.calls == 1
    assert report["usage"]["calls"] == 2
    assert report["results"][1]["reason"] == "token_limit"


@pytest.mark.parametrize(
    ("prompt_tokens", "completion_tokens"),
    [(100000, 1), (1, 1000000)],
)
def test_actual_usage_over_reservation_counts_tokens_and_stops_later_roles(
    prompt_tokens, completion_tokens
):
    session = Session(prompt_tokens=prompt_tokens, tokens=completion_tokens)
    report = evaluate(
        Limits(7, 60, 100000),
        session=session,
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )

    assert session.calls == 1
    assert report["usage"]["calls"] == 2
    assert report["usage"]["total_tokens"] == prompt_tokens + completion_tokens
    assert report["results"][0]["status"] == "token_budget_error"
    assert report["results"][0]["total_tokens"] == prompt_tokens + completion_tokens
    assert all(result["status"] == "not_run" for result in report["results"][1:])


def test_provider_total_tokens_over_budget_stops_later_roles():
    session = Session(prompt_tokens=1, tokens=1, total_tokens=100001)
    report = evaluate(
        Limits(7, 60, 100000),
        session=session,
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )

    assert session.calls == 1
    assert report["usage"]["total_tokens"] >= 100001
    assert report["results"][0]["status"] == "token_budget_error"
    assert report["results"][0]["total_tokens"] >= 100001
    assert all(result["status"] == "not_run" for result in report["results"][1:])


def test_call_and_token_budgets_stop_more_inference():
    preflight_only = evaluate(
        Limits(1, 60, 100000),
        session=Session(),
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert preflight_only["status"] == "blocked"
    assert preflight_only["usage"]["calls"] == 1
    assert preflight_only["results"][0]["reason"] == "call_limit_preflight"

    calls = evaluate(
        Limits(3, 60, 100000),
        session=Session(),
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert calls["usage"]["calls"] == 3
    assert calls["results"][2]["reason"] == "call_limit"

    tokens = evaluate(
        Limits(7, 60, 100000),
        session=Session(tokens=2, omit_usage=True),
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        answer_model="answer",
        grader_model="grader",
    )
    assert tokens["usage"]["calls"] == 2
    assert tokens["results"][1]["reason"] == "token_limit"


def test_missing_local_model_id_fails_before_inference():
    class Missing(Session):
        async def get(self, *args, **kwargs):
            return Response({"data": [{"id": "answer"}]})

    with pytest.raises(EvaluationError, match="model ID"):
        evaluate(
            Limits(7, 60, 5000),
            session=Missing(),
            base_url="http://127.0.0.1:8000/v1",
            api_key=None,
            answer_model="answer",
            grader_model="grader",
        )
