from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

import pytest

from orchestrator.operational.contracts.common import SchemaCompatibilityPolicy
from orchestrator.operational.contracts.qualification import ProbeOutcome
from orchestrator.operational.contracts.readiness import (
    ReadinessCheckStatus,
    ReadinessFailureCode,
)

NOW = datetime(2026, 9, 28, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000205")


class Result:
    def __init__(self, value=1):
        self.value = value

    def scalar_one(self):
        return self.value


class Connection:
    def __init__(self, calls, *, result=1, fail=None):
        self.calls = calls
        self.result = result
        self.fail = fail

    def begin(self):
        self.calls.append("begin")
        if self.fail == "begin":
            raise RuntimeError("private begin detail")

    def select_one(self):
        self.calls.append("select")
        if self.fail == "select":
            raise RuntimeError("private select detail")
        return Result(self.result)

    def rollback(self):
        self.calls.append("rollback")
        if self.fail == "rollback":
            raise RuntimeError("private rollback detail")

    def close(self):
        self.calls.append("close")
        if self.fail == "close":
            raise RuntimeError("private close detail")


class ConnectionProbe:
    def __init__(self, *, result=1, fail=None):
        self.calls = []
        self.fail = fail
        self.connection = Connection(self.calls, result=result, fail=fail)

    def connect(self):
        self.calls.append("connect")
        if self.fail == "connect":
            raise RuntimeError("private connect detail")
        return self.connection


class Reader:
    def __init__(self, revisions=(), fail=False):
        self.revisions = revisions
        self.fail = fail
        self.calls = 0

    def current_revision(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("private reader detail")
        return self.revisions


def checks_module():
    from importlib import import_module
    return import_module("orchestrator.operational.readiness_checks")


def test_connectivity_requires_transactional_read_rollback_and_close() -> None:
    probe = ConnectionProbe()
    result = checks_module().database_connectivity_check(probe, NOW)
    assert result.status is ReadinessCheckStatus.PASS
    assert result.evaluated_at == NOW
    assert probe.calls == ["connect", "begin", "select", "rollback", "close"]


def test_tcp_only_probe_is_not_accepted_as_database_connectivity() -> None:
    class TcpOnly:
        def is_open(self):
            return True

    result = checks_module().database_connectivity_check(TcpOnly(), NOW)
    assert result.status is ReadinessCheckStatus.FAIL
    assert result.failure_code is ReadinessFailureCode.DATABASE_UNREACHABLE


@pytest.mark.parametrize("failure", ("connect", "begin", "select", "rollback", "close"))
def test_connectivity_failures_are_sanitized_and_connection_is_closed(failure: str) -> None:
    probe = ConnectionProbe(fail=failure) if failure == "connect" else ConnectionProbe()
    if failure == "connect":
        probe.fail = "connect"
    else:
        probe.connection.fail = failure
    result = checks_module().database_connectivity_check(probe, NOW)
    assert result.status is ReadinessCheckStatus.FAIL
    assert result.failure_code is ReadinessFailureCode.DATABASE_UNREACHABLE
    assert "private" not in repr(result)
    if failure != "connect":
        assert probe.calls[-1] == "close"


def test_connectivity_rejects_non_successful_read_result() -> None:
    probe = ConnectionProbe(result=0)
    result = checks_module().database_connectivity_check(probe, NOW)
    assert result.status is ReadinessCheckStatus.FAIL
    assert result.failure_code is ReadinessFailureCode.DATABASE_UNREACHABLE
    assert probe.calls == ["connect", "begin", "select", "rollback", "close"]


def test_schema_check_accepts_only_one_exact_current_revision() -> None:
    reader = Reader(("revision-1",))
    result = checks_module().database_schema_check(
        reader, "revision-1", SchemaCompatibilityPolicy.EXACT_REVISION, NOW,
    )
    assert result.status is ReadinessCheckStatus.PASS
    assert reader.calls == 1


@pytest.mark.parametrize("revisions", ((), ("wrong",), ("revision-1", "revision-2")))
def test_schema_check_distinguishes_all_incompatible_revision_shapes(revisions) -> None:
    result = checks_module().database_schema_check(
        Reader(revisions), "revision-1", SchemaCompatibilityPolicy.EXACT_REVISION, NOW,
    )
    assert result.status is ReadinessCheckStatus.FAIL
    assert result.failure_code is ReadinessFailureCode.SCHEMA_INCOMPATIBLE


def test_schema_reader_failure_is_sanitized_without_migration_attempt() -> None:
    reader = Reader(fail=True)
    result = checks_module().database_schema_check(
        reader, "revision-1", SchemaCompatibilityPolicy.EXACT_REVISION, NOW,
    )
    assert result.status is ReadinessCheckStatus.FAIL
    assert result.failure_code is ReadinessFailureCode.SCHEMA_INCOMPATIBLE
    assert "private reader detail" not in repr(result)
    assert reader.calls == 1


@pytest.mark.parametrize(
    ("outcome", "status"),
    ((ProbeOutcome.PASS, ReadinessCheckStatus.PASS),
     (ProbeOutcome.FAIL, ReadinessCheckStatus.FAIL),
     (ProbeOutcome.ERROR, ReadinessCheckStatus.FAIL),
     (ProbeOutcome.TIMEOUT, ReadinessCheckStatus.FAIL)),
)
def test_persistence_integrity_maps_rollback_probe_outcome(outcome, status) -> None:
    calls = []

    class IntegrityProbe:
        def run(self, *, worker_id, provider_reference):
            calls.append((worker_id, provider_reference))
            return SimpleNamespace(outcome=outcome)

    result = checks_module().persistence_integrity_check(
        IntegrityProbe(), WORKER_ID, "postgresql", NOW,
    )
    assert result.status is status
    if status is ReadinessCheckStatus.FAIL:
        assert result.failure_code is ReadinessFailureCode.PERSISTENCE_INTEGRITY_FAILED
    assert calls == [(WORKER_ID, "postgresql")]


def test_persistence_integrity_sanitizes_probe_exception() -> None:
    class FailedRollbackProbe:
        def run(self, **_kwargs):
            raise RuntimeError("database password leaked")

    result = checks_module().persistence_integrity_check(
        FailedRollbackProbe(), WORKER_ID, "postgresql", NOW,
    )
    assert result.status is ReadinessCheckStatus.FAIL
    assert result.failure_code is ReadinessFailureCode.PERSISTENCE_INTEGRITY_FAILED
    assert "database password leaked" not in repr(result)
