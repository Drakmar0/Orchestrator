"""Remote Chat Completions adapter stays text-only and cost-unknown by default."""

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
from orchestrator.operational.contracts.common import SecretReference


def remote_module():
    return importlib.import_module("orchestrator.infrastructure.model_fabric.remote_chat_provider")


class Resolver:
    def __init__(self, events=None, failure=None):
        self.events = events if events is not None else []
        self.failure = failure

    def resolve(self, reference):
        self.events.append("resolve")
        if self.failure:
            raise self.failure
        assert reference.key == "remote_token"
        return "secret-token"


class Transport:
    def __init__(self, result, status=200, events=None):
        self.result = result
        self.status = status
        self.events = events if events is not None else []
        self.calls = []

    def post_json(self, endpoint, headers, payload, timeout_seconds, max_response_bytes):
        self.events.append("http")
        self.calls.append((endpoint, headers, payload))
        return HttpResponse(self.status, json.dumps(self.result).encode())


def request():
    return ModelRequest(
        request_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
        messages=(ModelMessage(role=ModelRole.USER, content="hello"),),
        data_classification=DataClassification.PUBLIC,
    )


def answer(message=None, usage=None):
    result = {
        "model": "model-v2",
        "choices": [
            {"message": message if message is not None else {
                "role": "assistant", "content": "answer"
            }, "finish_reason": "stop"}
        ],
    }
    if usage is not None:
        result["usage"] = usage
    return result


def provider(transport, resolver=None, endpoint="https://api.example.test/v1/chat/completions"):
    return remote_module().RemoteChatTextProvider(
        provider_id="chosen-free",
        endpoint=endpoint,
        model_id="model-v2",
        credential_reference=SecretReference(provider="environment", key="remote_token"),
        secret_resolver=resolver or Resolver(),
        transport=transport,
    )


def test_text_and_reported_usage_normalize_without_invented_cost() -> None:
    transport = Transport(answer(usage={"prompt_tokens": 7, "completion_tokens": 4}))
    result = provider(transport).generate(request())
    assert result.selection.provider_id == "chosen-free"
    assert result.output_text == "answer"
    assert result.finish_reason is FinishReason.STOP
    assert result.reported_version == "model-v2"
    assert (result.usage.input_tokens, result.usage.output_tokens, result.usage.total_tokens) == (7, 4, None)
    assert (result.cost.source, result.cost.amount) == (CostSource.NOT_AVAILABLE, None)
    endpoint, headers, payload = transport.calls[0]
    assert endpoint == "https://api.example.test/v1/chat/completions"
    assert headers == {"Authorization": "Bearer secret-token"}
    assert payload == {
        "model": "model-v2",
        "messages": [{"role": "user", "content": "hello"}],
        "stream": False,
        "n": 1,
    }


@pytest.mark.parametrize(
    "reply",
    [
        answer(message={"role": "assistant", "content": "answer", "tool_calls": [{"id": "1"}]}),
        {"choices": [{"message": {"role": "assistant", "content": "answer"},
                      "finish_reason": "tool_calls"}]},
        answer(message={"role": "assistant", "content": "answer", "function_call": {"name": "shell"}}),
        answer(message={"role": "assistant", "content": [{"type": "image"}]}),
        answer(message={"role": "assistant", "content": ""}),
        {"choices": []},
    ],
)
def test_tool_calls_and_malformed_choices_fail_closed(reply) -> None:
    with pytest.raises(ModelInvocationError) as exc:
        provider(Transport(reply)).generate(request())
    assert exc.value.code is ModelErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, ModelErrorCode.AUTHENTICATION), (403, ModelErrorCode.AUTHENTICATION),
     (429, ModelErrorCode.QUOTA), (500, ModelErrorCode.PROVIDER_FAILURE),
     (504, ModelErrorCode.TIMEOUT)],
)
def test_http_status_maps_without_raw_body(status, code) -> None:
    with pytest.raises(ModelInvocationError) as exc:
        provider(Transport({"error": "password=secret"}, status=status)).generate(request())
    assert exc.value.code is code
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize(
    "endpoint",
    ["http://api.example.test/v1/chat/completions",
     "https://user:pass@api.example.test/v1/chat/completions",
     "https://api.example.test/v1/chat/completions?key=secret"],
)
def test_invalid_endpoint_is_rejected_before_secret_resolution(endpoint) -> None:
    events = []
    with pytest.raises(ModelInvocationError) as exc:
        provider(Transport(answer(), events=events), Resolver(events), endpoint).generate(request())
    assert exc.value.code is ModelErrorCode.REQUEST_REJECTED
    assert events == []


def test_secret_resolver_error_is_sanitized_without_network() -> None:
    events = []
    resolver = Resolver(events, failure=RuntimeError("token super-secret"))
    transport = Transport(answer(), events=events)
    with pytest.raises(ModelInvocationError) as exc:
        provider(transport, resolver).generate(request())
    assert exc.value.code is ModelErrorCode.AUTHENTICATION
    assert "super-secret" not in str(exc.value)
    assert events == ["resolve"]


def test_direct_remote_call_rejects_private_data_before_credential_or_network() -> None:
    events = []
    transport = Transport(answer(), events=events)
    private_request = request().model_copy(
        update={"data_classification": DataClassification.PRIVATE}
    )
    with pytest.raises(ModelInvocationError) as exc:
        provider(transport, Resolver(events)).generate(private_request)
    assert exc.value.code is ModelErrorCode.PRIVACY_DENIED
    assert events == []


@pytest.mark.parametrize("reply", [
    {"choices": [{"message": {"role": "assistant", "content": "one"},
                  "finish_reason": "stop"},
                 {"message": {"role": "assistant", "content": "two"},
                  "finish_reason": "stop"}]},
    answer(usage={"prompt_tokens": True}),
])
def test_ambiguous_choices_or_invalid_usage_fail_closed(reply) -> None:
    with pytest.raises(ModelInvocationError) as exc:
        provider(Transport(reply)).generate(request())
    assert exc.value.code is ModelErrorCode.INVALID_RESPONSE
