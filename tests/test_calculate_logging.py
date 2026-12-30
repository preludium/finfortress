import logging

import agent.tools.calculator as calculator
from agent.nodes.calculate import CalculateRequest, build_calculate_node


class _StructuredOutput:
    def __init__(self, request):
        self.request = request

    def invoke(self, _messages):
        if isinstance(self.request, Exception):
            raise self.request
        return self.request


class _Provider:
    def __init__(self, request):
        self.request = request

    def with_structured_output(self, *_args, **_kwargs):
        return _StructuredOutput(self.request)


def _state():
    return {"query_type": "calculation", "question": "calculate this"}


def test_calculate_logs_param_names_but_not_financial_values(caplog):
    with caplog.at_level(logging.INFO, logger="agent.nodes.calculate"):
        build_calculate_node(
            llm=_Provider(CalculateRequest(formula="belka", params={"gain": 918273.45}))
        )(_state())

    assert "param_names=['gain']" in caplog.text
    assert "918273.45" not in caplog.text


def test_calculate_does_not_log_values_embedded_in_exceptions(caplog):
    secret = "private-balance-918273.45"
    with caplog.at_level(logging.ERROR, logger="agent.nodes.calculate"):
        build_calculate_node(llm=_Provider(ValueError(secret)))(_state())

    assert "ValueError" in caplog.text
    assert secret not in caplog.text


def test_calculate_execution_error_does_not_log_financial_values(caplog, monkeypatch):
    secret = "private-balance-918273.45"

    def fail(**_params):
        raise ValueError(secret)

    monkeypatch.setattr(calculator, "belka_tax", fail)
    request = CalculateRequest(formula="belka", params={"gain": 918273.45})
    with caplog.at_level(logging.WARNING, logger="agent.nodes.calculate"):
        build_calculate_node(llm=_Provider(request))(_state())

    assert "formula=belka" in caplog.text
    assert "ValueError" in caplog.text
    assert secret not in caplog.text
