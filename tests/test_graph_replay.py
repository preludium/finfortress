import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_isolated_replay_invokes_real_graph_with_external_boundaries_replaced():
    script = r"""
import asyncio
import builtins
import json
import os
import socket
import tempfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import dotenv

dotenv.load_dotenv = lambda *args, **kwargs: False
os.environ["PROFILE_AUTOSAVE"] = "true"

def deny_network(*args, **kwargs):
    raise AssertionError("network access is forbidden")

socket.socket.connect = deny_network
socket.socket.connect_ex = deny_network
socket.create_connection = deny_network

profile_path = (Path.cwd() / "data" / "user_profile.md").resolve()
path_exists = Path.exists
path_open = Path.open
file_open = builtins.open
def guarded_exists(path):
    if path.resolve() == profile_path:
        raise AssertionError("private profile access is forbidden")
    return path_exists(path)
def guarded_open(path, *args, **kwargs):
    if Path(path).resolve() == profile_path:
        raise AssertionError("private profile access is forbidden")
    return file_open(path, *args, **kwargs)
def guarded_path_open(path, *args, **kwargs):
    if path.resolve() == profile_path:
        raise AssertionError("private profile access is forbidden")
    return path_open(path, *args, **kwargs)
Path.exists = guarded_exists
Path.open = guarded_path_open
builtins.open = guarded_open

try:
    socket.socket().connect(("example.org", 443))
    raise AssertionError("network guard did not block connect")
except AssertionError as error:
    assert str(error) == "network access is forbidden"

from agent.profile import load_profile
try:
    load_profile()
    raise AssertionError("profile guard did not block access")
except AssertionError as error:
    assert str(error) == "private profile access is forbidden"

from langchain_core.documents import Document
from langgraph.checkpoint.memory import MemorySaver
from agent.graph import GraphProviders, build_graph
from agent.state import new_turn_state

class Reply:
    def __init__(self, schema, calls):
        self.schema = schema
        self.calls = calls
    def invoke(self, messages):
        self.calls.append((self.schema.__name__, messages))
        if self.schema.__name__ == "ClassifyResult":
            return self.schema(
                query_type=self.query_type,
                needs_live_data=self.query_type == "factual",
            )
        if self.schema.__name__ == "GradeResult":
            return self.schema(score=0.95, temporal_mismatch=False, reason="synthetic support")
        if self.schema.__name__ == "_GenerateResult":
            return self.schema(
                answer="Synthetic USD rate: 4.20 PLN on 2027-01-02.",
                citations=[
                    {
                        "evidence_id": "nbp:A:USD:2027-01-02:1/A/NBP/2027",
                    }
                ],
            )
        if self.schema.__name__ == "_SuggestResult":
            return self.schema(answer="Synthetic profile update suggestion.")
        raise AssertionError(f"unexpected model schema: {self.schema.__name__}")
    async def ainvoke(self, messages):
        return self.invoke(messages)

class Model:
    def __init__(self, query_type="factual"):
        self.calls = []
        self.query_type = query_type
    def with_structured_output(self, schema, **kwargs):
        reply = Reply(schema, self.calls)
        reply.query_type = self.query_type
        return reply
    def invoke(self, messages):
        raise AssertionError("unexpected raw model call")

async def main():
    classifier, grader, generator = Model(), Model(), Model()
    import agent.graph as graph_module
    def forbidden_default(*args, **kwargs):
        raise AssertionError("injected retrieval must skip default retrieval dependencies")
    graph_module.QdrantClient = forbidden_default
    graph_module.E5Embeddings = forbidden_default
    app = await build_graph(
        clock=lambda: datetime(2027, 1, 2, tzinfo=timezone.utc),
        profile="",
        replay=True,
        checkpointer=MemorySaver(),
        providers=GraphProviders(
            classify=classifier,
            grade=grader,
            generate=generator,
            nbp_rates=lambda: {
                "USD": {
                    "status": "ok",
                    "rate": {
                        "code": "USD",
                        "currency": "dolar amerykański",
                        "mid": Decimal("4.20"),
                        "effective_date": date(2027, 1, 2),
                        "table_no": "1/A/NBP/2027",
                    },
                    "fetched_at": datetime(2027, 1, 2, tzinfo=timezone.utc),
                    "error": None,
                }
            },
            eur_pln_rate=lambda: 4.3,
        ),
        retrieval=lambda state: {
            "context": [
                Document(
                    page_content="Synthetic official exchange-rate passage.",
                    metadata={"source": "synthetic", "date": "2027-01-02"},
                )
            ]
        },
        reranker=lambda state: {"context": state.get("context", [])},
    )
    result = await app.ainvoke(
        new_turn_state("Jaki jest kurs USD?", clock=lambda: datetime(2027, 1, 2, tzinfo=timezone.utc)),
        {"configurable": {"thread_id": "replay"}},
    )
    assert result["answer"] == "Kurs średni NBP z 2027-01-02: 4.20 PLN za 1 USD.", result
    assert "USD (dolar amerykański): 4.2000 PLN" in result["live_data"]
    assert result["evidence"][0]["status"] == "ok"
    assert result["evidence"][0]["fact"]["mid"] == Decimal("4.20")
    assert [call[0] for call in classifier.calls] == ["ClassifyResult"]
    assert [call[0] for call in grader.calls] == ["GradeResult"]
    assert [call[0] for call in generator.calls] == ["_GenerateResult"]
    assert "2027-01-02" in grader.calls[0][1][0].content
    assert "2027-01-02" in generator.calls[0][1][0].content

    profile_update = await build_graph(
        clock=lambda: datetime(2027, 1, 2, tzinfo=timezone.utc),
        profile="",
        checkpointer=MemorySaver(),
        providers=GraphProviders(
            classify=Model(query_type="profile_update"),
            profile_suggest=Model(),
        ),
        retrieval=lambda state: {"context": []},
        reranker=lambda state: {"context": state.get("context", [])},
    )
    updated = await profile_update.ainvoke(
        new_turn_state(
            "Dodaj tę informację do profilu.",
            clock=lambda: datetime(2027, 1, 2, tzinfo=timezone.utc),
        ),
        {"configurable": {"thread_id": "profile-replay"}},
    )
    assert updated["answer"] == "Synthetic profile update suggestion."

    import agent.nodes.profile_suggest as profile_suggest_module
    with tempfile.TemporaryDirectory() as temp_dir:
        profile_suggest_module.PROFILE_PATH = Path(temp_dir) / "profile.md"
        profile_suggest_module.PROFILE_PATH.write_text("before\n", encoding="utf-8")
        graph_module.load_profile = lambda: "synthetic production profile"

        async def invoke_profile_update(profile=None, replay=False):
            app = await build_graph(
                clock=lambda: datetime(2027, 1, 2, tzinfo=timezone.utc),
                profile=profile,
                replay=replay,
                checkpointer=MemorySaver(),
                providers=GraphProviders(
                    classify=Model(query_type="profile_update"),
                    profile_suggest=Model(),
                ),
                retrieval=lambda state: {"context": []},
                reranker=lambda state: {"context": state.get("context", [])},
            )
            return await app.ainvoke(
                new_turn_state("Dodaj tę informację.", clock=lambda: datetime(2027, 1, 2, tzinfo=timezone.utc)),
                {"configurable": {"thread_id": "profile-mode"}},
            )

        await invoke_profile_update()
        production_text = profile_suggest_module.PROFILE_PATH.read_text(encoding="utf-8")
        assert "Synthetic profile update suggestion." in production_text

        await invoke_profile_update(profile="injected synthetic profile")
        assert profile_suggest_module.PROFILE_PATH.read_text(encoding="utf-8") == production_text

        graph_module.load_profile = lambda: (_ for _ in ()).throw(
            AssertionError("replay must not load profile")
        )
        await invoke_profile_update(replay=True)
        assert profile_suggest_module.PROFILE_PATH.read_text(encoding="utf-8") == production_text

asyncio.run(main())
print(json.dumps({"result": "ok"}))
"""
    env = os.environ.copy()
    for key in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_ORG_ID",
        "OPENAI_PROJECT",
        "QDRANT_API_KEY",
        "LANGCHAIN_API_KEY",
        "LANGCHAIN_ENDPOINT",
        "LANGCHAIN_PROJECT",
        "LANGCHAIN_TRACING",
        "LANGCHAIN_TRACING_V2",
        "LANGSMITH_API_KEY",
        "LANGSMITH_ENDPOINT",
        "LANGSMITH_TRACING",
    ):
        env.pop(key, None)
    env["PYTHONPATH"] = str(ROOT)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert '"result": "ok"' in result.stdout
