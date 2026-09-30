"""Public, provider-neutral contracts for text inference."""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest
from pydantic import ValidationError


REQUEST_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
NOW = datetime(2026, 9, 30, 12, 0, tzinfo=timezone.utc)


def contracts():
    return importlib.import_module("orchestrator.model_fabric.contracts")


def test_request_requires_explicit_classification_and_messages() -> None:
    c = contracts()
    message = c.ModelMessage(role=c.ModelRole.USER, content="hello")
    with pytest.raises(ValidationError):
        c.ModelRequest(request_id=REQUEST_ID, messages=(message,))
    with pytest.raises(ValidationError):
        c.ModelRequest(
            request_id=REQUEST_ID,
            messages=(),
            data_classification=c.DataClassification.PUBLIC,
        )


def test_request_excludes_tools_destinations_and_credentials() -> None:
    c = contracts()
    base = dict(
        request_id=REQUEST_ID,
        messages=(c.ModelMessage(role=c.ModelRole.USER, content="hello"),),
        data_classification=c.DataClassification.PUBLIC,
    )
    for extra in ("tools", "endpoint", "credential", "functions", "file_path"):
        with pytest.raises(ValidationError):
            c.ModelRequest(**base, **{extra: "untrusted"})


def test_request_and_selection_reject_invalid_fields_and_are_frozen() -> None:
    c = contracts()
    with pytest.raises(ValidationError):
        c.ModelMessage(role=c.ModelRole.USER, content="")
    with pytest.raises(ValidationError):
        c.ModelSelection(provider_id="", model_id="model")
    with pytest.raises(ValidationError):
        c.ModelRequest(
            request_id=REQUEST_ID,
            messages=(c.ModelMessage(role=c.ModelRole.USER, content="hello"),),
            data_classification=c.DataClassification.PUBLIC,
            max_output_tokens=0,
        )
    selected = c.ModelSelection(provider_id="local", model_id="qwen")
    with pytest.raises(ValidationError):
        selected.model_id = "other"


def test_usage_and_cost_do_not_invent_zero() -> None:
    c = contracts()
    usage = c.ModelUsage()
    cost = c.CostEstimate(source=c.CostSource.NOT_AVAILABLE)
    assert (usage.input_tokens, usage.output_tokens, usage.total_tokens) == (
        None,
        None,
        None,
    )
    assert (cost.amount, cost.currency) == (None, None)
    with pytest.raises(ValidationError):
        c.CostEstimate(source=c.CostSource.NOT_AVAILABLE, amount=Decimal("0"))
    with pytest.raises(ValidationError):
        c.ModelUsage(input_tokens=-1)


def test_audit_record_rejects_invalid_sequence_status_and_naive_time() -> None:
    c = contracts()
    base = dict(
        request_id=REQUEST_ID,
        sequence=0,
        status=c.ModelInvocationStatus.STARTED,
        occurred_at=NOW,
        selection=c.ModelSelection(provider_id="local", model_id="qwen"),
        locality=c.ModelLocality.LOCAL,
        data_classification=c.DataClassification.PUBLIC,
    )
    assert c.ModelInvocationRecord(**base).sequence == 0
    with pytest.raises(ValidationError):
        c.ModelInvocationRecord(**{**base, "sequence": 1})
    with pytest.raises(ValidationError):
        c.ModelInvocationRecord(**{**base, "occurred_at": NOW.replace(tzinfo=None)})
    with pytest.raises(ValidationError):
        c.ModelInvocationRecord(
            **{**base, "occurred_at": NOW + timedelta(hours=1), "status": c.ModelInvocationStatus.SUCCEEDED}
        )


def test_error_has_closed_code_and_sanitized_message() -> None:
    c = contracts()
    error = c.ModelInvocationError(c.ModelErrorCode.AUTHENTICATION)
    assert error.code is c.ModelErrorCode.AUTHENTICATION
    assert "token" not in str(error).lower()
    assert "http" not in str(error).lower()
