from __future__ import annotations

import socket
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from langchain_core.documents import Document
from agent.graph import GraphProviders, build_workflow

NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)


class _Structured:
    def __init__(self, schema, kind):
        self.schema, self.kind = schema, kind

    def invoke(self, messages):
        text = messages[-1].content
        if self.schema.__name__ == "ClassifyResult":
            return self.schema(query_type="factual", needs_live_data=True)
        if self.schema.__name__ == "GradeResult":
            return self.schema(score=0.95, reason="synthetic demo")
        if self.schema.__name__ == "_GenerateResult":
            evidence_ids = re.findall(r"nbp:A:USD:[^\s:]+:[0-9]+/A/NBP/[0-9]{4}", text)
            return self.schema(
                answer="Synthetic demo response.",
                citations=[{"evidence_id": evidence_id} for evidence_id in evidence_ids],
            )
        raise AssertionError(f"Unexpected synthetic provider call: {self.schema.__name__}")

    async def ainvoke(self, messages):
        return self.invoke(messages)


class _Provider:
    def with_structured_output(self, schema, **kwargs):
        return _Structured(schema, self)

    def invoke(self, messages):
        raise AssertionError("Raw provider calls are disabled in synthetic demo.")


def _usd_results():
    def rates():
        return {
            "USD": {
                "status": "ok",
                "rate": {
                    "code": "USD",
                    "currency": "dolar amerykański",
                    "mid": Decimal("4.1234"),
                    "effective_date": date(2026, 12, 24),
                    "table_no": "249/A/NBP/2026",
                },
                "fetched_at": NOW,
                "error": None,
            }
        }

    return rates


async def build_synthetic_graph():
    provider = _Provider()
    providers = GraphProviders(
        classify=provider,
        calculate=provider,
        grade=provider,
        generate=provider,
        rewrite=provider,
        profile_suggest=provider,
        nbp_rates=_usd_results(),
        eur_pln_rate=lambda: 4.0,
        obligacje_rates=lambda: "Synthetic bonds unavailable.",
        etf_prices=lambda *args, **kwargs: "Synthetic ETF prices unavailable.",
    )
    required = (
        providers.classify,
        providers.calculate,
        providers.grade,
        providers.generate,
        providers.rewrite,
        providers.profile_suggest,
        providers.nbp_rates,
        providers.eur_pln_rate,
        providers.obligacje_rates,
        providers.etf_prices,
    )
    if any(value is None for value in required):
        raise RuntimeError("Synthetic demo requires every provider injection.")
    workflow = build_workflow(
        clock=lambda: NOW,
        profile="",
        retrieval=lambda state: {
            "context": [
                Document(
                    page_content="Synthetic demo retrieval.", metadata={"source": "synthetic demo"}
                )
            ]
        },
        reranker=lambda state: {"context": state.get("context", [])},
        providers=providers,
    )
    return _SyntheticGraph(workflow.compile())


class _SyntheticGraph:
    def __init__(self, graph):
        self.graph = graph

    async def ainvoke(self, state, config=None):
        result = await self.graph.ainvoke(state)
        return _label_synthetic_output(result)

    async def astream(self, state, config=None, stream_mode="updates"):
        async for chunk in self.graph.astream(state, config=config, stream_mode=stream_mode):
            if stream_mode == "updates" and isinstance(chunk, dict):
                yield {
                    node: _label_synthetic_output(output) if isinstance(output, dict) else output
                    for node, output in chunk.items()
                }
            else:
                yield _label_synthetic_output(chunk) if isinstance(chunk, dict) else chunk


def _label_synthetic_output(result):
    if isinstance(result.get("answer"), str):
        result["answer"] = result["answer"].replace("Kurs średni NBP", "Symulowany kurs USD")

    citations = result.get("citations")
    if isinstance(citations, list):
        result["citations"] = [
            {
                **citation,
                "source": "SIMULATED (synthetic demo)",
                "author": "FinFortress synthetic fixture",
                "title": "Simulated USD rate (not NBP)",
                "url": "https://synthetic-rate.invalid/usd",
                "evidence_id": citation.get("evidence_id", "").replace("nbp:", "synthetic:"),
            }
            if isinstance(citation, dict) and citation.get("source") == "NBP"
            else citation
            for citation in citations
        ]
    return result


def install_egress_guard():
    original = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_create_connection = socket.create_connection

    def is_loopback(address):
        host = address[0] if isinstance(address, tuple) else address
        return host in {"127.0.0.1", "::1", "localhost"}

    def loopback_only(sock, address):
        if not is_loopback(address):
            raise OSError("Synthetic demo blocks non-loopback network access.")
        return original(sock, address)

    def loopback_connect_ex(sock, address):
        if not is_loopback(address):
            raise OSError("Synthetic demo blocks non-loopback network access.")
        return original_connect_ex(sock, address)

    def loopback_create_connection(address, *args, **kwargs):
        if not is_loopback(address):
            raise OSError("Synthetic demo blocks non-loopback network access.")
        return original_create_connection(address, *args, **kwargs)

    socket.socket.connect = loopback_only
    socket.socket.connect_ex = loopback_connect_ex
    socket.create_connection = loopback_create_connection
    private_profile = Path(__file__).resolve().parents[1] / "data" / "user_profile.md"
    original_exists = Path.exists
    original_open = Path.open

    def deny_profile(path, *args, **kwargs):
        if path.resolve() == private_profile:
            raise PermissionError("Synthetic demo denies private profile access.")

    def guarded_exists(path):
        deny_profile(path)
        return original_exists(path)

    def guarded_open(path, *args, **kwargs):
        deny_profile(path)
        return original_open(path, *args, **kwargs)

    Path.exists = guarded_exists
    Path.open = guarded_open
