"""Policy and audit ordering with a configured, simulated free remote provider."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from orchestrator.model_fabric.contracts import (
    BillingMode,
    DataClassification,
    ModelDescriptor,
    ModelErrorCode,
    ModelInvocationError,
    ModelInvocationStatus,
    ModelLocality,
    ModelMessage,
    ModelRequest,
    ModelRole,
    ModelSelection,
)
from orchestrator.model_fabric.service import ModelInvocationService
from orchestrator.operational.contracts.common import SecretReference


SELECTION = ModelSelection(provider_id="chosen-free", model_id="model-v2")
NOW = datetime(2026, 9, 30, 12, 0, tzinfo=timezone.utc)


class Audit:
    def __init__(self, events):
        self.events = events
        self.records = []

    def append(self, record):
        self.events.append(record.status.value)
        self.records.append(record)


class Resolver:
    def __init__(self, events):
        self.events = events

    def resolve(self, _reference):
        self.events.append("resolve")
        return "token"


class Transport:
    def __init__(self, events):
        self.events = events

    def post_json(self, *_args, **_kwargs):
        from orchestrator.infrastructure.model_fabric.http_transport import HttpResponse

        self.events.append("http")
        return HttpResponse(
            200,
            b'{"choices":[{"message":{"role":"assistant","content":"answer"},"finish_reason":"stop"}]}',
        )


def test_remote_public_free_orders_audit_secret_and_network() -> None:
    from orchestrator.infrastructure.model_fabric.remote_chat_provider import RemoteChatTextProvider

    events = []
    audit = Audit(events)
    provider = RemoteChatTextProvider(
        provider_id="chosen-free",
        endpoint="https://api.example.test/v1/chat/completions",
        model_id="model-v2",
        credential_reference=SecretReference(provider="environment", key="token"),
        secret_resolver=Resolver(events),
        transport=Transport(events),
    )
    descriptor = ModelDescriptor(
        provider_id="chosen-free", model_id="model-v2",
        locality=ModelLocality.REMOTE, billing_mode=BillingMode.FREE,
    )
    moments = iter([NOW, NOW + timedelta(seconds=1), NOW + timedelta(seconds=2)])
    service = ModelInvocationService(
        registry={SELECTION: (descriptor, provider)},
        audit=audit, clock=lambda: next(moments),
    )
    base = dict(
        request_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
        messages=(ModelMessage(role=ModelRole.USER, content="hello"),),
    )
    response = service.invoke(
        ModelRequest(**base, data_classification=DataClassification.PUBLIC), SELECTION
    )
    assert response.output_text == "answer"
    assert events == ["STARTED", "resolve", "http", "SUCCEEDED"]
    assert [r.status for r in audit.records] == [
        ModelInvocationStatus.STARTED, ModelInvocationStatus.SUCCEEDED
    ]


@pytest.mark.parametrize(
    ("classification", "billing", "code"),
    [
        (DataClassification.PRIVATE, BillingMode.FREE, ModelErrorCode.PRIVACY_DENIED),
        (DataClassification.PUBLIC, BillingMode.PAID, ModelErrorCode.BILLING_DENIED),
        (DataClassification.PUBLIC, BillingMode.UNKNOWN, ModelErrorCode.BILLING_DENIED),
    ],
)
def test_denied_remote_invocation_never_resolves_secret_or_sends_http(
    classification, billing, code
) -> None:
    from orchestrator.infrastructure.model_fabric.remote_chat_provider import RemoteChatTextProvider

    events = []
    provider = RemoteChatTextProvider(
        provider_id="chosen-free", endpoint="https://api.example.test/v1/chat/completions",
        model_id="model-v2",
        credential_reference=SecretReference(provider="environment", key="token"),
        secret_resolver=Resolver(events), transport=Transport(events),
    )
    descriptor = ModelDescriptor(
        provider_id="chosen-free", model_id="model-v2",
        locality=ModelLocality.REMOTE, billing_mode=billing,
    )
    service = ModelInvocationService(
        registry={SELECTION: (descriptor, provider)}, audit=Audit(events),
        clock=lambda: NOW,
    )
    with pytest.raises(ModelInvocationError) as exc:
        service.invoke(
            ModelRequest(
                request_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
                messages=(ModelMessage(role=ModelRole.USER, content="hello"),),
                data_classification=classification,
            ),
            SELECTION,
        )
    assert exc.value.code is code
    assert events == ["DENIED"]
