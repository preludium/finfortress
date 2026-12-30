from datetime import datetime
from typing import cast

from langchain_core.documents import Document

from agent.nodes.generate import build_generate_node
from agent.nodes.fetch_live import build_fetch_live_node
from agent.state import AgentState, INITIAL_STATE


SOURCE = {
    "source": "synthetic.example",
    "author": "Synthetic Author",
    "url": "https://synthetic.example/report",
    "title": "Synthetic report",
    "date": "2026-12-01",
}


class Provider:
    def __init__(self, value):
        self.value = value
        self.raw_calls = 0

    def with_structured_output(self, schema, **_kwargs):
        class Structured:
            def invoke(inner, _messages):
                return schema.model_validate(self.value)

        return Structured()

    def invoke(self, _messages):
        self.raw_calls += 1
        return type("Response", (), {"content": "fabricated [Fake, Author, 2026]"})()


def _state(**updates):
    return cast(
        AgentState,
        {
            **INITIAL_STATE,
            "question": "Co mówi raport?",
            "context": [Document(page_content="Supported statement.", metadata=SOURCE)],
            **updates,
        },
    )


def _response(**updates):
    return {
        "answer": "Wynik raportu [context:1].",
        "citations": [{"evidence_id": "context:1"}],
        "confidence": "high",
        **updates,
    }


def test_retrieval_citations_are_canonicalized_from_context_metadata():
    forged = {
        **SOURCE,
        "evidence_id": "context:1",
        "source": "Forged",
        "url": "https://evil.invalid",
    }
    provider = Provider(_response(citations=[forged]))
    output = build_generate_node(llm=provider)(_state())
    assert output["citations"] == [{**SOURCE, "evidence_id": "context:1"}]
    assert "https://evil.invalid" not in output["answer"]

    provider = Provider(_response())
    output = build_generate_node(llm=provider)(_state())
    assert output["citations"] == [{**SOURCE, "evidence_id": "context:1"}]
    assert "[synthetic.example, Synthetic Author, 2026-12-01]" in output["answer"]


def test_provider_can_select_passage_id_from_actual_prompt_and_optional_metadata_works():
    class PromptProvider(Provider):
        def with_structured_output(self, schema, **_kwargs):
            class Structured:
                def invoke(inner, messages):
                    prompt = messages[-1].content
                    assert "[context:1]" in prompt
                    assert "source=pdf.example" in prompt
                    return schema.model_validate(
                        {
                            "answer": "Źródło [context:1].",
                            "citations": [{"evidence_id": "context:1"}],
                        }
                    )

            return Structured()

    doc = Document(page_content="PDF content.", metadata={"source": "pdf.example"})
    output = build_generate_node(llm=PromptProvider(None))(_state(context=[doc]))
    assert output["citations"] == [
        {
            "source": "pdf.example",
            "author": "",
            "url": "",
            "title": "",
            "date": "",
            "evidence_id": "context:1",
        }
    ]
    assert output["answer"] == "Źródło [pdf.example]."


def test_untrusted_inline_url_is_rejected_even_with_valid_passage_id():
    provider = Provider(_response(answer="Źródło [context:1], więcej: https://evil.invalid/x"))
    output = build_generate_node(llm=provider)(_state())
    assert output["decision"]["action"] == "abstain"
    assert output["citations"] == []


def test_unlisted_inline_passage_reference_is_rejected():
    provider = Provider(_response(answer="Źródło [context:99]. [context:1]"))
    output = build_generate_node(llm=provider)(_state())
    assert output["decision"]["action"] == "abstain"


def test_unverified_live_data_and_malformed_calculator_result_are_refused():
    provider = Provider(_response())
    live = build_generate_node(llm=provider)(_state(live_data="USD 4.00 PLN"))
    assert live["decision"]["action"] == "abstain"
    bad_calc = build_generate_node(llm=provider)(_state(calc_result="estimated amount 123"))
    assert bad_calc["decision"]["action"] == "abstain"


def test_bond_provider_provenance_flows_to_generation_with_context():
    fetched = build_fetch_live_node(
        obligacje_rates=lambda: "COI: 6.55% [source details]",
        clock=lambda: datetime.fromisoformat("2026-12-30T12:00:00+00:00"),
    )(
        _state(
            question="Jakie jest oprocentowanie obligacji COI?",
            needs_live_data=True,
            context=[Document(page_content="Background.", metadata=SOURCE)],
        )
    )
    assert fetched["live_sources"][0]["source"] == "obligacjeskarbowe.pl"

    class PromptProvider(Provider):
        def with_structured_output(self, schema, **_kwargs):
            class Structured:
                def invoke(inner, messages):
                    prompt = messages[-1].content
                    assert "[live:1] obligacjeskarbowe.pl" in prompt
                    assert "COI: 6.55%" in prompt
                    return schema.model_validate(
                        {
                            "answer": "COI 6,55% [live:1].",
                            "citations": [{"evidence_id": "live:1"}],
                        }
                    )

            return Structured()

    output = build_generate_node(llm=PromptProvider(None))(_state(**fetched))
    assert "COI 6,55% [obligacjeskarbowe.pl, 2026-12-30]" in output["answer"]
    assert output["citations"] == [
        {
            "source": "obligacjeskarbowe.pl",
            "author": "",
            "url": "https://www.obligacjeskarbowe.pl/",
            "title": "obligacjeskarbowe.pl",
            "date": "2026-12-30",
            "evidence_id": "live:1",
        }
    ]


def test_live_answer_cannot_skip_its_source_when_no_documents_were_found():
    live = {**SOURCE, "evidence_id": "live:1", "content": "COI 6,55%"}
    state = _state(context=[], live_data=live["content"], live_sources=[live])
    output = build_generate_node(llm=Provider({"answer": "COI 7%", "citations": []}))(state)
    assert output["decision"]["action"] == "abstain"


def test_incidental_search_results_do_not_require_unrelated_calculator_citations():
    provider = Provider(
        {"answer": "123 PLN [Kalkulator FinFortress, 2026-12-30].", "citations": []}
    )
    state = _state(
        as_of="2026-12-30", calc_result="Calculator (monthly_payment):\n  payment: 123.00"
    )
    output = build_generate_node(llm=provider)(state)
    assert output["citations"][0]["source"] == "Kalkulator FinFortress"


def test_calculation_only_path_uses_canonical_calculator_citation():
    provider = Provider(
        {
            "answer": "Wynik obliczenia: 123 PLN [Kalkulator FinFortress, 2026-12-30].",
            "citations": [],
        }
    )
    output = build_generate_node(llm=provider)(
        _state(
            as_of="2026-12-30",
            context=[],
            calc_result="Calculator (monthly_payment):\n  payment: 123.00",
        )
    )
    assert output["citations"] == [
        {
            "source": "Kalkulator FinFortress",
            "author": "FinFortress",
            "url": "",
            "title": "Wynik obliczenia",
            "date": "2026-12-30",
        }
    ]
    assert "123 PLN" in output["answer"]


def test_malformed_output_never_falls_back_to_unvalidated_model_text():
    provider = Provider(ValueError("invalid structured response"))
    output = build_generate_node(llm=provider)(_state())
    assert output["decision"]["action"] == "abstain"
    assert "fabricated" not in output["answer"]
    assert output["citations"] == []
    assert provider.raw_calls == 0


def test_confidence_uses_grade_not_model_claim():
    provider = Provider(_response(confidence="high"))
    output = build_generate_node(llm=provider)(_state(avg_grade=0.1))
    assert output["confidence"] == "low"
