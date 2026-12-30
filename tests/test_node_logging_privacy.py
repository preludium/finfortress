import logging
from types import SimpleNamespace

from agent.nodes.classify import classify
from agent.nodes.rewrite import rewrite


class _Provider:
    def __init__(self, content):
        self.content = content

    def invoke(self, _messages):
        return SimpleNamespace(content=self.content)

    def with_structured_output(self, *_args, **_kwargs):
        return self


def test_rewrite_does_not_log_original_or_rewritten_query(caplog):
    private = "private balance 918273.45 PLN"
    with caplog.at_level(logging.INFO, logger="agent.nodes.rewrite"):
        output = rewrite(
            {"question": private, "rewrite_count": 0},
            llm=_Provider(f"rewritten {private}"),
        )

    assert output["current_query"] == f"rewritten {private}"
    assert private not in caplog.text
    assert "query updated" in caplog.text


def test_classify_exception_text_is_not_logged(caplog):
    private = "private balance 918273.45 PLN"

    class _FailingProvider:
        def with_structured_output(self, *_args, **_kwargs):
            raise ValueError(private)

    with caplog.at_level(logging.ERROR, logger="agent.nodes.classify"):
        output = classify({"question": private}, llm=_FailingProvider())

    assert output["query_type"] == "factual"
    assert "ValueError" in caplog.text
    assert private not in caplog.text
