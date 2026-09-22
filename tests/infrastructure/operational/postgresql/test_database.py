"""Tests for sanitized construction of the operational PostgreSQL engine."""

from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.config.models import PostgreSQLConfig
from orchestrator.operational.contracts import SecretReference
from orchestrator.operational.ports.persistence import OperationalPersistenceError
from orchestrator.operational.ports.secrets import SecretResolutionError
from orchestrator.infrastructure.operational.postgresql import database


SECRET = "task11-resolved-password"
TARGET = "postgresql+psycopg://db.example/orchestrator"
REFERENCE = SecretReference(provider="environment", key="TEST_DB_PASSWORD")
CONFIG = PostgreSQLConfig(
    target=TARGET,
    secret=REFERENCE,
    required_revision="0002_v01c_readiness_claim_locks",
)


class RecordingResolver:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.references: list[SecretReference] = []

    def resolve(self, reference: SecretReference) -> str:
        self.references.append(reference)
        if self.error is not None:
            raise self.error
        return SECRET


def test_engine_factory_resolves_exact_reference_and_uses_safe_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    sentinel = object()

    def fake_create_engine(target: str, **kwargs: object) -> object:
        calls.append((target, kwargs))
        return sentinel

    monkeypatch.setattr(database, "create_engine", fake_create_engine)
    resolver = RecordingResolver()

    assert database.build_operational_engine(CONFIG, resolver) is sentinel
    assert resolver.references == [REFERENCE]
    assert calls == [(TARGET, {"pool_pre_ping": True, "connect_args": {"password": SECRET}})]
    assert CONFIG.target == TARGET
    assert CONFIG.secret == REFERENCE
    assert SECRET not in CONFIG.model_dump_json()


@pytest.mark.parametrize(
    "failure",
    (
        SecretResolutionError(f"resolver exposed {SECRET}"),
        RuntimeError(f"driver exposed {SECRET} at {TARGET}"),
    ),
)
def test_engine_factory_sanitizes_resolution_and_driver_errors(
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
) -> None:
    resolver = RecordingResolver(
        error=failure if isinstance(failure, SecretResolutionError) else None,
    )

    def failing_create_engine(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise failure

    monkeypatch.setattr(database, "create_engine", failing_create_engine)

    with pytest.raises(OperationalPersistenceError) as captured:
        database.build_operational_engine(CONFIG, resolver)

    message = str(captured.value)
    assert message == "operational database engine creation failed"
    assert SECRET not in message
    assert TARGET not in message
    assert "resolver exposed" not in message
    assert "driver exposed" not in message


def test_database_adapter_never_runs_schema_management() -> None:
    source = Path(database.__file__).read_text(encoding="utf-8")
    assert "command.upgrade" not in source
    assert "create_all" not in source
