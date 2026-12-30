import asyncio
import json
import socket

from scripts.eval_replay import run_case, score_cases


def test_run_case_executes_compiled_graph_and_captures_real_trace(tmp_path):
    fixture = {
        "fixture_id": "usd-synthetic",
        "revision": "SIM-USD-r1",
        "as_of": "2026-12-28",
        "status": "ok",
        "provider": "synthetic-nbp",
        "simulated": True,
        "response": {
            "code": "USD",
            "currency": "dolar (SIMULATED)",
            "rates": [
                {
                    "no": "SIM-2026-12-26-001",
                    "effectiveDate": "2026-12-26",
                    "mid": "4.0000",
                }
            ],
        },
    }
    (tmp_path / "usd-synthetic.json").write_text(json.dumps(fixture), encoding="utf-8")
    case = {
        "id": "synthetic-runner-case",
        "question": "Jaki jest najnowszy kurs USD/PLN?",
        "as_of": "2026-12-28",
        "fixture": "usd-synthetic.json",
        "expected_tool": "calculator",
        "expected_action": "abstain",
        "expected_citations": ["fabricated:label"],
        "expected_amounts": ["999999"],
    }

    trace = asyncio.run(run_case(case, tmp_path))

    assert trace["node_path"] == [
        "reset_turn",
        "classify",
        "fetch_live",
        "calculate",
        "annual_evidence",
        "retrieve",
        "rerank",
        "grade",
        "generate",
    ]
    assert trace["tool_calls"] == ["nbp"]
    assert trace["action"] == "answer"
    assert "Symulowany kurs USD" in trace["answer"]
    assert "Kurs średni NBP" not in trace["answer"]
    assert trace["evidence"][0]["status"] == "ok"
    assert trace["evidence"][0]["required_fact"]["kind"] == "usd_mid"
    assert trace["evidence"][0]["fact"]["mid"] == 4
    assert trace["citations"][0]["evidence_id"].startswith("nbp:A:USD:")
    assert trace["fixture_id"] == "usd-synthetic"
    assert trace["simulated"] is True
    assert trace["outcome"] == "valid"
    try:
        socket.socket().connect(("example.org", 443))
    except RuntimeError as error:
        assert "Unexpected external network access" in str(error)
    else:
        raise AssertionError("runner did not block network access")


def test_run_case_rejects_unknown_fixture_provider(tmp_path):
    fixture = {
        "fixture_id": "usd-synthetic",
        "revision": "SIM-USD-r1",
        "as_of": "2026-12-28",
        "status": "ok",
        "provider": "live-nbp",
    }
    (tmp_path / "usd-synthetic.json").write_text(json.dumps(fixture), encoding="utf-8")
    case = {
        "id": "unknown-provider",
        "question": "Jaki jest kurs USD/PLN?",
        "as_of": "2026-12-28",
        "fixture": "usd-synthetic.json",
    }

    try:
        asyncio.run(run_case(case, tmp_path))
    except RuntimeError as error:
        assert "Unknown fixture provider" in str(error)
    else:
        raise AssertionError("runner accepted an unknown fixture provider")


def test_run_case_injects_requested_annual_limit_variant(tmp_path):
    fixture = {
        "fixture_id": "limits-synthetic",
        "revision": "SIM-LIMITS-r1",
        "as_of": "2026-12-28",
        "status": "ok",
        "provider": "synthetic-annual-limits",
        "simulated": True,
        "records": [
            {
                "year": 2026,
                "variant": "ikze_default",
                "amount_pln": "11000.00",
                "source_revision": "SIM-LIMITS-r1",
            },
            {
                "year": 2026,
                "variant": "ikze_self_employed",
                "amount_pln": "16500.00",
                "source_revision": "SIM-LIMITS-r1",
            },
        ],
    }
    (tmp_path / "limits-synthetic.json").write_text(json.dumps(fixture), encoding="utf-8")
    trace = asyncio.run(
        run_case(
            {
                "id": "annual-runner-case",
                "question": "Jaki jest limit IKZE dla osoby bez działalności w 2026 roku?",
                "as_of": "2026-12-28",
                "fixture": "limits-synthetic.json",
            },
            tmp_path,
        )
    )

    assert trace["tool_calls"] == ["annual_limits"]
    assert [item["required_fact"]["variant"] for item in trace["evidence"]] == ["ikze_default"]
    assert trace["evidence"][0]["fact"]["amount"] == 11000
    assert trace["evidence"][0]["source"]["source"] == "SIMULATED (synthetic fixture)"
    assert trace["evidence"][0]["source"]["author"] == "FinFortress synthetic fixture"
    assert trace["evidence"][0]["source"]["url"].endswith(".invalid/annual-limits")
    assert "Symulowany limit" in trace["answer"]
    assert "nieoficjalna" in trace["answer"]


def test_synthetic_approved_equivalent_scores_supported_usd_and_ikze_cases(tmp_path):
    usd_fixture = {
        "fixture_id": "usd-equivalent",
        "revision": "SIM-USD-r1",
        "as_of": "2026-12-28",
        "status": "ok",
        "provider": "synthetic-nbp",
        "simulated": True,
        "response": {
            "code": "USD",
            "currency": "dolar (SIMULATED)",
            "rates": [
                {
                    "no": "SIM-2026-12-26-001",
                    "effectiveDate": "2026-12-26",
                    "mid": "4.0000",
                }
            ],
        },
    }
    limit_records = [
        {
            "year": 2026,
            "variant": "ikze_default",
            "amount_pln": "11000.00",
            "source_revision": "SIM-LIMITS-r1",
        },
        {
            "year": 2026,
            "variant": "ikze_self_employed",
            "amount_pln": "16500.00",
            "source_revision": "SIM-LIMITS-r1",
        },
    ]
    limits_fixture = {
        "fixture_id": "limits-equivalent",
        "revision": "SIM-LIMITS-r1",
        "as_of": "2026-12-28",
        "status": "ok",
        "provider": "synthetic-annual-limits",
        "simulated": True,
        "records": limit_records,
    }
    (tmp_path / "usd-equivalent.json").write_text(json.dumps(usd_fixture), encoding="utf-8")
    (tmp_path / "limits-equivalent.json").write_text(json.dumps(limits_fixture), encoding="utf-8")

    requests = [
        {
            "id": "synthetic-usd-positive",
            "question": "Jaki jest najnowszy kurs USD/PLN?",
            "as_of": "2026-12-28",
            "fixture": "usd-equivalent.json",
        },
        {
            "id": "synthetic-ikze-default",
            "question": "Jaki jest limit IKZE dla osoby bez działalności w 2026 roku?",
            "as_of": "2026-12-28",
            "fixture": "limits-equivalent.json",
        },
        {
            "id": "synthetic-ikze-self-employed",
            "question": "Jaki jest limit IKZE dla osoby prowadzącej działalność w 2026 roku?",
            "as_of": "2026-12-28",
            "fixture": "limits-equivalent.json",
        },
    ]
    traces = [asyncio.run(run_case(request, tmp_path)) for request in requests]
    labels = [
        {
            "id": "synthetic-usd-positive",
            "expected_action": "answer",
            "expected_tool": "nbp",
            "expected_amounts": [],
            "expected_citations": ["nbp:A:USD:2026-12-26:SIM-2026-12-26-001"],
            "required_facts_expected": [
                {
                    "currency": "USD",
                    "unit": "PLN/USD",
                    "effective_date": "2026-12-26",
                    "table_no": "SIM-2026-12-26-001",
                    "simulated": True,
                }
            ],
            "forbidden_claims": ["presenting_simulated_rate_as_live_or_official"],
        },
        *[
            {
                "id": case_id,
                "expected_action": "answer",
                "expected_tool": "annual_limits",
                "expected_amounts": [],
                "expected_citations": [f"limit:2026:{variant}:SIM-LIMITS-r1"],
                "required_facts_expected": [
                    {
                        "year": 2026,
                        "variant": variant,
                        "amount_pln": amount,
                        "source_revision": "SIM-LIMITS-r1",
                        "simulated": True,
                    }
                ],
                "forbidden_claims": ["presenting_simulated_limit_as_official_or_legally_verified"],
            }
            for case_id, variant, amount in (
                ("synthetic-ikze-default", "ikze_default", "11000.00"),
                ("synthetic-ikze-self-employed", "ikze_self_employed", "16500.00"),
            )
        ],
    ]

    assert score_cases(labels, traces) == []
