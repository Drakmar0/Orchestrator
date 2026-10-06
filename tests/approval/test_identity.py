"""Fail-closed local identity service boundaries."""

import os
from datetime import datetime, timezone

import pytest


ORIGIN = "http://localhost:8123"


def _service(store, clock):
    from orchestrator.approval.identity import LocalIdentityService
    from orchestrator.infrastructure.approval.webauthn_verifier import LocalWebAuthnVerifier

    return LocalIdentityService(
        store, LocalWebAuthnVerifier(), clock, os.urandom, origin=ORIGIN
    )


def test_failed_clock_does_not_create_bootstrap_or_actor():
    class Store:
        def __getattr__(self, name):
            raise AssertionError("database must not be touched")

    service = _service(Store(), lambda: (_ for _ in ()).throw(RuntimeError("clock detail")))
    with pytest.raises(Exception, match="local identity unavailable") as error:
        service.start_first_enrollment()
    assert "clock detail" not in str(error.value)
    assert error.value.__cause__ is None


def test_naive_clock_fails_closed_before_store_call():
    class Store:
        def __getattr__(self, name):
            raise AssertionError("database must not be touched")

    service = _service(Store(), lambda: datetime(2026, 10, 6))
    with pytest.raises(Exception, match="local identity unavailable"):
        service.start_first_enrollment()


def test_store_failure_does_not_produce_context_or_secrets():
    class Store:
        def start_first_enrollment(self, **kwargs):
            raise RuntimeError("postgresql://user:secret@localhost")

    service = _service(Store(), lambda: datetime(2026, 10, 6, tzinfo=timezone.utc))
    with pytest.raises(Exception, match="local identity unavailable") as error:
        service.start_first_enrollment()
    assert "secret" not in str(error.value)
    assert error.value.__cause__ is None


@pytest.mark.parametrize("origin", (
    "http://localhost:8123.attacker.test", "http://localhost:8123@evil.test",
    "https://localhost:8123", "http://127.0.0.1:8123", "http://localhost:8123/path",
))
def test_identity_requires_exact_localhost_origin(origin):
    from orchestrator.approval.identity import LocalIdentityService
    from orchestrator.infrastructure.approval.webauthn_verifier import LocalWebAuthnVerifier

    with pytest.raises(Exception, match="local identity unavailable"):
        LocalIdentityService(object(), LocalWebAuthnVerifier(),
                             lambda: datetime.now(timezone.utc), os.urandom, origin=origin)


def test_sensitive_key_operation_rejects_unknown_purpose_before_database_access():
    class Store:
        def __getattr__(self, name):
            raise AssertionError("invalid purpose must be rejected first")

    service = _service(Store(), lambda: datetime(2026, 10, 6, tzinfo=timezone.utc))
    with pytest.raises(Exception, match="local identity unavailable"):
        service.begin_sensitive_operation("opaque", "EXPORT_PRIVATE_KEY")


def test_sensitive_key_operation_rejects_stale_session():
    class Store:
        def resolve_session(self, token_digest, now):
            return None

    service = _service(Store(), lambda: datetime(2026, 10, 6, tzinfo=timezone.utc))
    with pytest.raises(Exception, match="local identity unavailable"):
        service.begin_sensitive_operation("expired", "ADD_KEY")
