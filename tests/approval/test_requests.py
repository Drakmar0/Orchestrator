"""Exact, minimal view and fail-closed approval boundary."""

from dataclasses import fields
from datetime import datetime, timezone
from uuid import uuid4

import pytest


def _module():
    from orchestrator.approval import requests

    return requests


def test_request_view_has_only_displayable_scope_fields():
    module = _module()
    assert {field.name for field in fields(module.RequestView)} == {
        "state", "action_id", "operation", "worker_id", "expires_at",
    }
    view = module.RequestView(
        state="PENDING", action_id=uuid4(), operation="WORKER_STATUS_READ",
        worker_id=uuid4(), expires_at=datetime(2026, 10, 6, tzinfo=timezone.utc),
    )
    assert "proof" not in repr(view).lower()
    with pytest.raises(Exception):
        view.state = "APPROVED"


def test_bad_clock_does_not_start_or_approve_request():
    module = _module()
    from orchestrator.infrastructure.approval.webauthn_verifier import LocalWebAuthnVerifier

    class Store:
        def __getattr__(self, name):
            raise AssertionError("store must not be touched")

    service = module.LocalApprovalService(
        Store(), LocalWebAuthnVerifier(),
        lambda: (_ for _ in ()).throw(RuntimeError("secret clock")),
        lambda action_id: None,
        origin="http://localhost:8123",
    )
    with pytest.raises(module.LocalApprovalError, match="local approval unavailable") as error:
        service.read_request("session", uuid4())
    assert error.value.__cause__ is None
    assert "secret" not in str(error.value)
