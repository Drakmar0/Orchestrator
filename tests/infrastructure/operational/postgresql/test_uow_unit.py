"""Session-double tests for the Task 6 operational unit of work and factory.

RED scope: the ``uow`` module does not exist yet. Every helper resolves
``SqlAlchemyOperationalUnitOfWork`` and
``SqlAlchemyOperationalUnitOfWorkFactory`` lazily inside the tests, so
collection stays green and each test fails on the missing functionality
instead of an import error. The contract pinned here: one fresh unit of work
per factory call, exactly one lazily created ``Session`` per ``__enter__``,
five repository adapters sharing exactly that session, no public session or
connection surface, explicit single-shot commit/rollback, rollback-and-close
on bare exit and on exception, sanitized ``OperationalPersistenceError`` on
commit failure, distinct sessions across factory invocations, append and
mutable updates sharing one transaction without repository auto-commit, and a
factory that never resolves secrets, builds engines, connects early, or
migrates.
"""

from __future__ import annotations

import ast
import inspect
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from uuid import UUID

import pytest

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.ports.persistence import OperationalPersistenceError


NOW = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000951")
AUDIT_ID = UUID("00000000-0000-0000-0000-000000000952")
SYSTEM_IDENTITY_ID = UUID("00000000-0000-0000-0000-000000000953")
REPORT_ID = UUID("00000000-0000-0000-0000-000000000954")
DECISION_ID = UUID("00000000-0000-0000-0000-000000000955")
TRANSITION_ID = UUID("00000000-0000-0000-0000-000000000956")
CORRELATION_ID = UUID("00000000-0000-0000-0000-000000000957")
CAUSATION_ID = UUID("00000000-0000-0000-0000-000000000958")
CAPABILITY_ID = "runtime.python"
PROVIDER = "sha256:" + "a" * 64
FINGERPRINT = "sha256:" + "b" * 64
DIGEST = "sha256:" + "c" * 64
DRIVER_TEXT = (
    "postgresql://orchestrator:task12-secret@db.example/orchestrator "
    "SELECT password FROM bootstrap"
)

REPOSITORIES = (
    "capabilities",
    "qualifications",
    "readiness",
    "ready_gate",
    "audit",
)

FORBIDDEN_INFRASTRUCTURE_TOKENS = (
    "create_all",
    "drop_all",
    "command.upgrade",
    "create_engine",
    "SecretResolver",
    "WorkerRegistry",
    "postgresql+psycopg://",
    "psycopg.connect",
    "datetime.now",
    "utcnow",
    "CURRENT_TIMESTAMP",
)

# Direct imports the two adapter modules must never declare: the driver, the
# migration tool, secret resolution, the worker registry and the runtime
# bootstrap are all wired outside this operational boundary.
FORBIDDEN_IMPORT_PATHS = (
    "psycopg",
    "alembic",
    "orchestrator.operational.ports.secrets",
    "orchestrator.workers.registry",
    "orchestrator.runtime.bootstrap",
)

REPOSITORY_TRANSACTION_TOKENS = (
    "commit(",
    "rollback(",
    "close(",
    "flush(",
    "begin(",
)

FORBIDDEN_ERROR_TOKENS = (
    "SELECT",
    "password",
    "postgresql",
    "psycopg",
    "db.example",
    "task12-secret",
    "orchestrator@",
    "FROM bootstrap",
)

FORBIDDEN_SOURCE_TOKENS = (
    "create_engine",
    "create_all",
    "drop_all",
    "command.upgrade",
    "alembic",
    "SecretResolver",
    "WorkerRegistry",
    "psycopg",
    "datetime.now",
    "utcnow",
    "CURRENT_TIMESTAMP",
)

PROVENANCE = (ProvenanceEntry(key="source", value="uow-test"),)


class FakeExecuteResult:
    """Minimal ``Result`` double exposing only the affected-row count."""

    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class RecordingSession:
    """Minimal ``Session`` double that records unit-of-work transaction calls."""

    def __init__(self, *, commit_failure: Exception | None = None) -> None:
        self.commit_failure = commit_failure
        self.statements: list[object] = []
        self.scalar_statements: list[object] = []
        self.added: list[object] = []
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0

    def scalar(self, statement: object) -> None:
        """Every existence read observes no persisted row yet."""
        self.scalar_statements.append(statement)
        return None

    def execute(self, statement: object) -> FakeExecuteResult:
        self.statements.append(statement)
        return FakeExecuteResult(1)

    def add(self, instance: object) -> None:
        self.added.append(instance)

    def commit(self) -> None:
        self.commits += 1
        if self.commit_failure is not None:
            raise self.commit_failure

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closes += 1


class RecordingSessionFactory:
    """Duck-typed ``sessionmaker`` that records every session it hands out."""

    def __init__(self, prepared: tuple[RecordingSession, ...] = ()) -> None:
        self._prepared = list(prepared)
        self.created: list[RecordingSession] = []

    def __call__(self) -> RecordingSession:
        session = self._prepared.pop(0) if self._prepared else RecordingSession()
        self.created.append(session)
        return session


def session_factory(session: RecordingSession) -> RecordingSessionFactory:
    """One prepared session, like a real ``sessionmaker`` bound to one engine."""
    return RecordingSessionFactory((session,))


def uow_module() -> ModuleType:
    """Resolve the RED module lazily so a missing file never breaks collection."""
    from orchestrator.infrastructure.operational.postgresql import uow

    return uow


def repositories_module() -> ModuleType:
    """Resolve the adapter module for structural source guards."""
    from orchestrator.infrastructure.operational.postgresql import repositories

    return repositories


def unit_of_work(factory: object) -> object:
    """Build the unit of work over a duck-typed session factory."""
    return uow_module().SqlAlchemyOperationalUnitOfWork(factory)  # type: ignore[attr-defined]


def unit_of_work_factory(factory: object) -> object:
    """Build the committed unit-of-work factory over a session factory."""
    return uow_module().SqlAlchemyOperationalUnitOfWorkFactory(factory)  # type: ignore[attr-defined]


def evidence(source: str) -> EvidenceEntry:
    return EvidenceEntry(
        source=source,
        key="k",
        normalized_value="v",  # type: ignore[arg-type]
        output_digest=DIGEST,
        diagnostic_excerpt=None,
        observed_at=NOW,
        provenance=PROVENANCE,
    )


def capability_record(*, revision: int = 1) -> CapabilityRecord:
    return CapabilityRecord(
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        status=CapabilityRecordStatus.OBSERVED,
        provider_reference=PROVIDER,
        provider_fingerprint=FINGERPRINT,
        observed_at=NOW,
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=None,
        worker_fingerprint=FINGERPRINT,
        evidence=(evidence("uow-test"),),
        failure_code=None,
        revision=revision,
        provenance=PROVENANCE,
    )


def audit_record() -> OperationalAuditRecord:
    """Build one canonical READY_GATE_GRANTED audit fact (closed contract)."""
    return OperationalAuditRecord(
        audit_id=AUDIT_ID,
        event_type=OperationalAuditEventType.READY_GATE_GRANTED,
        code=OperationalAuditCode.GATE_GRANTED,
        occurred_at=NOW,
        system_identity_id=SYSTEM_IDENTITY_ID,
        worker_id=WORKER_ID,
        report_id=REPORT_ID,
        decision_id=DECISION_ID,
        transition_id=TRANSITION_ID,
        capability_id=None,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
        evidence_reference=PROVIDER,
        provenance=PROVENANCE,
    )


def test_factory_returns_a_fresh_unit_of_work_and_creates_no_session_early() -> None:
    factory = RecordingSessionFactory()
    make_unit_of_work = unit_of_work_factory(factory)

    assert factory.created == []  # construction never touches the session factory

    first = make_unit_of_work()
    second = make_unit_of_work()

    assert first is not second
    assert factory.created == []  # still no session before any __enter__


def test_enter_creates_exactly_one_session_and_returns_self() -> None:
    session = RecordingSession()
    factory = session_factory(session)
    unit = unit_of_work(factory)

    entered = unit.__enter__()

    try:
        assert entered is unit
        assert factory.created == [session]
    finally:
        unit.__exit__(None, None, None)

    assert session.closes == 1


def test_repositories_are_built_after_enter_and_share_exactly_that_session() -> None:
    session = RecordingSession()
    unit = unit_of_work(session_factory(session))

    assert all(not hasattr(unit, name) for name in REPOSITORIES)

    with unit as uow:
        adapters = tuple(getattr(uow, name) for name in REPOSITORIES)
        assert all(adapter is not None for adapter in adapters)
        assert len({id(adapter) for adapter in adapters}) == len(REPOSITORIES)
        assert all(adapter._session is session for adapter in adapters)


def test_unit_of_work_exposes_no_public_session_or_connection() -> None:
    with unit_of_work(session_factory(RecordingSession())) as uow:
        leaked = [
            name
            for name in dir(uow)
            if not name.startswith("_")
            and (
                "session" in name.lower()
                or "connection" in name.lower()
                or "engine" in name.lower()
            )
        ]

        assert leaked == []


def test_commit_commits_the_session_exactly_once() -> None:
    session = RecordingSession()
    with unit_of_work(session_factory(session)) as uow:
        uow.commit()
        assert session.commits == 1

    assert session.commits == 1
    assert session.rollbacks == 0
    assert session.closes == 1


def test_exit_without_commit_rolls_back_and_closes_exactly_once() -> None:
    session = RecordingSession()
    with unit_of_work(session_factory(session)):
        pass

    assert session.commits == 0
    assert session.rollbacks == 1
    assert session.closes == 1


def test_exit_with_exception_rolls_back_closes_and_propagates() -> None:
    session = RecordingSession()
    with pytest.raises(RuntimeError, match="domain failure"):
        with unit_of_work(session_factory(session)):
            raise RuntimeError("domain failure")

    assert session.commits == 0
    assert session.rollbacks == 1
    assert session.closes == 1


def test_explicit_rollback_rolls_back_exactly_once() -> None:
    session = RecordingSession()
    with unit_of_work(session_factory(session)) as uow:
        uow.rollback()
        assert session.rollbacks == 1
        assert session.commits == 0

    # A second rollback is never issued automatically during context exit.
    assert session.rollbacks == 1
    assert session.commits == 0
    assert session.closes == 1


def test_commit_failure_rolls_back_closes_and_raises_sanitized_error() -> None:
    session = RecordingSession(commit_failure=RuntimeError(DRIVER_TEXT))
    with pytest.raises(OperationalPersistenceError) as captured:
        with unit_of_work(session_factory(session)) as uow:
            uow.commit()

    assert session.commits == 1  # the attempt reached the session exactly once
    assert session.rollbacks == 1
    assert session.closes == 1
    message = str(captured.value)
    assert message
    assert all(token not in message for token in FORBIDDEN_ERROR_TOKENS)
    assert captured.value.__cause__ is None
    assert captured.value.__suppress_context__ is True


@pytest.mark.parametrize("explicit", (False, True))
def test_rollback_failure_is_sanitized_and_still_closes_once(explicit: bool) -> None:
    class FailingRollbackSession(RecordingSession):
        def rollback(self) -> None:
            super().rollback()
            raise RuntimeError(DRIVER_TEXT)

    session = FailingRollbackSession()
    with pytest.raises(OperationalPersistenceError) as captured:
        with unit_of_work(session_factory(session)) as uow:
            if explicit:
                uow.rollback()

    assert str(captured.value) == "operational transaction rollback failed"
    assert DRIVER_TEXT not in str(captured.value)
    assert captured.value.__cause__ is None
    assert captured.value.__suppress_context__ is True
    assert session.rollbacks == 1
    assert session.commits == 0
    assert session.closes == 1


def test_commit_failure_remains_primary_if_rollback_also_fails() -> None:
    class FailingSession(RecordingSession):
        def rollback(self) -> None:
            super().rollback()
            raise RuntimeError(DRIVER_TEXT)

    session = FailingSession(commit_failure=RuntimeError(DRIVER_TEXT))
    with pytest.raises(OperationalPersistenceError) as captured:
        with unit_of_work(session_factory(session)) as uow:
            uow.commit()

    assert str(captured.value) == "operational transaction commit failed"
    assert captured.value.__cause__ is None
    assert captured.value.__suppress_context__ is True
    assert session.commits == 1
    assert session.rollbacks == 1
    assert session.closes == 1


def test_body_exception_remains_primary_if_cleanup_fails() -> None:
    class FailingCleanupSession(RecordingSession):
        def rollback(self) -> None:
            super().rollback()
            raise RuntimeError(DRIVER_TEXT)

        def close(self) -> None:
            super().close()
            raise RuntimeError(DRIVER_TEXT)

    session = FailingCleanupSession()
    with pytest.raises(ValueError, match="domain failure"):
        with unit_of_work(session_factory(session)):
            raise ValueError("domain failure")

    assert session.rollbacks == 1
    assert session.closes == 1


def test_close_failure_is_sanitized_after_successful_rollback() -> None:
    class FailingCloseSession(RecordingSession):
        def close(self) -> None:
            super().close()
            raise RuntimeError(DRIVER_TEXT)

    session = FailingCloseSession()
    with pytest.raises(OperationalPersistenceError) as captured:
        with unit_of_work(session_factory(session)):
            pass

    assert str(captured.value) == "operational transaction close failed"
    assert captured.value.__cause__ is None
    assert captured.value.__suppress_context__ is True
    assert session.rollbacks == 1
    assert session.closes == 1


def test_each_factory_invocation_uses_a_distinct_session() -> None:
    factory = RecordingSessionFactory((RecordingSession(), RecordingSession()))
    make_unit_of_work = unit_of_work_factory(factory)

    with make_unit_of_work():
        pass
    with make_unit_of_work():
        pass

    assert len(factory.created) == 2
    first, second = factory.created
    assert first is not second
    assert first.closes == 1
    assert second.closes == 1


def test_operational_uow_is_the_only_transaction_owner_without_infrastructure_leakage(
) -> None:
    """Structural ownership check without relying on text search alone.

    No operational repository adapter may declare commit/rollback/begin,
    close or flush: transaction control is not part of any repository
    surface. The successful commit, the explicit rollback, the rollback on
    uncommitted exit, the rollback on exception and the single-rollback
    guarantees are demonstrated separately by the Task 6 tests; this test
    only inspects the five adapters and never drives the transaction.
    """
    session = RecordingSession()
    with unit_of_work(session_factory(session)) as uow:
        for name in REPOSITORIES:
            adapter = getattr(uow, name)
            forbidden = {"commit", "rollback", "begin", "close", "flush"}
            declared = {name for name, _ in inspect.getmembers(adapter, callable)}
            assert declared.isdisjoint(forbidden), (name, sorted(declared & forbidden))

        # Inspecting the adapters never confirms or rolls back the session.
        assert session.commits == 0
        assert session.rollbacks == 0


def test_repositories_and_uow_source_never_migrate_resolve_secrets_or_read_clocks(
) -> None:
    repositories_source = Path(
        repositories_module().__file__,
    ).read_text(encoding="utf-8")
    uow_source = Path(uow_module().__file__).read_text(encoding="utf-8")
    sources = {"repositories.py": repositories_source, "uow.py": uow_source}

    for token in FORBIDDEN_INFRASTRUCTURE_TOKENS:
        for name, source in sources.items():
            assert token not in source, (name, token)

    # Structured inspection: neither module declares a forbidden import
    # (driver, migration tool, secret resolution, worker registry, runtime
    # bootstrap) nor an implicit clock call, regardless of comments or
    # documentation formatting.
    for name, source in sources.items():
        module = ast.parse(source, filename=name)
        imported = [
            import_path
            for node in ast.walk(module)
            if isinstance(node, ast.Import | ast.ImportFrom)
            for import_path in (
                [alias.name for alias in node.names]
                + ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            )
        ]
        leaked = sorted(
            {
                import_path
                for import_path in imported
                for forbidden in FORBIDDEN_IMPORT_PATHS
                if import_path == forbidden
                or import_path.startswith(f"{forbidden}.")
            }
        )
        assert leaked == [], (name, leaked)
        clock_calls = [
            ast.unparse(call.func)
            for call in ast.walk(module)
            if isinstance(call, ast.Call)
            and ast.unparse(call.func) in {"datetime.now", "datetime.utcnow"}
        ]
        assert clock_calls == [], (name, clock_calls)

    # The repositories never control the transaction; only the unit of work
    # is allowed to call commit/rollback/close on the shared session.
    for token in REPOSITORY_TRANSACTION_TOKENS:
        assert token not in repositories_source, token


def test_append_and_mutable_update_share_one_transaction_without_auto_commit() -> None:
    session = RecordingSession()
    record = capability_record()

    with unit_of_work(session_factory(session)) as uow:
        stored = uow.capabilities.add(record)
        assert stored == record

        updated = uow.capabilities.put(record, expected_revision=1)
        assert updated.revision == 2

        uow.audit.append(audit_record())

        assert session.commits == 0
        assert session.rollbacks == 0
        assert uow.capabilities._session is session
        assert uow.audit._session is session

    assert len(session.added) == 1  # the capability row
    assert len(session.statements) == 2  # revision update plus audit insert
    assert sum(statement.is_update for statement in session.statements) == 1
    assert sum(statement.is_insert for statement in session.statements) == 1
    assert session.scalar_statements == []  # the insert is conflict-safe
    assert session.commits == 0  # repositories never auto-commit
    assert session.rollbacks == 1
    assert session.closes == 1


def test_uow_module_never_touches_secrets_engines_or_migrations() -> None:
    source = Path(uow_module().__file__).read_text(encoding="utf-8")

    assert all(token not in source for token in FORBIDDEN_SOURCE_TOKENS)
