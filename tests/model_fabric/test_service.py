"""One selected model call with durable before/after facts."""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from orchestrator.model_fabric.contracts import (
    BillingMode,
    DataClassification,
    FinishReason,
    ModelDescriptor,
    ModelErrorCode,
    ModelInvocationError,
    ModelInvocationStatus,
    ModelLocality,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelRole,
    ModelSelection,
)


REQUEST_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
NOW = datetime(2026, 9, 30, 12, 0, tzinfo=timezone.utc)
LOCAL = ModelSelection(provider_id="local", model_id="qwen")
REMOTE = ModelSelection(provider_id="remote", model_id="model")


def service_module():
    return importlib.import_module("orchestrator.model_fabric.service")


def request(classification=DataClassification.PUBLIC) -> ModelRequest:
    return ModelRequest(
        request_id=REQUEST_ID,
        messages=(ModelMessage(role=ModelRole.USER, content="hello"),),
        data_classification=classification,
    )


class Audit:
    def __init__(self, events: list[str], fail_sequence: int | None = None):
        self.events = events
        self.fail_sequence = fail_sequence
        self.records = []
        self.keys = set()

    def append(self, record):
        self.events.append(f"audit:{record.status.value}")
        if record.sequence == self.fail_sequence or (record.request_id, record.sequence) in self.keys:
            raise RuntimeError("audit DSN=password-secret")
        self.keys.add((record.request_id, record.sequence))
        self.records.append(record)


class Provider:
    def __init__(self, events: list[str], selection=LOCAL, error=None):
        self.events = events
        self.selection = selection
        self.error = error

    def prepare(self):
        self.events.append("prepare")

    def generate(self, incoming):
        self.events.append("generate")
        if self.error:
            raise self.error
        return ModelResponse(
            request_id=incoming.request_id,
            selection=self.selection,
            output_text="answer",
            finish_reason=FinishReason.STOP,
        )


def build(events, audit, provider, selection=LOCAL):
    descriptor = ModelDescriptor(
        provider_id=selection.provider_id,
        model_id=selection.model_id,
        locality=ModelLocality.LOCAL if selection == LOCAL else ModelLocality.REMOTE,
        billing_mode=BillingMode.LOCAL if selection == LOCAL else BillingMode.FREE,
    )
    moments = iter((NOW + timedelta(seconds=i) for i in range(20)))
    return service_module().ModelInvocationService(
        registry={selection: (descriptor, provider)},
        audit=audit,
        clock=lambda: next(moments),
    )


def test_success_records_start_before_one_call_and_terminal_after() -> None:
    events = []
    audit = Audit(events)
    service = build(events, audit, Provider(events))
    result = service.invoke(request(), LOCAL)
    assert result.output_text == "answer"
    assert events == ["audit:STARTED", "prepare", "generate", "audit:SUCCEEDED"]
    assert [(r.sequence, r.status) for r in audit.records] == [
        (0, ModelInvocationStatus.STARTED),
        (1, ModelInvocationStatus.SUCCEEDED),
    ]
    assert audit.records[0].occurred_at == NOW
    assert audit.records[1].occurred_at == NOW + timedelta(seconds=1)


def test_remote_private_denial_never_prepares_provider() -> None:
    events = []
    audit = Audit(events)
    service = build(events, audit, Provider(events, REMOTE), REMOTE)
    with pytest.raises(ModelInvocationError) as exc:
        service.invoke(request(DataClassification.PRIVATE), REMOTE)
    assert exc.value.code is ModelErrorCode.PRIVACY_DENIED
    assert events == ["audit:DENIED"]
    assert audit.records[0].error_code is ModelErrorCode.PRIVACY_DENIED


def test_missing_selection_records_denial_without_provider() -> None:
    events = []
    audit = Audit(events)
    service = build(events, audit, Provider(events))
    with pytest.raises(ModelInvocationError) as exc:
        service.invoke(request(), REMOTE)
    assert exc.value.code is ModelErrorCode.DESTINATION_NOT_CONFIGURED
    assert events == ["audit:DENIED"]
    assert audit.records[0].locality is None


def test_failed_start_audit_blocks_network_and_sanitizes_error() -> None:
    events = []
    audit = Audit(events, fail_sequence=0)
    service = build(events, audit, Provider(events))
    with pytest.raises(ModelInvocationError) as exc:
        service.invoke(request(), LOCAL)
    assert exc.value.code is ModelErrorCode.AUDIT_FAILURE
    assert "password-secret" not in str(exc.value)
    assert events == ["audit:STARTED"]


def test_terminal_audit_failure_never_repeats_or_releases_response() -> None:
    events = []
    audit = Audit(events, fail_sequence=1)
    service = build(events, audit, Provider(events))
    with pytest.raises(ModelInvocationError) as exc:
        service.invoke(request(), LOCAL)
    assert exc.value.code is ModelErrorCode.AUDIT_FAILURE
    assert events == ["audit:STARTED", "prepare", "generate", "audit:SUCCEEDED"]
    assert [r.status for r in audit.records] == [ModelInvocationStatus.STARTED]


def test_duplicate_request_id_blocks_second_provider_call() -> None:
    events = []
    audit = Audit(events)
    service = build(events, audit, Provider(events))
    service.invoke(request(), LOCAL)
    with pytest.raises(ModelInvocationError) as exc:
        service.invoke(request(), LOCAL)
    assert exc.value.code is ModelErrorCode.AUDIT_FAILURE
    assert events.count("generate") == 1


def test_typed_provider_error_records_failure_without_fallback() -> None:
    events = []
    audit = Audit(events)
    provider = Provider(events, error=ModelInvocationError(ModelErrorCode.QUOTA))
    service = build(events, audit, provider)
    with pytest.raises(ModelInvocationError) as exc:
        service.invoke(request(), LOCAL)
    assert exc.value.code is ModelErrorCode.QUOTA
    assert events == ["audit:STARTED", "prepare", "generate", "audit:FAILED"]
    assert audit.records[1].error_code is ModelErrorCode.QUOTA


def test_foreign_provider_exception_is_sanitized() -> None:
    events = []
    audit = Audit(events)
    service = build(events, audit, Provider(events, error=RuntimeError("API key xyz")))
    with pytest.raises(ModelInvocationError) as exc:
        service.invoke(request(), LOCAL)
    assert exc.value.code is ModelErrorCode.PROVIDER_FAILURE
    assert "xyz" not in str(exc.value)
    assert audit.records[1].status is ModelInvocationStatus.FAILED


def test_mismatched_selection_is_invalid_response() -> None:
    events = []
    audit = Audit(events)
    service = build(events, audit, Provider(events, selection=REMOTE))
    with pytest.raises(ModelInvocationError) as exc:
        service.invoke(request(), LOCAL)
    assert exc.value.code is ModelErrorCode.INVALID_RESPONSE
    assert audit.records[1].error_code is ModelErrorCode.INVALID_RESPONSE
