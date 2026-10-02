"""Ollama chat is text-only; tool calls and malformed output fail closed."""

from __future__ import annotations

import importlib
import json
from uuid import UUID

import pytest

from orchestrator.infrastructure.model_fabric.http_transport import HttpResponse
from orchestrator.model_fabric.contracts import (
    CostSource,
    DataClassification,
    FinishReason,
    ModelErrorCode,
    ModelInvocationError,
    ModelMessage,
    ModelRequest,
    ModelRole,
)


def provider_module():
    return importlib.import_module("orchestrator.infrastructure.model_fabric.ollama_provider")


class Runtime:
    def __init__(self):
        self.models = []
        self.endpoint = "http://127.0.0.1:11435"

    def verify_installed(self, model_id):
        self.models.append(model_id)

    def connection_is_managed(self, _connected):
        return True


class Transport:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status
        self.calls = []
        self.timeouts = []

    def post_json(self, endpoint, headers, payload, timeout_seconds, max_response_bytes):
        self.calls.append((endpoint, payload))
        return HttpResponse(self.status, json.dumps(self.payload).encode())

    def post_json_guarded(
        self, endpoint, headers, payload, timeout_seconds, max_response_bytes,
        connection_guard,
    ):
        assert connection_guard(None)
        self.timeouts.append(timeout_seconds)
        return self.post_json(endpoint, headers, payload, timeout_seconds, max_response_bytes)


def request():
    return ModelRequest(
        request_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
        messages=(ModelMessage(role=ModelRole.USER, content="hello"),),
        data_classification=DataClassification.PRIVATE,
    )


def response(message=None, **changes):
    return {
        "message": message if message is not None else {"role": "assistant", "content": "answer"},
        "done": True,
        "done_reason": "stop",
        "prompt_eval_count": 10,
        "eval_count": 3,
        **changes,
    }


def test_text_request_is_nonstreaming_and_usage_is_normalized() -> None:
    module = provider_module()
    runtime = Runtime()
    transport = Transport(response())
    provider = module.OllamaTextProvider(runtime, "qwen:latest", transport)
    result = provider.generate(request())
    assert runtime.models == ["qwen:latest"]
    assert transport.calls[0][0] == "http://127.0.0.1:11435/api/chat"
    payload = transport.calls[0][1]
    assert payload == {
        "model": "qwen:latest",
        "messages": [{"role": "user", "content": "hello"}],
        "stream": False,
    }
    assert result.output_text == "answer"
    assert result.finish_reason is FinishReason.STOP
    assert (result.usage.input_tokens, result.usage.output_tokens, result.usage.total_tokens) == (10, 3, 13)
    assert result.cost.source is CostSource.NOT_AVAILABLE
    assert transport.timeouts == [60]


def test_slow_local_model_can_use_a_bounded_explicit_timeout() -> None:
    transport = Transport(response())
    provider = provider_module().OllamaTextProvider(
        Runtime(), "qwen:latest", transport, timeout_seconds=180,
    )
    assert provider.generate(request()).output_text == "answer"
    assert transport.timeouts == [180]


@pytest.mark.parametrize("invalid", [0, float("inf"), 301, "180"])
def test_local_timeout_rejects_unbounded_or_invalid_values(invalid) -> None:
    with pytest.raises(ModelInvocationError) as exc:
        provider_module().OllamaTextProvider(
            Runtime(), "qwen:latest", Transport(response()),
            timeout_seconds=invalid,
        )
    assert exc.value.code is ModelErrorCode.REQUEST_REJECTED


@pytest.mark.parametrize(
    "reply",
    [
        response({"role": "assistant", "content": "answer", "tool_calls": [{"function": "shell"}]}),
        response({"role": "assistant", "content": "answer", "tool_calls": []}),
        response(done_reason="tool_calls"),
        response({"role": "assistant", "content": [{"type": "image"}]}),
        response({"role": "assistant", "content": ""}),
        response(done=False),
        {"done": True},
    ],
)
def test_tool_calls_nontext_and_malformed_responses_are_rejected(reply) -> None:
    module = provider_module()
    provider = module.OllamaTextProvider(Runtime(), "qwen:latest", Transport(reply))
    with pytest.raises(ModelInvocationError) as exc:
        provider.generate(request())
    assert exc.value.code is ModelErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, ModelErrorCode.AUTHENTICATION), (429, ModelErrorCode.QUOTA),
     (500, ModelErrorCode.PROVIDER_FAILURE), (504, ModelErrorCode.TIMEOUT)],
)
def test_structured_http_status_maps_to_sanitized_error(status, code) -> None:
    module = provider_module()
    provider = module.OllamaTextProvider(Runtime(), "qwen:latest", Transport({}, status=status))
    with pytest.raises(ModelInvocationError) as exc:
        provider.generate(request())
    assert exc.value.code is code


def test_direct_local_adapter_rejects_secret_before_runtime_or_http() -> None:
    runtime = Runtime()
    transport = Transport(response())
    secret_request = request().model_copy(
        update={"data_classification": DataClassification.SECRET}
    )
    provider = provider_module().OllamaTextProvider(runtime, "qwen:latest", transport)
    with pytest.raises(ModelInvocationError) as exc:
        provider.generate(secret_request)
    assert exc.value.code is ModelErrorCode.PRIVACY_DENIED
    assert runtime.models == []
    assert transport.calls == []
