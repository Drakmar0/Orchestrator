"""Session-double tests for the Task 12 operational adapter boundary.

Task 1 scope: the shared sanitized adapter helpers and
``SqlCapabilityRepository`` for ``get``, ``require``, ``require_for_update``,
``list_current``, ``add``, ``put`` and ``add_assessment``. Task 2 scope: the
``SqlQualificationRepository`` claim, ownership, append-only result and
assessment, and completion contract. Task 3 scope: the ``SqlReadinessRepository``
claim, ownership, explicit report/check associations, completion, and
deterministic report reads contract. Doubles verify mapper selection,
predicates, canonical ordering, requested row locks, claim lease boundaries,
deterministic affected-row handling, exact revision progression, canonical
append-only equivalence/divergence, sanitization and transaction ownership;
real PostgreSQL locking and contention belong to the Task 13 gate.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import get_type_hints
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.infrastructure.operational.postgresql import repositories
from orchestrator.infrastructure.operational.postgresql.mappers import (
    CapabilityAssessmentMapper,
    CapabilityRecordMapper,
    OperationalReadinessReportMapper,
    ProbeResultMapper,
    QualificationRunMapper,
    ReadinessCheckMapper,
    ReadinessEvaluationRecordMapper,
    ReadyGateDecisionMapper,
    ReadyTransitionRecordMapper,
    OperationalAuditMapper,
)
from orchestrator.infrastructure.operational.postgresql.models import (
    CapabilityAssessmentRow,
    CapabilityRecordRow,
    OperationalReadinessReportRow,
    QualificationRunRow,
    ReadinessCheckRow,
    ReadinessClaimLockRow,
    ReadinessEvaluationRecordRow,
    ReadyGateDecisionRow,
    ReadyTransitionRecordRow,
    OperationalAuditRecordRow,
)
from orchestrator.infrastructure.operational.postgresql.repositories import (
    SqlCapabilityRepository,
    SqlQualificationRepository,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import EvidenceEntry, RequirementLevel
from orchestrator.operational.contracts.qualification import (
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
    QualificationRun,
    QualificationRunStatus,
)
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    OperationalReadinessReport,
    OperationalReadinessStatus,
    ReadinessCheck,
    ReadinessCheckStatus,
    ReadinessEvaluationFailureCode,
    ReadinessEvaluationRecord,
    ReadinessEvaluationStatus,
    ReadinessFailureCode,
)
from orchestrator.contracts.system import SystemState
from orchestrator.operational.contracts.ready_gate import (
    GateDenialCode,
    ReadyGateDecision,
    ReadyGateOutcome,
    ReadyTransitionRecord,
    ReadyTransitionStatus,
)
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.ports.persistence import (
    AppendOnlyConflictError,
    CapabilityKey,
    CapabilityRepository,
    ClaimUnavailableError,
    OperationalAuditRepository,
    OperationalPersistenceError,
    OptimisticConcurrencyError,
    QualificationRepository,
    ReadinessRepository,
    ReadyGateRepository,
)


NOW = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000901")
OTHER_WORKER_ID = UUID("00000000-0000-0000-0000-000000000902")
RUN_ID = UUID("00000000-0000-0000-0000-000000000903")
ASSESSMENT_ID = UUID("00000000-0000-0000-0000-000000000904")
PROBE_RESULT_ID_A = UUID("00000000-0000-0000-0000-000000000905")
PROBE_RESULT_ID_B = UUID("00000000-0000-0000-0000-000000000906")
CAPABILITY_ID_A = "runtime.python"
CAPABILITY_ID_B = "vcs.git"
PROVIDER_A = "sha256:" + "a" * 64
PROVIDER_B = "sha256:" + "b" * 64
FINGERPRINT = "sha256:" + "c" * 64
DIGEST = "sha256:" + "d" * 64
DRIVER_TEXT = (
    "postgresql://orchestrator:task12-secret@db.example/orchestrator "
    "SELECT password FROM bootstrap"
)

PUBLIC_METHODS = (
    "get",
    "require",
    "require_for_update",
    "list_current",
    "add",
    "put",
    "add_assessment",
)

FORBIDDEN_SOURCE_TOKENS = (
    "commit(",
    "rollback(",
    "flush(",
    "begin(",
    "create_all",
    "drop_all",
    "command.upgrade",
    "alembic",
    "create_engine",
    "SecretResolver",
    "psycopg",
    "datetime.now",
    "utcnow",
    "CURRENT_TIMESTAMP",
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

PROVENANCE = (
    ProvenanceEntry(key="zeta", value=1),
    ProvenanceEntry(key="alpha", value="two"),
)


def evidence(source: str, normalized_value: object) -> EvidenceEntry:
    return EvidenceEntry(
        source=source,
        key="k",
        normalized_value=normalized_value,  # type: ignore[arg-type]
        output_digest=DIGEST,
        diagnostic_excerpt=None,
        observed_at=NOW,
        provenance=PROVENANCE,
    )


EVIDENCE_Z = evidence("zulu", 1)
EVIDENCE_A = evidence("alpha", "v")


def capability_record(
    capability_id: str,
    provider_reference: str,
    *,
    revision: int,
) -> CapabilityRecord:
    return CapabilityRecord(
        capability_id=capability_id,
        worker_id=WORKER_ID,
        status=CapabilityRecordStatus.OBSERVED,
        provider_reference=provider_reference,
        provider_fingerprint=FINGERPRINT,
        observed_at=NOW,
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=None,
        worker_fingerprint=FINGERPRINT,
        evidence=(EVIDENCE_Z, EVIDENCE_A),
        failure_code=None,
        revision=revision,
        provenance=PROVENANCE,
    )


RECORD_A = capability_record(CAPABILITY_ID_A, PROVIDER_A, revision=3)
RECORD_B = capability_record(CAPABILITY_ID_B, PROVIDER_B, revision=1)
KEY_A = CapabilityKey(WORKER_ID, CAPABILITY_ID_A, PROVIDER_A)
ROW_A = CapabilityRecordMapper.to_row(RECORD_A)
ROW_B = CapabilityRecordMapper.to_row(RECORD_B)


def assessment(*, profile_version: str = "1") -> CapabilityAssessment:
    return CapabilityAssessment(
        assessment_id=ASSESSMENT_ID,
        qualification_run_id=RUN_ID,
        capability_id=CAPABILITY_ID_A,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER_A,
        profile_version=profile_version,
        previous_status=CapabilityRecordStatus.OBSERVED,
        resulting_status=CapabilityRecordStatus.QUALIFIED,
        assessed_at=NOW,
        valid_until=NOW + timedelta(days=1),
        probe_result_ids=(PROBE_RESULT_ID_B, PROBE_RESULT_ID_A),
        failure_code=None,
        evidence=(EVIDENCE_Z, EVIDENCE_A),
        provenance=PROVENANCE,
    )


ASSESSMENT = assessment()


class FakeResult:
    """Cursor double exposing only the affected-row count."""

    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class FakeScalarResult:
    """Scalar result double exposing the canonical ``.all()`` materialization."""

    def __init__(self, rows: tuple[object, ...]) -> None:
        self._rows = rows
        self.all_calls = 0

    def all(self) -> list[object]:
        self.all_calls += 1
        return list(self._rows)


class RecordingSession:
    """Minimal ``Session`` double that records statements, writes and calls."""

    def __init__(
        self,
        *,
        scalar_results: tuple[object | None, ...] = (),
        scalars_results: tuple[object, ...] = (),
        rowcount: int = 1,
        rowcounts: tuple[int, ...] = (),
        failure: Exception | None = None,
        failure_methods: tuple[str, ...] = (
            "scalar",
            "scalars",
            "execute",
            "add",
            "delete",
        ),
    ) -> None:
        self.scalar_results = list(scalar_results)
        self.scalars_results = scalars_results
        self.rowcount = rowcount
        self.rowcounts = list(rowcounts)
        self.failure = failure
        self.failure_methods = failure_methods
        self.statements: list[object] = []
        self.scalar_statements: list[object] = []
        self.scalars_statements: list[object] = []
        self.added: list[object] = []
        self.inserted: list[object] = []
        self.deleted: list[object] = []
        self.commits = 0
        self.rollbacks = 0
        self.flushes = 0

    def _record(self, method: str, statement: object) -> None:
        self.statements.append(statement)
        if self.failure is not None and method in self.failure_methods:
            raise self.failure

    def scalar(self, statement: object) -> object | None:
        self.scalar_statements.append(statement)
        self._record("scalar", statement)
        return self.scalar_results.pop(0) if self.scalar_results else None

    def scalars(self, statement: object) -> FakeScalarResult:
        self.scalars_statements.append(statement)
        self._record("scalars", statement)
        return FakeScalarResult(self.scalars_results)

    def execute(self, statement: object) -> FakeResult:
        if getattr(statement, "is_insert", False):
            self.inserted.append(statement)
        self._record("execute", statement)
        rowcount = self.rowcounts.pop(0) if self.rowcounts else self.rowcount
        return FakeResult(rowcount)

    def add(self, instance: object) -> None:
        if self.failure is not None and "add" in self.failure_methods:
            raise self.failure
        self.added.append(instance)

    def delete(self, instance: object) -> None:
        if self.failure is not None and "delete" in self.failure_methods:
            raise self.failure
        self.deleted.append(instance)

    def flush(self) -> None:
        self.flushes += 1

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


def repository_for(session: RecordingSession) -> SqlCapabilityRepository:
    """Build the adapter over a duck-typed session double."""
    return SqlCapabilityRepository(session)  # type: ignore[arg-type]


def statement_kinds(session: RecordingSession) -> list[str]:
    return [
        str(getattr(statement, "__visit_name__", type(statement).__name__))
        for statement in session.statements
    ]


def where_values(statement: object) -> dict[str, object]:
    return {
        criterion.left.name: criterion.right.value
        for criterion in statement._where_criteria  # type: ignore[attr-defined]
    }


def update_values(statement: object) -> dict[str, object]:
    return {
        column.name: parameter.value
        for column, parameter in statement._values.items()  # type: ignore[attr-defined]
    }


def row_values(instance: object) -> dict[str, object]:
    return {
        column.name: getattr(instance, column.name)
        for column in instance.__table__.columns  # type: ignore[attr-defined]
    }


def assert_error_is_sanitized(error: BaseException) -> None:
    """The public error carries one stable message and no leaked context."""
    message = str(error)
    assert all(token not in message for token in FORBIDDEN_ERROR_TOKENS), message
    assert error.__cause__ is None
    assert error.__suppress_context__ is True


def patch_mapper(
    monkeypatch: pytest.MonkeyPatch,
    mapper: object,
    name: str,
    seen: list[object],
) -> None:
    """Record explicit mapper calls without replacing mapper behavior."""
    original = getattr(mapper, name)

    def spy(*args: object, **kwargs: object) -> object:
        seen.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(mapper, name, staticmethod(spy))


CAPABILITY_KEY_CRITERIA = {
    "worker_id": WORKER_ID,
    "capability_id": CAPABILITY_ID_A,
    "provider_reference": PROVIDER_A,
}


def test_capability_get_returns_a_domain_contract() -> None:
    session = RecordingSession(scalar_results=(ROW_A,))
    record = repository_for(session).get(KEY_A)
    assert record == RECORD_A
    assert isinstance(record, CapabilityRecord)
    assert not isinstance(record, CapabilityRecordRow)
    assert isinstance(record.evidence, tuple)
    assert statement_kinds(session) == ["select"]


def test_capability_get_pins_the_exact_composite_key() -> None:
    session = RecordingSession(scalar_results=(ROW_A,))
    repository_for(session).get(KEY_A)
    assert where_values(session.scalar_statements[0]) == CAPABILITY_KEY_CRITERIA


def test_capability_get_returns_none_when_the_record_is_absent() -> None:
    session = RecordingSession(scalar_results=(None,))
    assert repository_for(session).get(KEY_A) is None
    assert statement_kinds(session) == ["select"]


def test_capability_require_maps_the_row_and_rejects_a_missing_record() -> None:
    session = RecordingSession(scalar_results=(ROW_A,))
    assert repository_for(session).require(KEY_A) == RECORD_A

    missing = RecordingSession(scalar_results=(None,))
    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(missing).require(KEY_A)
    assert not isinstance(captured.value, OptimisticConcurrencyError)
    assert not isinstance(captured.value, AppendOnlyConflictError)
    assert str(captured.value) == "capability record not found"
    assert str(WORKER_ID) not in str(captured.value)
    assert PROVIDER_A not in str(captured.value)
    assert statement_kinds(missing) == ["select"]


def test_capability_require_never_requests_a_row_lock() -> None:
    session = RecordingSession(scalar_results=(ROW_A,))
    repository_for(session).require(KEY_A)
    assert session.scalar_statements[0]._for_update_arg is None


def test_capability_require_for_update_requests_a_row_lock() -> None:
    session = RecordingSession(scalar_results=(ROW_A,))
    assert repository_for(session).require_for_update(KEY_A) == RECORD_A
    assert session.scalar_statements[0]._for_update_arg is not None
    assert where_values(session.scalar_statements[0]) == CAPABILITY_KEY_CRITERIA
    assert statement_kinds(session) == ["select"]


def test_capability_require_for_update_rejects_a_missing_record() -> None:
    session = RecordingSession(scalar_results=(None,))
    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).require_for_update(KEY_A)
    assert str(captured.value) == "capability record not found"
    assert session.scalar_statements[0]._for_update_arg is not None


def test_capability_list_current_maps_rows_in_canonical_order() -> None:
    session = RecordingSession(scalars_results=(ROW_B, ROW_A))
    records = repository_for(session).list_current(WORKER_ID)
    assert records == (RECORD_A, RECORD_B)
    assert all(isinstance(record, CapabilityRecord) for record in records)
    assert all(not isinstance(record, CapabilityRecordRow) for record in records)
    assert all(isinstance(record.evidence, tuple) for record in records)


def test_capability_list_current_orders_by_capability_id_then_provider_reference() -> None:
    session = RecordingSession(scalars_results=(ROW_B, ROW_A))
    repository_for(session).list_current(WORKER_ID)
    statement = session.scalars_statements[0]
    clauses = list(statement._order_by_clauses)
    assert [clause.element.name for clause in clauses] == [
        "capability_id",
        "provider_reference",
    ]
    assert [clause.modifier.__name__ for clause in clauses] == ["asc_op", "asc_op"]
    assert where_values(statement) == {"worker_id": WORKER_ID}


def test_capability_list_current_scopes_only_the_requested_worker() -> None:
    session = RecordingSession(scalars_results=())
    assert repository_for(session).list_current(OTHER_WORKER_ID) == ()
    assert where_values(session.scalars_statements[0]) == {
        "worker_id": OTHER_WORKER_ID,
    }
    assert statement_kinds(session) == ["select"]


def test_capability_list_current_materializes_rows_before_returning_them() -> None:
    row_a = CapabilityRecordMapper.to_row(RECORD_A)
    row_b = CapabilityRecordMapper.to_row(RECORD_B)
    session = RecordingSession(scalars_results=(row_a, row_b))
    records = repository_for(session).list_current(WORKER_ID)

    row_a.status = CapabilityRecordStatus.REVOKED
    row_a.evidence.clear()
    assert records[0] is not row_a
    assert records[0].status is CapabilityRecordStatus.OBSERVED
    assert records[0].evidence == RECORD_A.evidence
    assert isinstance(records[0].provenance, tuple)
    assert [record.capability_id for record in records] == [
        CAPABILITY_ID_A,
        CAPABILITY_ID_B,
    ]


def test_capability_get_maps_through_the_explicit_capability_mapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []
    patch_mapper(monkeypatch, CapabilityRecordMapper, "from_row", seen)
    session = RecordingSession(scalar_results=(ROW_A,))
    assert repository_for(session).get(KEY_A) == RECORD_A
    assert seen == [ROW_A]


def test_capability_list_current_maps_every_row_through_the_explicit_mapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []
    patch_mapper(monkeypatch, CapabilityRecordMapper, "from_row", seen)
    session = RecordingSession(scalars_results=(ROW_B, ROW_A))
    repository_for(session).list_current(WORKER_ID)
    assert seen == [ROW_B, ROW_A]


def test_capability_add_persists_the_mapped_row_and_returns_the_contract() -> None:
    session = RecordingSession()
    added = repository_for(session).add(RECORD_A)
    assert added == RECORD_A
    assert isinstance(added, CapabilityRecord)
    assert len(session.added) == 1
    assert isinstance(session.added[0], CapabilityRecordRow)
    assert row_values(session.added[0]) == row_values(
        CapabilityRecordMapper.to_row(RECORD_A),
    )
    assert statement_kinds(session) == []
    assert session.deleted == []


def test_capability_add_calls_the_explicit_capability_mapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []
    patch_mapper(monkeypatch, CapabilityRecordMapper, "to_row", seen)
    session = RecordingSession()
    repository_for(session).add(RECORD_A)
    assert seen == [RECORD_A]
    assert len(session.added) == 1


def test_capability_put_conditions_a_single_update_on_the_expected_revision() -> None:
    session = RecordingSession(rowcount=1)
    updated = repository_for(session).put(RECORD_A, expected_revision=3)

    assert statement_kinds(session) == ["update"]
    assert session.scalar_statements == []
    statement = session.statements[0]
    assert where_values(statement) == {**CAPABILITY_KEY_CRITERIA, "revision": 3}
    assert update_values(statement)["revision"] == 4
    assert updated.revision == 4
    assert updated == RECORD_A.model_copy(update={"revision": 4})


def test_capability_put_success_advances_revision_by_exactly_one() -> None:
    session = RecordingSession(rowcount=1)
    updated = repository_for(session).put(RECORD_A, expected_revision=7)

    statement = session.statements[0]
    assert where_values(statement)["revision"] == 7
    assert update_values(statement)["revision"] == 8
    assert updated.revision == 8
    assert updated.model_copy(update={"revision": RECORD_A.revision}) == RECORD_A
    assert len(session.statements) == 1


def test_capability_put_zero_rows_raises_without_retry_or_overwrite() -> None:
    session = RecordingSession(rowcount=0)
    with pytest.raises(OptimisticConcurrencyError) as captured:
        repository_for(session).put(RECORD_A, expected_revision=3)

    assert str(captured.value) == "capability revision changed"
    assert statement_kinds(session) == ["update"]
    assert len(session.statements) == 1
    assert session.scalar_statements == []
    assert session.added == []
    assert session.deleted == []
    assert session.commits == 0
    assert session.rollbacks == 0


def test_capability_put_rejects_more_than_one_affected_row() -> None:
    session = RecordingSession(rowcount=2)
    with pytest.raises(OptimisticConcurrencyError):
        repository_for(session).put(RECORD_A, expected_revision=3)
    assert len(session.statements) == 1
    assert session.added == []


def test_capability_put_calls_the_explicit_capability_mapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []
    patch_mapper(monkeypatch, CapabilityRecordMapper, "to_row", seen)
    session = RecordingSession(rowcount=1)
    repository_for(session).put(RECORD_A, expected_revision=3)
    assert seen == [RECORD_A]
    assert len(session.statements) == 1


def test_capability_writes_never_commit_rollback_or_flush() -> None:
    session = RecordingSession(scalar_results=(None,), rowcount=1)
    repository = repository_for(session)
    repository.add(RECORD_A)
    repository.put(RECORD_A, expected_revision=3)
    repository.add_assessment(ASSESSMENT)

    assert session.commits == 0
    assert session.rollbacks == 0
    assert session.flushes == 0
    assert session.added[0] is not RECORD_A
    for forbidden in ("commit", "rollback", "flush", "session", "connection"):
        assert not hasattr(repository, forbidden)


def test_capability_add_assessment_inserts_a_new_identity_once() -> None:
    session = RecordingSession()
    repository_for(session).add_assessment(ASSESSMENT)

    assert session.scalar_statements == []
    assert session.added == []
    assert len(session.inserted) == 1
    insert = session.inserted[0]
    assert insert.table.name == "capability_assessments"
    assert "ON CONFLICT DO NOTHING" in str(
        insert.compile(dialect=postgresql.dialect()),
    )
    assert statement_kinds(session) == ["insert"]
    assert session.deleted == []
    assert session.commits == 0


def test_capability_add_assessment_uses_conflict_safe_insert_before_read() -> None:
    session = RecordingSession()

    repository_for(session).add_assessment(ASSESSMENT)

    assert session.scalar_statements == []
    assert session.added == []
    assert len(session.inserted) == 1
    insert = session.inserted[0]
    assert insert.table.name == "capability_assessments"
    assert "ON CONFLICT DO NOTHING" in str(
        insert.compile(dialect=postgresql.dialect()),
    )
    assert session.commits == 0


def test_capability_add_assessment_identical_retry_is_an_idempotent_noop() -> None:
    existing = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    before = row_values(existing)
    session = RecordingSession(scalar_results=(existing,), rowcount=0)

    repository_for(session).add_assessment(ASSESSMENT)

    assert session.added == []
    assert session.deleted == []
    assert statement_kinds(session) == ["insert", "select"]
    assert len(session.inserted) == 1
    assert row_values(existing) == before
    assert session.commits == 0


def test_capability_add_assessment_canonically_equal_retry_is_an_idempotent_noop() -> None:
    existing = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    existing.evidence = list(reversed(existing.evidence))
    existing.provenance = list(reversed(existing.provenance))
    before = row_values(existing)
    session = RecordingSession(scalar_results=(existing,), rowcount=0)

    repository_for(session).add_assessment(ASSESSMENT)

    assert row_values(existing)["evidence"] == before["evidence"]
    assert session.added == []
    assert session.deleted == []


def test_capability_add_assessment_divergent_retry_raises_append_only_conflict() -> None:
    existing = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    before = row_values(existing)
    session = RecordingSession(scalar_results=(existing,), rowcount=0)

    with pytest.raises(AppendOnlyConflictError) as captured:
        repository_for(session).add_assessment(assessment(profile_version="2"))

    assert str(captured.value) == "capability assessment content conflict"
    assert session.added == []
    assert session.deleted == []
    assert statement_kinds(session) == ["insert", "select"]
    assert row_values(existing) == before
    assert session.commits == 0


def test_capability_add_assessment_never_mutates_the_persisted_row() -> None:
    existing = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    before = row_values(existing)

    identical = RecordingSession(scalar_results=(existing,), rowcount=0)
    repository_for(identical).add_assessment(ASSESSMENT)
    divergent = RecordingSession(scalar_results=(existing,), rowcount=0)
    with pytest.raises(AppendOnlyConflictError):
        repository_for(divergent).add_assessment(assessment(profile_version="2"))

    assert row_values(existing) == before
    assert existing not in identical.added
    assert existing not in divergent.added
    assert existing not in identical.deleted
    assert existing not in divergent.deleted


def test_capability_add_assessment_uses_the_explicit_mapper_for_a_new_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mapped: list[object] = []
    loaded: list[object] = []
    patch_mapper(monkeypatch, CapabilityAssessmentMapper, "to_row", mapped)
    patch_mapper(monkeypatch, CapabilityAssessmentMapper, "from_row", loaded)
    session = RecordingSession()

    repository_for(session).add_assessment(ASSESSMENT)

    assert mapped == [ASSESSMENT]
    assert loaded == []
    assert len(session.inserted) == 1
    assert session.scalar_statements == []


def test_capability_add_assessment_uses_the_explicit_mapper_for_an_existing_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    mapped: list[object] = []
    loaded: list[object] = []
    patch_mapper(monkeypatch, CapabilityAssessmentMapper, "to_row", mapped)
    patch_mapper(monkeypatch, CapabilityAssessmentMapper, "from_row", loaded)
    session = RecordingSession(scalar_results=(existing,), rowcount=0)

    repository_for(session).add_assessment(ASSESSMENT)

    assert loaded == [existing]
    assert mapped == [ASSESSMENT]
    assert session.added == []
    assert len(session.inserted) == 1


@pytest.mark.parametrize(
    "failure",
    (
        RuntimeError(DRIVER_TEXT),
        SQLAlchemyError(DRIVER_TEXT),
        OperationalError(
            DRIVER_TEXT,
            {"password": "task12-secret"},
            Exception(DRIVER_TEXT),
        ),
    ),
    ids=("runtime", "sqlalchemy", "driver"),
)
def test_capability_read_failures_are_sanitized(failure: Exception) -> None:
    session = RecordingSession(failure=failure)
    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).get(KEY_A)

    assert type(captured.value) is OperationalPersistenceError
    assert str(captured.value) == "capability record read failed"
    assert_error_is_sanitized(captured.value)


def test_capability_list_failures_are_sanitized() -> None:
    session = RecordingSession(failure=RuntimeError(DRIVER_TEXT))
    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).list_current(WORKER_ID)

    assert str(captured.value) == "capability records read failed"
    assert_error_is_sanitized(captured.value)


def test_capability_write_failures_are_sanitized() -> None:
    session = RecordingSession(rowcount=1, failure=RuntimeError(DRIVER_TEXT))
    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).put(RECORD_A, expected_revision=3)

    assert str(captured.value) == "capability record write failed"
    assert_error_is_sanitized(captured.value)


def test_capability_add_failures_are_sanitized() -> None:
    session = RecordingSession(
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("add",),
    )
    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).add(RECORD_A)

    assert str(captured.value) == "capability record write failed"
    assert_error_is_sanitized(captured.value)
    assert session.added == []


def test_capability_add_assessment_read_failures_are_sanitized() -> None:
    session = RecordingSession(
        rowcount=0,
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("scalar",),
    )
    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).add_assessment(ASSESSMENT)

    assert str(captured.value) == "capability assessment read failed"
    assert_error_is_sanitized(captured.value)


def test_capability_add_assessment_write_failures_are_sanitized() -> None:
    session = RecordingSession(
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("execute",),
    )
    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).add_assessment(ASSESSMENT)

    assert str(captured.value) == "capability assessment write failed"
    assert_error_is_sanitized(captured.value)
    assert session.added == []


def test_capability_read_mapping_failures_are_sanitized() -> None:
    malformed = CapabilityRecordMapper.to_row(RECORD_A)
    malformed.evidence = DRIVER_TEXT
    session = RecordingSession(scalar_results=(malformed,))

    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).get(KEY_A)

    assert str(captured.value) == "capability record mapping failed"
    assert_error_is_sanitized(captured.value)


def test_capability_list_mapping_failures_are_sanitized() -> None:
    malformed = CapabilityRecordMapper.to_row(RECORD_A)
    malformed.provenance = DRIVER_TEXT
    session = RecordingSession(scalars_results=(malformed,))

    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).list_current(WORKER_ID)

    assert str(captured.value) == "capability record mapping failed"
    assert_error_is_sanitized(captured.value)


def test_capability_write_mapping_failures_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_to_row(contract: object) -> object:
        raise ValueError(DRIVER_TEXT)

    monkeypatch.setattr(CapabilityRecordMapper, "to_row", staticmethod(failing_to_row))
    calls = (
        ("add", lambda session: repository_for(session).add(RECORD_A)),
        (
            "put",
            lambda session: repository_for(session).put(RECORD_A, expected_revision=3),
        ),
    )
    for name, call in calls:
        session = RecordingSession(rowcount=1)
        with pytest.raises(OperationalPersistenceError) as captured:
            call(session)

        assert str(captured.value) == "capability record mapping failed", name
        assert_error_is_sanitized(captured.value)
        assert session.statements == []
        assert session.added == []


def test_capability_assessment_mapping_failures_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_to_row(contract: object) -> object:
        raise ValueError(DRIVER_TEXT)

    monkeypatch.setattr(
        CapabilityAssessmentMapper,
        "to_row",
        staticmethod(failing_to_row),
    )
    session = RecordingSession(scalar_results=(None,))

    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).add_assessment(ASSESSMENT)

    assert str(captured.value) == "capability assessment mapping failed"
    assert_error_is_sanitized(captured.value)
    assert session.added == []


def test_capability_persisted_assessment_mapping_failures_are_sanitized() -> None:
    malformed = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    malformed.evidence = DRIVER_TEXT
    session = RecordingSession(scalar_results=(malformed,), rowcount=0)

    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).add_assessment(ASSESSMENT)

    assert str(captured.value) == "capability assessment mapping failed"
    assert_error_is_sanitized(captured.value)
    assert session.added == []


@pytest.mark.parametrize(
    "error_type",
    (OptimisticConcurrencyError, AppendOnlyConflictError, ClaimUnavailableError),
)
def test_capability_typed_persistence_errors_are_preserved(
    error_type: type[OperationalPersistenceError],
) -> None:
    failure = error_type("capability revision changed")
    session = RecordingSession(failure=failure)

    with pytest.raises(error_type) as captured:
        repository_for(session).get(KEY_A)

    assert captured.value is failure


def test_capability_repository_public_surface_matches_the_committed_port() -> None:
    public = {
        name for name in vars(SqlCapabilityRepository) if not name.startswith("_")
    }
    assert public == set(PUBLIC_METHODS)
    for name in PUBLIC_METHODS:
        assert inspect.signature(
            getattr(SqlCapabilityRepository, name),
        ) == inspect.signature(getattr(CapabilityRepository, name)), name


def test_capability_repository_returns_only_domain_contracts() -> None:
    forbidden = (
        "sqlalchemy",
        "Session",
        "Row",
        "Result",
        "Connection",
        "typing.Any",
        "<class 'object'>",
        "list[",
        "dict[",
    )
    for name in PUBLIC_METHODS:
        rendered = " ".join(
            str(value)
            for value in get_type_hints(getattr(SqlCapabilityRepository, name)).values()
        )
        assert all(token not in rendered for token in forbidden), (name, rendered)


def test_capability_repository_source_never_commits_resolves_secrets_or_migrates() -> None:
    source = Path(repositories.__file__).read_text(encoding="utf-8")
    for token in FORBIDDEN_SOURCE_TOKENS:
        assert token not in source, token


QUALIFICATION_PUBLIC_METHODS = (
    "claim",
    "require",
    "require_owned_live_run_for_update",
    "fail",
    "add_results",
    "add_assessment",
    "complete",
)

QUALIFICATION_FORBIDDEN_SOURCE_TOKENS = (
    "def renew",
    "def extend",
    "def heartbeat",
    "def reclaim",
    "def abandon",
    "def reconcile",
)

QUALIFICATION_KEY = CapabilityKey(WORKER_ID, CAPABILITY_ID_A, PROVIDER_A)
PROFILE_VERSION = "operational-profile-2026.09.20"
OTHER_PROFILE_VERSION = "operational-profile-2026.09.21"
CLAIM_RUN_ID = UUID("00000000-0000-0000-0000-000000000907")
SUPERSEDED_RUN_ID = UUID("00000000-0000-0000-0000-000000000908")
PROBE_RESULT_ID_C = UUID("00000000-0000-0000-0000-000000000909")
STARTED_AT = NOW
LEASE_EXPIRES_AT = NOW + timedelta(seconds=120)
CLAIM_UNAVAILABLE_MESSAGE = "qualification claim unavailable"


def qualification_run(
    *,
    run_id: UUID = RUN_ID,
    status: QualificationRunStatus = QualificationRunStatus.CLAIMED,
    profile_version: str = PROFILE_VERSION,
    started_at: datetime = STARTED_AT,
    completed_at: datetime | None = None,
    lease_expires_at: datetime = LEASE_EXPIRES_AT,
    probe_result_ids: tuple[UUID, ...] = (),
    failure_code: CapabilityFailureCode | None = None,
    revision: int = 1,
) -> QualificationRun:
    """Build the exact qualification lifecycle contract of these tests."""
    return QualificationRun(
        qualification_run_id=run_id,
        capability_id=CAPABILITY_ID_A,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER_A,
        profile_version=profile_version,
        status=status,
        started_at=started_at,
        completed_at=completed_at,
        lease_expires_at=lease_expires_at,
        probe_result_ids=probe_result_ids,
        failure_code=failure_code,
        revision=revision,
    )


def existing_claim(
    *,
    run_id: UUID = SUPERSEDED_RUN_ID,
    lease_expires_at: datetime,
) -> QualificationRun:
    """An active claim whose liveness is decided only by the incoming start."""
    return qualification_run(
        run_id=run_id,
        status=QualificationRunStatus.RUNNING,
        started_at=STARTED_AT - timedelta(seconds=300),
        lease_expires_at=lease_expires_at,
    )


def terminal_run(
    status: QualificationRunStatus = QualificationRunStatus.ABANDONED,
    *,
    run_id: UUID = RUN_ID,
    lease_expires_at: datetime = LEASE_EXPIRES_AT,
) -> QualificationRun:
    """A superseded or finished run: exactly the rows ownership must reject."""
    return qualification_run(
        run_id=run_id,
        status=status,
        completed_at=STARTED_AT,
        lease_expires_at=lease_expires_at,
        failure_code=(
            None
            if status is QualificationRunStatus.COMPLETED
            else CapabilityFailureCode.QUALIFICATION_FAILED
        ),
    )


def probe_result(
    probe_result_id: UUID = PROBE_RESULT_ID_A,
    *,
    probe_id: str = "python.presence",
    outcome: ProbeOutcome = ProbeOutcome.PASS,
    normalized_value: object = "3.14",
) -> ProbeResult:
    """Build one append-only probe result contract."""
    return ProbeResult(
        probe_result_id=probe_result_id,
        probe_id=probe_id,
        capability_id=CAPABILITY_ID_A,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER_A,
        started_at=STARTED_AT,
        completed_at=STARTED_AT + timedelta(seconds=1),
        outcome=outcome,
        normalized_value=normalized_value,  # type: ignore[arg-type]
        failure_code=(
            None
            if outcome is ProbeOutcome.PASS
            else ProbeFailureCode.PROBE_EXECUTION_FAILED
        ),
        evidence=(EVIDENCE_Z, EVIDENCE_A),
    )


def qualification_repository(
    session: RecordingSession,
) -> SqlQualificationRepository:
    """Build the qualification adapter over a duck-typed session double."""
    return SqlQualificationRepository(session)  # type: ignore[arg-type]


def statements_of_kind(session: RecordingSession, kind: str) -> list[object]:
    return [
        statement
        for statement in session.statements
        if str(getattr(statement, "__visit_name__", type(statement).__name__))
        == kind
    ]


def only_statement_of_kind(session: RecordingSession, kind: str) -> object:
    statements = statements_of_kind(session, kind)
    assert len(statements) == 1, statement_kinds(session)
    return statements[0]


def assert_rejection(error: ClaimUnavailableError, expected: str) -> None:
    """A deliberate domain rejection stays stable and leaks nothing."""
    assert str(error) == expected
    assert error.__cause__ is None
    assert all(token not in str(error) for token in FORBIDDEN_ERROR_TOKENS)


def expected_claim_row_values(
    *,
    profile_version: str = PROFILE_VERSION,
    run_id: UUID = CLAIM_RUN_ID,
) -> dict[str, object]:
    """The exact column values of a newly acquired qualification claim."""
    return {
        "qualification_run_id": run_id,
        "capability_id": CAPABILITY_ID_A,
        "worker_id": WORKER_ID,
        "provider_reference": PROVIDER_A,
        "profile_version": profile_version,
        "status": QualificationRunStatus.CLAIMED,
        "started_at": STARTED_AT,
        "completed_at": None,
        "lease_expires_at": LEASE_EXPIRES_AT,
        "probe_result_ids": [],
        "failure_code": None,
        "revision": 1,
    }


def superseded_row_values(
    *,
    lease_expires_at: datetime = STARTED_AT,
) -> dict[str, object]:
    """The exact column values of a claim replaced atomically as ABANDONED."""
    return {
        "qualification_run_id": SUPERSEDED_RUN_ID,
        "capability_id": CAPABILITY_ID_A,
        "worker_id": WORKER_ID,
        "provider_reference": PROVIDER_A,
        "profile_version": PROFILE_VERSION,
        "status": QualificationRunStatus.ABANDONED,
        "started_at": STARTED_AT - timedelta(seconds=300),
        "completed_at": STARTED_AT,
        "lease_expires_at": lease_expires_at,
        "probe_result_ids": [],
        "failure_code": CapabilityFailureCode.QUALIFICATION_FAILED,
        "revision": 2,
    }


def claimed_row(session: RecordingSession) -> dict[str, object]:
    """Exactly one row was staged and it is the newly acquired claim."""
    assert len(session.added) == 1, session.added
    return row_values(session.added[0])


def claim_key_and_lease(
    repository: SqlQualificationRepository,
    *,
    profile_version: str = PROFILE_VERSION,
) -> QualificationRun:
    """Claim through the committed signature without any hidden clock input."""
    return repository.claim(
        QUALIFICATION_KEY,
        CLAIM_RUN_ID,
        profile_version,
        STARTED_AT,
        LEASE_EXPIRES_AT,
    )


def test_qualification_claim_locks_parent_before_searching_for_active_run() -> None:
    """The repository itself serializes the empty-run case by CapabilityKey."""
    session = RecordingSession(scalar_results=(ROW_A, None))

    claimed = claim_key_and_lease(qualification_repository(session))

    assert claimed.qualification_run_id == CLAIM_RUN_ID
    assert len(session.scalar_statements) == 2
    parent, active = session.scalar_statements
    assert parent.column_descriptions[0]["entity"] is CapabilityRecordRow
    assert parent._for_update_arg is not None
    assert where_values(parent) == {
        "worker_id": WORKER_ID,
        "capability_id": CAPABILITY_ID_A,
        "provider_reference": PROVIDER_A,
    }
    assert active.column_descriptions[0]["entity"] is QualificationRunRow
    assert active._for_update_arg is not None
    assert session.statements[:2] == [parent, active]
    assert len(session.added) == 1


def test_qualification_claim_missing_parent_fails_before_inserting_run() -> None:
    session = RecordingSession(scalar_results=(None,))

    with pytest.raises(OperationalPersistenceError) as captured:
        claim_key_and_lease(qualification_repository(session))

    assert str(captured.value) == "qualification capability record not found"
    assert len(session.scalar_statements) == 1
    assert session.scalar_statements[0]._for_update_arg is not None
    assert session.added == []


def test_qualification_claim_uses_incoming_started_at_at_both_lease_boundaries(
) -> None:
    """A lease strictly beyond the incoming start is live; equality replaces."""
    live_row = QualificationRunMapper.to_row(
        existing_claim(lease_expires_at=STARTED_AT + timedelta(seconds=1)),
    )
    live_session = RecordingSession(scalar_results=(ROW_A, live_row))
    live_row_before = row_values(live_row)

    with pytest.raises(ClaimUnavailableError) as captured:
        claim_key_and_lease(qualification_repository(live_session))

    assert_rejection(captured.value, CLAIM_UNAVAILABLE_MESSAGE)
    assert live_session.added == []
    assert live_session.deleted == []
    assert row_values(live_row) == live_row_before
    assert "update" not in statement_kinds(live_session)

    expired_row = QualificationRunMapper.to_row(
        existing_claim(lease_expires_at=STARTED_AT),
    )
    expired_session = RecordingSession(scalar_results=(ROW_A, expired_row))

    claimed = claim_key_and_lease(qualification_repository(expired_session))

    assert claimed.qualification_run_id == CLAIM_RUN_ID
    assert claimed.profile_version == PROFILE_VERSION
    assert claimed.status is QualificationRunStatus.CLAIMED
    assert claimed.started_at == STARTED_AT
    assert claimed.lease_expires_at == LEASE_EXPIRES_AT
    assert claimed.revision == 1
    assert row_values(expired_row) == superseded_row_values()
    assert claimed_row(expired_session) == expected_claim_row_values()
    assert_no_transaction_control(expired_session)


def assert_no_transaction_control(session: RecordingSession) -> None:
    """Repositories stage writes; only the unit of work controls the unit."""
    assert session.commits == 0
    assert session.rollbacks == 0
    assert session.flushes == 0


def test_qualification_claim_replaces_a_claim_expired_before_the_incoming_start(
) -> None:
    expired_row = QualificationRunMapper.to_row(
        existing_claim(lease_expires_at=STARTED_AT - timedelta(seconds=1)),
    )
    session = RecordingSession(scalar_results=(ROW_A, expired_row))

    claimed = claim_key_and_lease(qualification_repository(session))

    assert row_values(expired_row) == superseded_row_values(
        lease_expires_at=STARTED_AT - timedelta(seconds=1),
    )
    assert claimed_row(session) == expected_claim_row_values()
    assert claimed.revision == 1


def test_qualification_claim_replaces_under_the_same_locked_session() -> None:
    expired_row = QualificationRunMapper.to_row(
        existing_claim(lease_expires_at=STARTED_AT),
    )
    session = RecordingSession(scalar_results=(ROW_A, expired_row))

    claim_key_and_lease(qualification_repository(session))

    assert len(session.scalar_statements) == 2
    assert all(
        statement._for_update_arg is not None
        for statement in session.scalar_statements
    )
    assert len(session.added) == 1
    assert session.statements[0] is session.scalar_statements[0]


def test_qualification_claim_stages_the_exact_new_run_without_a_prior_claim(
) -> None:
    session = RecordingSession(scalar_results=(ROW_A, None))

    claimed = claim_key_and_lease(qualification_repository(session))

    assert claimed == qualification_run(run_id=CLAIM_RUN_ID)
    assert claimed_row(session) == expected_claim_row_values()
    assert session.deleted == []
    assert statement_kinds(session) == ["select", "select"]
    assert_no_transaction_control(session)


def test_qualification_claim_persists_the_engine_selected_profile_version(
) -> None:
    engineered = "  Operational-Profile 2026.09.20  "
    first = RecordingSession(scalar_results=(ROW_A, None))
    second = RecordingSession(scalar_results=(ROW_A, None))

    first_claim = claim_key_and_lease(
        qualification_repository(first),
        profile_version=engineered,
    )
    second_claim = claim_key_and_lease(
        qualification_repository(second),
        profile_version=OTHER_PROFILE_VERSION,
    )

    assert first_claim.profile_version == engineered
    assert second_claim.profile_version == OTHER_PROFILE_VERSION
    assert claimed_row(first)["profile_version"] == engineered
    assert claimed_row(second)["profile_version"] == OTHER_PROFILE_VERSION
    assert first_claim.profile_version != second_claim.profile_version
    assert len(first.scalar_statements) == 2
    assert len(second.scalar_statements) == 2


def test_qualification_claim_pins_the_active_claim_of_the_composite_key(
) -> None:
    session = RecordingSession(scalar_results=(ROW_A, None))

    claim_key_and_lease(qualification_repository(session))

    criteria = where_values(session.scalar_statements[1])
    assert set(criteria) == {
        "worker_id",
        "capability_id",
        "provider_reference",
        "status",
    }
    assert criteria["worker_id"] == WORKER_ID
    assert criteria["capability_id"] == CAPABILITY_ID_A
    assert criteria["provider_reference"] == PROVIDER_A
    assert tuple(criteria["status"]) == (
        QualificationRunStatus.CLAIMED,
        QualificationRunStatus.RUNNING,
    )
    assert session.scalar_statements[1]._for_update_arg is not None


def test_qualification_claim_delegates_run_shape_validation_to_the_contract(
) -> None:
    session = RecordingSession(scalar_results=(ROW_A, None))

    with pytest.raises(ValidationError):
        qualification_repository(session).claim(
            QUALIFICATION_KEY,
            CLAIM_RUN_ID,
            PROFILE_VERSION,
            STARTED_AT,
            STARTED_AT,
        )

    assert session.added == []


def test_qualification_claim_maps_the_new_run_through_the_explicit_mapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mapped: list[object] = []
    patch_mapper(monkeypatch, QualificationRunMapper, "to_row", mapped)
    session = RecordingSession(scalar_results=(ROW_A, None))

    claimed = claim_key_and_lease(qualification_repository(session))

    assert mapped == [claimed]
    assert mapped[0] is claimed
    assert row_values(session.added[0]) == expected_claim_row_values()


def test_qualification_claim_uses_no_clock_beyond_the_incoming_started_at(
) -> None:
    """Both the superseded row and the new run reuse the incoming start."""
    started = datetime(2027, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    expires = started + timedelta(seconds=120)
    superseded = existing_claim(lease_expires_at=started)
    superseded_row = QualificationRunMapper.to_row(superseded)
    session = RecordingSession(scalar_results=(ROW_A, superseded_row))

    claimed = qualification_repository(session).claim(
        QUALIFICATION_KEY,
        CLAIM_RUN_ID,
        PROFILE_VERSION,
        started,
        expires,
    )

    assert claimed.started_at == started
    assert claimed.lease_expires_at == expires
    assert claimed.completed_at is None
    assert row_values(superseded_row)["completed_at"] == started
    assert row_values(session.added[0])["started_at"] == started
    assert row_values(session.added[0])["lease_expires_at"] == expires


def test_qualification_require_reads_exact_run_without_lock_or_mutation() -> None:
    expected = qualification_run()
    row = QualificationRunMapper.to_row(expected)
    original = row_values(row)
    session = RecordingSession(scalar_results=(row,))

    observed = qualification_repository(session).require(RUN_ID)

    assert observed == expected
    assert statement_kinds(session) == ["select"]
    assert session.scalar_statements[0]._for_update_arg is None
    assert where_values(session.scalar_statements[0]) == {
        "qualification_run_id": RUN_ID,
    }
    assert row_values(row) == original
    assert session.added == []
    assert session.deleted == []
    assert_no_transaction_control(session)


def test_qualification_require_missing_uses_sanitized_require_convention() -> None:
    session = RecordingSession(scalar_results=(None,))

    with pytest.raises(OperationalPersistenceError) as captured:
        qualification_repository(session).require(RUN_ID)

    assert str(captured.value) == "qualification run not found"
    assert captured.value.__cause__ is None
    assert where_values(session.scalar_statements[0]) == {
        "qualification_run_id": RUN_ID,
    }
    assert statement_kinds(session) == ["select"]
    assert_no_transaction_control(session)


@pytest.mark.parametrize(
    "status",
    (QualificationRunStatus.CLAIMED, QualificationRunStatus.RUNNING),
)
def test_qualification_fail_terminalizes_only_an_active_owned_run(
    status: QualificationRunStatus,
) -> None:
    run = qualification_run(status=status)
    completed_at = STARTED_AT + timedelta(seconds=5)
    session = RecordingSession(rowcount=1)

    failed = qualification_repository(session).fail(run, completed_at)

    assert failed.status is QualificationRunStatus.FAILED
    assert failed.completed_at == completed_at
    assert failed.failure_code is CapabilityFailureCode.QUALIFICATION_FAILED
    assert failed.revision == run.revision + 1
    assert failed.qualification_run_id == run.qualification_run_id
    assert failed.profile_version == run.profile_version
    assert failed.lease_expires_at == run.lease_expires_at
    assert run.status is status
    assert run.completed_at is None

    statement = only_statement_of_kind(session, "update")
    assert where_values(statement) == {
        "qualification_run_id": run.qualification_run_id,
        "revision": run.revision,
    }
    values = update_values(statement)
    assert values == {
        "status": QualificationRunStatus.FAILED,
        "completed_at": completed_at,
        "probe_result_ids": [],
        "failure_code": CapabilityFailureCode.QUALIFICATION_FAILED,
        "revision": run.revision + 1,
    }
    assert "lease_expires_at" not in values
    assert session.scalar_statements == []
    assert_no_transaction_control(session)


@pytest.mark.parametrize(
    "status",
    (
        QualificationRunStatus.COMPLETED,
        QualificationRunStatus.FAILED,
        QualificationRunStatus.ABANDONED,
    ),
)
def test_qualification_fail_rejects_terminal_source_without_writing(
    status: QualificationRunStatus,
) -> None:
    run = terminal_run(status)
    session = RecordingSession(rowcount=1)

    with pytest.raises(OperationalPersistenceError) as captured:
        qualification_repository(session).fail(
            run,
            STARTED_AT + timedelta(seconds=5),
        )

    assert str(captured.value) == (
        "qualification run cannot fail from terminal status"
    )
    assert captured.value.__cause__ is None
    assert session.statements == []
    assert_no_transaction_control(session)


def test_qualification_fail_zero_rows_raises_without_retry() -> None:
    run = qualification_run()
    session = RecordingSession(rowcount=0)

    with pytest.raises(OptimisticConcurrencyError) as captured:
        qualification_repository(session).fail(
            run,
            STARTED_AT + timedelta(seconds=5),
        )

    assert str(captured.value) == "qualification revision changed"
    assert len(statements_of_kind(session, "update")) == 1
    assert session.added == []
    assert session.deleted == []
    assert_no_transaction_control(session)


def test_require_owned_live_run_for_update_requests_a_row_lock() -> None:
    live_row = QualificationRunMapper.to_row(qualification_run())
    session = RecordingSession(scalar_results=(live_row,))

    owned = qualification_repository(session).require_owned_live_run_for_update(
        RUN_ID,
        LEASE_EXPIRES_AT - timedelta(seconds=1),
    )

    assert type(owned) is QualificationRun
    assert owned == qualification_run()
    assert session.scalar_statements[0]._for_update_arg is not None
    assert where_values(session.scalar_statements[0]) == {
        "qualification_run_id": RUN_ID,
    }
    assert statement_kinds(session) == ["select"]
    assert session.added == []
    assert session.deleted == []
    assert_no_transaction_control(session)


def test_require_owned_live_run_for_update_rejects_a_missing_run() -> None:
    session = RecordingSession(scalar_results=(None,))

    with pytest.raises(ClaimUnavailableError) as captured:
        qualification_repository(session).require_owned_live_run_for_update(
            RUN_ID,
            STARTED_AT,
        )

    assert_rejection(captured.value, CLAIM_UNAVAILABLE_MESSAGE)
    assert session.added == []
    assert statement_kinds(session) == ["select"]


def test_require_owned_live_run_for_update_rejects_a_replaced_run_id() -> None:
    session = RecordingSession(scalar_results=(None,))

    with pytest.raises(ClaimUnavailableError) as captured:
        qualification_repository(session).require_owned_live_run_for_update(
            SUPERSEDED_RUN_ID,
            STARTED_AT,
        )

    assert_rejection(captured.value, CLAIM_UNAVAILABLE_MESSAGE)
    assert where_values(session.scalar_statements[0]) == {
        "qualification_run_id": SUPERSEDED_RUN_ID,
    }


@pytest.mark.parametrize(
    "status",
    (
        QualificationRunStatus.ABANDONED,
        QualificationRunStatus.COMPLETED,
        QualificationRunStatus.FAILED,
    ),
)
def test_require_owned_live_run_for_update_rejects_terminal_runs(
    status: QualificationRunStatus,
) -> None:
    session = RecordingSession(
        scalar_results=(QualificationRunMapper.to_row(terminal_run(status)),),
    )

    with pytest.raises(ClaimUnavailableError) as captured:
        qualification_repository(session).require_owned_live_run_for_update(
            RUN_ID,
            STARTED_AT,
        )

    assert_rejection(captured.value, CLAIM_UNAVAILABLE_MESSAGE)
    assert session.added == []
    assert "update" not in statement_kinds(session)


def test_require_owned_live_run_for_update_rejects_expiry_equality_and_beyond(
) -> None:
    for now in (LEASE_EXPIRES_AT, LEASE_EXPIRES_AT + timedelta(seconds=1)):
        live_row = QualificationRunMapper.to_row(qualification_run())
        session = RecordingSession(scalar_results=(live_row,))

        with pytest.raises(ClaimUnavailableError) as captured:
            qualification_repository(session).require_owned_live_run_for_update(
                RUN_ID,
                now,
            )

        assert_rejection(captured.value, CLAIM_UNAVAILABLE_MESSAGE)
        assert row_values(live_row) == row_values(
            QualificationRunMapper.to_row(qualification_run()),
        )
        assert "update" not in statement_kinds(session)


@pytest.mark.parametrize(
    "status",
    (QualificationRunStatus.CLAIMED, QualificationRunStatus.RUNNING),
)
def test_require_owned_live_run_for_update_accepts_only_a_live_active_run(
    status: QualificationRunStatus,
) -> None:
    active = qualification_run(status=status)
    session = RecordingSession(
        scalar_results=(QualificationRunMapper.to_row(active),),
    )

    owned = qualification_repository(session).require_owned_live_run_for_update(
        RUN_ID,
        LEASE_EXPIRES_AT - timedelta(seconds=1),
    )

    assert owned == active
    assert owned.lease_expires_at == LEASE_EXPIRES_AT
    assert owned.revision == active.revision
    assert owned.profile_version == PROFILE_VERSION
    assert session.added == []
    assert "update" not in statement_kinds(session)
    assert_no_transaction_control(session)


def test_add_results_inserts_every_new_probe_result_once() -> None:
    first = probe_result(PROBE_RESULT_ID_A)
    second = probe_result(PROBE_RESULT_ID_B, probe_id="python.version")
    session = RecordingSession()

    assert qualification_repository(session).add_results((first, second)) is None

    assert session.added == []
    assert [statement.table.name for statement in session.inserted] == [
        "probe_results",
        "probe_results",
    ]
    assert all(
        "ON CONFLICT DO NOTHING" in str(
            statement.compile(dialect=postgresql.dialect()),
        )
        for statement in session.inserted
    )
    assert statement_kinds(session) == ["insert", "insert"]
    assert session.deleted == []
    assert_no_transaction_control(session)


def test_add_results_uses_conflict_safe_insert_before_read() -> None:
    session = RecordingSession()

    qualification_repository(session).add_results((probe_result(),))

    assert session.scalar_statements == []
    assert session.added == []
    assert len(session.inserted) == 1
    insert = session.inserted[0]
    assert insert.table.name == "probe_results"
    assert "ON CONFLICT DO NOTHING" in str(
        insert.compile(dialect=postgresql.dialect()),
    )
    assert session.commits == 0


def test_add_results_identical_retry_is_an_idempotent_noop() -> None:
    persisted = ProbeResultMapper.to_row(probe_result())
    persisted_before = row_values(persisted)
    session = RecordingSession(scalar_results=(persisted,), rowcount=0)

    assert qualification_repository(session).add_results((probe_result(),)) is None

    assert session.added == []
    assert session.deleted == []
    assert row_values(persisted) == persisted_before
    assert statement_kinds(session) == ["insert", "select"]


def test_add_results_canonically_equal_retry_is_an_idempotent_noop() -> None:
    persisted = ProbeResultMapper.to_row(probe_result())
    persisted.evidence = list(reversed(list(persisted.evidence)))
    persisted_before = row_values(persisted)
    session = RecordingSession(scalar_results=(persisted,), rowcount=0)

    assert qualification_repository(session).add_results((probe_result(),)) is None

    assert ProbeResultMapper.from_row(persisted) == probe_result()
    assert session.added == []
    assert row_values(persisted) == persisted_before


def test_add_results_divergent_retry_raises_without_mutating_the_persisted_row(
) -> None:
    persisted = ProbeResultMapper.to_row(
        probe_result(outcome=ProbeOutcome.FAIL, normalized_value="3.13"),
    )
    persisted_before = row_values(persisted)
    session = RecordingSession(scalar_results=(persisted,), rowcount=0)

    with pytest.raises(AppendOnlyConflictError) as captured:
        qualification_repository(session).add_results((probe_result(),))

    assert str(captured.value) == "probe result content conflict"
    assert session.added == []
    assert session.deleted == []
    assert row_values(persisted) == persisted_before
    assert statement_kinds(session) == ["insert", "select"]


def test_add_results_applies_the_matrix_to_every_identity_in_the_tuple() -> None:
    new_result = probe_result(PROBE_RESULT_ID_A)
    identical = probe_result(PROBE_RESULT_ID_B, probe_id="python.version")
    persisted_identical = ProbeResultMapper.to_row(identical)
    session = RecordingSession(
        scalar_results=(persisted_identical,),
        rowcounts=(1, 0),
    )

    qualification_repository(session).add_results((new_result, identical))

    assert session.added == []
    assert len(session.inserted) == 2
    assert statement_kinds(session) == ["insert", "insert", "select"]

    divergent_identical = ProbeResultMapper.to_row(identical)
    divergent = probe_result(
        PROBE_RESULT_ID_B,
        probe_id="python.version",
        outcome=ProbeOutcome.TIMEOUT,
    )
    divergent_before = row_values(divergent_identical)
    failing_session = RecordingSession(
        scalar_results=(persisted_identical, divergent_identical),
        rowcount=0,
    )

    with pytest.raises(AppendOnlyConflictError) as captured:
        qualification_repository(failing_session).add_results(
            (identical, divergent),
        )

    assert str(captured.value) == "probe result content conflict"
    assert failing_session.added == []
    assert row_values(divergent_identical) == divergent_before
    assert statement_kinds(failing_session) == [
        "insert",
        "select",
        "insert",
        "select",
    ]


def test_add_results_uses_the_explicit_probe_result_mapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = probe_result()
    persisted = ProbeResultMapper.to_row(result)
    mapped: list[object] = []
    loaded: list[object] = []
    patch_mapper(monkeypatch, ProbeResultMapper, "to_row", mapped)
    patch_mapper(monkeypatch, ProbeResultMapper, "from_row", loaded)
    session = RecordingSession(
        scalar_results=(persisted,),
        rowcounts=(1, 0),
    )

    qualification_repository(session).add_results((result,))
    qualification_repository(session).add_results((result,))

    assert mapped == [result, result]
    assert loaded == [persisted]


def test_qualification_add_assessment_inserts_a_new_identity_once() -> None:
    session = RecordingSession()

    assert qualification_repository(session).add_assessment(ASSESSMENT) is None

    assert session.added == []
    assert len(session.inserted) == 1
    assert session.inserted[0].table.name == "capability_assessments"
    assert statement_kinds(session) == ["insert"]
    assert session.deleted == []
    assert_no_transaction_control(session)


def test_qualification_add_assessment_uses_conflict_safe_insert_before_read() -> None:
    session = RecordingSession()

    qualification_repository(session).add_assessment(ASSESSMENT)

    assert session.scalar_statements == []
    assert session.added == []
    assert len(session.inserted) == 1
    insert = session.inserted[0]
    assert insert.table.name == "capability_assessments"
    assert "ON CONFLICT DO NOTHING" in str(
        insert.compile(dialect=postgresql.dialect()),
    )
    assert session.commits == 0


def test_qualification_add_assessment_identical_retry_is_an_idempotent_noop(
) -> None:
    persisted = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    persisted_before = row_values(persisted)
    session = RecordingSession(scalar_results=(persisted,), rowcount=0)

    assert qualification_repository(session).add_assessment(ASSESSMENT) is None

    assert session.added == []
    assert session.deleted == []
    assert row_values(persisted) == persisted_before
    assert statement_kinds(session) == ["insert", "select"]


def test_qualification_add_assessment_canonically_equal_retry_is_a_noop() -> None:
    persisted = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    persisted.probe_result_ids = list(reversed(list(persisted.probe_result_ids)))
    persisted_before = row_values(persisted)
    session = RecordingSession(scalar_results=(persisted,), rowcount=0)

    assert qualification_repository(session).add_assessment(ASSESSMENT) is None

    assert CapabilityAssessmentMapper.from_row(persisted) == ASSESSMENT
    assert session.added == []
    assert row_values(persisted) == persisted_before


def test_qualification_add_assessment_divergent_retry_raises_without_mutation(
) -> None:
    persisted = CapabilityAssessmentMapper.to_row(
        assessment(profile_version="2"),
    )
    persisted_before = row_values(persisted)
    session = RecordingSession(scalar_results=(persisted,), rowcount=0)

    with pytest.raises(AppendOnlyConflictError) as captured:
        qualification_repository(session).add_assessment(ASSESSMENT)

    assert str(captured.value) == "capability assessment content conflict"
    assert session.added == []
    assert session.deleted == []
    assert row_values(persisted) == persisted_before
    assert statement_kinds(session) == ["insert", "select"]


def test_qualification_add_assessment_uses_the_explicit_mapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    persisted = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    mapped: list[object] = []
    loaded: list[object] = []
    patch_mapper(monkeypatch, CapabilityAssessmentMapper, "to_row", mapped)
    patch_mapper(monkeypatch, CapabilityAssessmentMapper, "from_row", loaded)
    session = RecordingSession(
        scalar_results=(persisted,),
        rowcounts=(1, 0),
    )

    qualification_repository(session).add_assessment(ASSESSMENT)
    qualification_repository(session).add_assessment(ASSESSMENT)

    assert mapped == [ASSESSMENT, ASSESSMENT]
    assert loaded == [persisted]


def completed_terminal(
    *,
    status: QualificationRunStatus = QualificationRunStatus.COMPLETED,
    completed_at: datetime = STARTED_AT + timedelta(seconds=30),
) -> QualificationRun:
    """The terminal state of an already locked run, as the caller supplies it."""
    return qualification_run().model_copy(
        update={
            "status": status,
            "completed_at": completed_at,
            "failure_code": (
                None
                if status is QualificationRunStatus.COMPLETED
                else CapabilityFailureCode.QUALIFICATION_FAILED
            ),
        },
    )


def test_qualification_complete_persists_the_supplied_terminal_state() -> None:
    results = (
        probe_result(PROBE_RESULT_ID_B, probe_id="python.version"),
        probe_result(PROBE_RESULT_ID_A),
    )
    locked = qualification_run()
    terminal = completed_terminal()
    session = RecordingSession(rowcount=1)

    completed = qualification_repository(session).complete(terminal, results)

    assert type(completed) is QualificationRun
    assert completed.qualification_run_id == locked.qualification_run_id
    assert completed.status is QualificationRunStatus.COMPLETED
    assert completed.completed_at == terminal.completed_at
    assert completed.failure_code is None
    assert completed.started_at == locked.started_at
    assert completed.lease_expires_at == locked.lease_expires_at
    assert completed.profile_version == PROFILE_VERSION
    assert completed.probe_result_ids == (PROBE_RESULT_ID_A, PROBE_RESULT_ID_B)
    assert completed.revision == locked.revision + 1

    statement = only_statement_of_kind(session, "update")
    assert where_values(statement) == {
        "qualification_run_id": locked.qualification_run_id,
        "revision": locked.revision,
    }
    assert update_values(statement) == {
        "status": QualificationRunStatus.COMPLETED,
        "completed_at": terminal.completed_at,
        "probe_result_ids": [str(PROBE_RESULT_ID_A), str(PROBE_RESULT_ID_B)],
        "failure_code": None,
        "revision": locked.revision + 1,
    }
    assert statement_kinds(session) == ["update"]
    assert session.added == []
    assert session.deleted == []
    assert_no_transaction_control(session)


def test_qualification_complete_associates_canonical_probe_result_ids() -> None:
    results = (
        probe_result(PROBE_RESULT_ID_B, probe_id="python.version"),
        probe_result(PROBE_RESULT_ID_A),
        probe_result(PROBE_RESULT_ID_B, probe_id="python.version"),
    )
    terminal = completed_terminal(status=QualificationRunStatus.FAILED)
    session = RecordingSession(rowcount=1)

    completed = qualification_repository(session).complete(terminal, results)

    assert completed.probe_result_ids == (PROBE_RESULT_ID_A, PROBE_RESULT_ID_B)
    assert completed.status is QualificationRunStatus.FAILED
    assert completed.failure_code is CapabilityFailureCode.QUALIFICATION_FAILED

    values = update_values(only_statement_of_kind(session, "update"))
    assert values["probe_result_ids"] == [
        str(PROBE_RESULT_ID_A),
        str(PROBE_RESULT_ID_B),
    ]
    assert values["failure_code"] is CapabilityFailureCode.QUALIFICATION_FAILED
    assert values["revision"] == terminal.revision + 1


def test_qualification_complete_never_reacquires_or_renews_the_lease() -> None:
    session = RecordingSession(rowcount=1)

    qualification_repository(session).complete(
        completed_terminal(),
        (probe_result(PROBE_RESULT_ID_A),),
    )

    assert statement_kinds(session) == ["update"]
    statement = only_statement_of_kind(session, "update")
    assert set(update_values(statement)) == {
        "status",
        "completed_at",
        "probe_result_ids",
        "failure_code",
        "revision",
    }
    assert where_values(statement)["revision"] == 1
    assert session.scalar_statements == []
    assert session.added == []
    assert_no_transaction_control(session)


def test_qualification_complete_zero_rows_raises_without_retry_or_overwrite(
) -> None:
    session = RecordingSession(rowcount=0)

    with pytest.raises(OptimisticConcurrencyError) as captured:
        qualification_repository(session).complete(completed_terminal(), ())

    assert str(captured.value) == "qualification revision changed"
    assert len(statements_of_kind(session, "update")) == 1
    assert session.statements[0] is session.statements[-1]
    assert session.added == []
    assert session.deleted == []


def test_qualification_complete_maps_through_the_explicit_mapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mapped: list[object] = []
    patch_mapper(monkeypatch, QualificationRunMapper, "to_row", mapped)
    session = RecordingSession(rowcount=1)

    completed = qualification_repository(session).complete(
        completed_terminal(),
        (),
    )

    assert mapped[0] is completed
    assert update_values(only_statement_of_kind(session, "update"))[
        "probe_result_ids"
    ] == []


def test_qualification_repository_public_surface_matches_the_committed_port(
) -> None:
    public = {
        name for name in vars(SqlQualificationRepository) if not name.startswith("_")
    }
    assert public == set(QUALIFICATION_PUBLIC_METHODS)
    for name in QUALIFICATION_PUBLIC_METHODS:
        implementation = inspect.signature(
            getattr(SqlQualificationRepository, name),
        )
        assert implementation == inspect.signature(
            getattr(QualificationRepository, name),
        ), name
        assert "expected_revision" not in str(implementation), name


def test_qualification_claim_signature_takes_the_profile_version_and_no_clock(
) -> None:
    signature = inspect.signature(SqlQualificationRepository.claim)

    assert tuple(signature.parameters) == (
        "self",
        "key",
        "run_id",
        "profile_version",
        "started_at",
        "lease_expires_at",
    )
    assert "now" not in signature.parameters
    for name, parameter in signature.parameters.items():
        assert parameter.default is inspect.Parameter.empty, name
        if name != "self":
            assert parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD, name
    assert signature.parameters["profile_version"].annotation == "str"
    assert signature.parameters["started_at"].annotation == "datetime"
    assert signature.parameters["lease_expires_at"].annotation == "datetime"
    assert signature.return_annotation == "QualificationRun"


def test_qualification_repository_returns_only_domain_contracts() -> None:
    forbidden = (
        "sqlalchemy",
        "Session",
        "Connection",
        "typing.Any",
        "<class 'object'>",
        "list[",
        "dict[",
    )
    for name in QUALIFICATION_PUBLIC_METHODS:
        rendered = " ".join(
            str(value)
            for value in get_type_hints(
                getattr(SqlQualificationRepository, name),
            ).values()
        )
        assert all(token not in rendered for token in forbidden), (name, rendered)


def test_qualification_repository_adds_no_renewal_or_reconciliation_api(
) -> None:
    source = Path(repositories.__file__).read_text(encoding="utf-8")
    for token in QUALIFICATION_FORBIDDEN_SOURCE_TOKENS:
        assert token not in source, token
    for token in ("datetime.now", "utcnow", "CURRENT_TIMESTAMP"):
        assert token not in source, token


@pytest.mark.parametrize(
    "failure",
    (
        RuntimeError(DRIVER_TEXT),
        SQLAlchemyError(DRIVER_TEXT),
        OperationalError(
            DRIVER_TEXT,
            {"password": "task12-secret"},
            Exception(DRIVER_TEXT),
        ),
    ),
    ids=("runtime", "sqlalchemy", "driver"),
)
def test_qualification_claim_read_failures_are_sanitized(
    failure: Exception,
) -> None:
    session = RecordingSession(failure=failure)

    with pytest.raises(OperationalPersistenceError) as captured:
        claim_key_and_lease(qualification_repository(session))

    assert type(captured.value) is OperationalPersistenceError
    assert str(captured.value) == "qualification run read failed"
    assert_error_is_sanitized(captured.value)
    assert session.added == []


def test_qualification_claim_write_failures_are_sanitized() -> None:
    session = RecordingSession(
        scalar_results=(ROW_A, None),
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("add",),
    )

    with pytest.raises(OperationalPersistenceError) as captured:
        claim_key_and_lease(qualification_repository(session))

    assert str(captured.value) == "qualification run write failed"
    assert_error_is_sanitized(captured.value)
    assert session.added == []


def test_qualification_claim_mapping_failures_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_to_row(contract: object) -> object:
        raise ValueError(DRIVER_TEXT)

    monkeypatch.setattr(
        QualificationRunMapper,
        "to_row",
        staticmethod(failing_to_row),
    )
    session = RecordingSession(scalar_results=(ROW_A, None))

    with pytest.raises(OperationalPersistenceError) as captured:
        claim_key_and_lease(qualification_repository(session))

    assert str(captured.value) == "qualification run mapping failed"
    assert_error_is_sanitized(captured.value)
    assert session.added == []


def test_qualification_ownership_read_failures_are_sanitized() -> None:
    session = RecordingSession(failure=RuntimeError(DRIVER_TEXT))

    with pytest.raises(OperationalPersistenceError) as captured:
        qualification_repository(session).require_owned_live_run_for_update(
            RUN_ID,
            STARTED_AT,
        )

    assert str(captured.value) == "qualification run read failed"
    assert_error_is_sanitized(captured.value)


def test_qualification_ownership_mapping_failures_are_sanitized() -> None:
    malformed = QualificationRunMapper.to_row(qualification_run())
    malformed.status = DRIVER_TEXT
    session = RecordingSession(scalar_results=(malformed,))

    with pytest.raises(OperationalPersistenceError) as captured:
        qualification_repository(session).require_owned_live_run_for_update(
            RUN_ID,
            STARTED_AT,
        )

    assert str(captured.value) == "qualification run mapping failed"
    assert_error_is_sanitized(captured.value)
    assert session.added == []


def test_qualification_probe_result_failures_are_sanitized() -> None:
    write_session = RecordingSession(failure=RuntimeError(DRIVER_TEXT))

    with pytest.raises(OperationalPersistenceError) as captured:
        qualification_repository(write_session).add_results((probe_result(),))

    assert str(captured.value) == "probe result write failed"
    assert_error_is_sanitized(captured.value)

    read_session = RecordingSession(
        scalar_results=(None,),
        rowcount=0,
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("scalar",),
    )

    with pytest.raises(OperationalPersistenceError) as captured_read:
        qualification_repository(read_session).add_results((probe_result(),))

    assert str(captured_read.value) == "probe result read failed"
    assert_error_is_sanitized(captured_read.value)
    assert write_session.added == []


def test_qualification_assessment_failures_are_sanitized() -> None:
    write_session = RecordingSession(failure=RuntimeError(DRIVER_TEXT))

    with pytest.raises(OperationalPersistenceError) as captured:
        qualification_repository(write_session).add_assessment(ASSESSMENT)

    assert str(captured.value) == "capability assessment write failed"
    assert_error_is_sanitized(captured.value)

    read_session = RecordingSession(
        scalar_results=(None,),
        rowcount=0,
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("scalar",),
    )

    with pytest.raises(OperationalPersistenceError) as captured_read:
        qualification_repository(read_session).add_assessment(ASSESSMENT)

    assert str(captured_read.value) == "capability assessment read failed"
    assert_error_is_sanitized(captured_read.value)
    assert write_session.added == []


def test_qualification_complete_failures_are_sanitized() -> None:
    session = RecordingSession(rowcount=1, failure=RuntimeError(DRIVER_TEXT))

    with pytest.raises(OperationalPersistenceError) as captured:
        qualification_repository(session).complete(completed_terminal(), ())

    assert str(captured.value) == "qualification run write failed"
    assert_error_is_sanitized(captured.value)


def test_qualification_typed_persistence_errors_are_preserved() -> None:
    failure = OptimisticConcurrencyError("qualification revision changed")
    session = RecordingSession(failure=failure)

    with pytest.raises(OptimisticConcurrencyError) as captured:
        qualification_repository(session).require_owned_live_run_for_update(
            RUN_ID,
            STARTED_AT,
        )

    assert captured.value is failure


SYSTEM_IDENTITY_ID = UUID("00000000-0000-0000-0000-000000000921")
EVALUATION_ID = UUID("00000000-0000-0000-0000-000000000922")
OTHER_EVALUATION_ID = UUID("00000000-0000-0000-0000-000000000923")
REPORT_ID = UUID("00000000-0000-0000-0000-000000000924")
OPERATIONAL_PROFILE_ID = "orchestrator.local"
READYNESS_CLAIM_UNAVAILABLE_MESSAGE = "readiness claim unavailable"
READYNESS_CLAIM_LOCK_PAIR = (SYSTEM_IDENTITY_ID, WORKER_ID)


def readiness_check(
    check_id: str = "identity",
    *,
    status: ReadinessCheckStatus = ReadinessCheckStatus.PASS,
    failure_code: ReadinessFailureCode | None = None,
) -> ReadinessCheck:
    return ReadinessCheck(
        check_id=check_id,
        status=status,
        requirement=RequirementLevel.REQUIRED,
        evaluated_at=NOW,
        failure_code=(
            failure_code
            if failure_code is not None
            else (
                None
                if status is ReadinessCheckStatus.PASS
                else ReadinessFailureCode.CHECK_EXECUTION_FAILED
            )
        ),
        evidence=(EVIDENCE_Z, EVIDENCE_A),
    )


def readiness_evaluation(
    *,
    evaluation_id: UUID = EVALUATION_ID,
    status: ReadinessEvaluationStatus = ReadinessEvaluationStatus.CLAIMED,
    started_at: datetime = STARTED_AT,
    lease_expires_at: datetime = LEASE_EXPIRES_AT,
    profile_id: str = OPERATIONAL_PROFILE_ID,
    profile_version: str = OTHER_PROFILE_VERSION,
    report_id: UUID | None = None,
    revision: int = 1,
) -> ReadinessEvaluationRecord:
    completed = status is ReadinessEvaluationStatus.COMPLETED
    abandoned = status is ReadinessEvaluationStatus.ABANDONED
    return ReadinessEvaluationRecord(
        readiness_run_id=evaluation_id,
        system_identity_id=SYSTEM_IDENTITY_ID,
        worker_id=WORKER_ID,
        operational_profile_id=profile_id,
        operational_profile_version=profile_version,
        status=status,
        started_at=started_at,
        completed_at=NOW if completed or abandoned else None,
        lease_expires_at=lease_expires_at,
        report_id=REPORT_ID if completed else report_id,
        failure_code=(
            ReadinessEvaluationFailureCode.LEASE_EXPIRED if abandoned else None
        ),
        revision=revision,
    )


def readiness_report() -> OperationalReadinessReport:
    return OperationalReadinessReport(
        report_id=REPORT_ID,
        system_identity_id=SYSTEM_IDENTITY_ID,
        worker_id=WORKER_ID,
        evaluation_started_at=STARTED_AT,
        evaluation_completed_at=NOW + timedelta(seconds=5),
        policy_version=PROFILE_VERSION,
        operational_profile_id=OPERATIONAL_PROFILE_ID,
        operational_profile_version=OTHER_PROFILE_VERSION,
        overall_status=OperationalReadinessStatus.READY_ELIGIBLE,
        valid_until=NOW + timedelta(seconds=60),
        checks=tuple(
            readiness_check(check_id)
            for check_id in FIXED_READINESS_CHECK_IDS
        ),
        blockers=(),
        warnings=(),
        evidence=(EVIDENCE_Z, EVIDENCE_A),
    )


REPORT = readiness_report()
EVALUATION = readiness_evaluation()


def readiness_repository(session: RecordingSession) -> object:
    """Build the readiness adapter over a duck-typed session double."""
    return repositories.SqlReadinessRepository(session)  # type: ignore[attr-defined]


def readiness_claim(
    repository: object,
    *,
    evaluation_id: UUID = EVALUATION_ID,
    profile_version: str = OTHER_PROFILE_VERSION,
) -> ReadinessEvaluationRecord:
    """Claim through the committed signature without any hidden clock input."""
    return repository.claim(  # type: ignore[attr-defined]
        SYSTEM_IDENTITY_ID,
        WORKER_ID,
        evaluation_id,
        OPERATIONAL_PROFILE_ID,
        profile_version,
        STARTED_AT,
        LEASE_EXPIRES_AT,
    )




def test_readiness_claim_locks_the_pair_before_searching_for_the_evaluation(
) -> None:
    """The pair is serialized by an ensured readiness_claim_locks row first.

    The first operation is the PostgreSQL ``INSERT`` of the coordination row
    with ``ON CONFLICT DO NOTHING``; the repository then locks that row with
    ``SELECT ... FOR UPDATE`` by ``(system_identity_id, worker_id)`` and only
    afterwards may inspect the active evaluation.
    """
    existing_lock = ReadinessClaimLockRow(
        system_identity_id=SYSTEM_IDENTITY_ID,
        worker_id=WORKER_ID,
    )
    session = RecordingSession(scalar_results=(existing_lock, None))

    claimed = readiness_claim(readiness_repository(session))

    assert claimed.readiness_run_id == EVALUATION_ID
    assert len(session.inserted) == 1
    insert = session.inserted[0]
    assert insert.table.name == "readiness_claim_locks"
    compiled = insert.compile(dialect=postgresql.dialect())
    assert "ON CONFLICT DO NOTHING" in str(compiled)
    assert compiled.params == {
        "system_identity_id": SYSTEM_IDENTITY_ID,
        "worker_id": WORKER_ID,
    }
    assert len(session.scalar_statements) == 2
    lock, active = session.scalar_statements
    assert lock.column_descriptions[0]["entity"] is ReadinessClaimLockRow
    assert lock._for_update_arg is not None
    assert where_values(lock) == {
        "system_identity_id": SYSTEM_IDENTITY_ID,
        "worker_id": WORKER_ID,
    }
    assert active.column_descriptions[0]["entity"] is ReadinessEvaluationRecordRow
    assert active._for_update_arg is not None
    assert session.statements == [insert, lock, active]
    added_rows = [
        row
        for row in session.added
        if not isinstance(row, ReadinessEvaluationRecordRow)
    ]
    assert added_rows == []
    assert_no_transaction_control(session)


def test_readiness_claim_uses_incoming_started_at_at_both_lease_boundaries(
) -> None:
    """A lease strictly beyond the incoming start is live; equality replaces."""
    live_row = ReadinessEvaluationRecordMapper.to_row(
        readiness_evaluation(lease_expires_at=STARTED_AT + timedelta(seconds=1)),
    )
    live_session = RecordingSession(
        scalar_results=(
            ReadinessClaimLockRow(
                system_identity_id=SYSTEM_IDENTITY_ID,
                worker_id=WORKER_ID,
            ),
            live_row,
        ),
    )
    live_row_before = row_values(live_row)

    with pytest.raises(ClaimUnavailableError) as captured:
        readiness_claim(readiness_repository(live_session))

    assert_rejection(captured.value, READYNESS_CLAIM_UNAVAILABLE_MESSAGE)
    assert [
        row for row in live_session.added
        if not isinstance(row, ReadinessClaimLockRow)
    ] == []
    assert row_values(live_row) == live_row_before

    expired_row = ReadinessEvaluationRecordMapper.to_row(
        readiness_evaluation(
            started_at=STARTED_AT - timedelta(seconds=300),
            lease_expires_at=STARTED_AT,
        ),
    )
    expired_session = RecordingSession(
        scalar_results=(
            ReadinessClaimLockRow(
                system_identity_id=SYSTEM_IDENTITY_ID,
                worker_id=WORKER_ID,
            ),
            expired_row,
        ),
    )

    claimed = readiness_claim(readiness_repository(expired_session))

    assert claimed.readiness_run_id == EVALUATION_ID
    assert claimed.status is ReadinessEvaluationStatus.CLAIMED
    assert claimed.started_at == STARTED_AT
    assert claimed.lease_expires_at == LEASE_EXPIRES_AT
    assert claimed.revision == 1
    assert expired_row.completed_at == STARTED_AT
    assert expired_row.status is ReadinessEvaluationStatus.ABANDONED


def test_readiness_claim_persists_the_supplied_profile_verbatim() -> None:
    """The selected profile belongs to orchestration and is stored untouched."""
    session = RecordingSession(
        scalar_results=(
            ReadinessClaimLockRow(
                system_identity_id=SYSTEM_IDENTITY_ID,
                worker_id=WORKER_ID,
            ),
            None,
        ),
    )

    claimed = readiness_claim(
        readiness_repository(session),
        profile_version="profile-kept-exactly",
    )

    assert claimed.operational_profile_id == OPERATIONAL_PROFILE_ID
    assert claimed.operational_profile_version == "profile-kept-exactly"
    evaluation_rows = [
        row
        for row in session.added
        if isinstance(row, ReadinessEvaluationRecordRow)
    ]
    assert len(evaluation_rows) == 1
    stored = evaluation_rows[0]
    assert stored.operational_profile_id == OPERATIONAL_PROFILE_ID
    assert stored.operational_profile_version == "profile-kept-exactly"
    assert stored.system_identity_id == SYSTEM_IDENTITY_ID
    assert stored.worker_id == WORKER_ID


@pytest.mark.parametrize(
    "status",
    (ReadinessEvaluationStatus.CLAIMED, ReadinessEvaluationStatus.RUNNING),
)
def test_require_owned_live_readiness_claim_accepts_only_a_live_evaluation(
    status: ReadinessEvaluationStatus,
) -> None:
    active = readiness_evaluation(status=status)
    session = RecordingSession(
        scalar_results=(ReadinessEvaluationRecordMapper.to_row(active),),
    )

    owned = readiness_repository(session).require_owned_live_claim_for_update(
        EVALUATION_ID,
        LEASE_EXPIRES_AT - timedelta(seconds=1),
    )

    assert owned == active
    assert owned.operational_profile_id == OPERATIONAL_PROFILE_ID
    assert owned.operational_profile_version == OTHER_PROFILE_VERSION
    assert session.added == []
    assert "update" not in statement_kinds(session)
    assert_no_transaction_control(session)


@pytest.mark.parametrize(
    ("existing", "now"),
    (
        (None, STARTED_AT),
        (readiness_evaluation(status=ReadinessEvaluationStatus.COMPLETED), STARTED_AT),
        (readiness_evaluation(status=ReadinessEvaluationStatus.ABANDONED), STARTED_AT),
        (readiness_evaluation(), LEASE_EXPIRES_AT),
    ),
)
def test_require_owned_live_readiness_claim_rejects_missing_terminal_or_expired(
    existing: ReadinessEvaluationRecord | None,
    now: datetime,
) -> None:
    session = RecordingSession(
        scalar_results=(
            (ReadinessEvaluationRecordMapper.to_row(existing),)
            if existing is not None
            else (None,)
        ),
    )

    with pytest.raises(ClaimUnavailableError) as captured:
        readiness_repository(session).require_owned_live_claim_for_update(
            EVALUATION_ID,
            now,
        )

    assert_rejection(captured.value, READYNESS_CLAIM_UNAVAILABLE_MESSAGE)
    assert session.scalar_statements[0]._for_update_arg is not None


def test_readiness_report_owns_evidence_and_checks_require_explicit_report_id(
) -> None:
    repository = readiness_repository(RecordingSession())

    repository.add_report(REPORT)
    repository.add_checks(REPORT.report_id, REPORT.checks)

    session = repository._session
    report_inserts = [
        statement
        for statement in session.inserted
        if statement.table.name == "readiness_reports"
    ]
    assert len(report_inserts) == 1
    report_parameters = report_inserts[0].compile(
        dialect=postgresql.dialect(),
    ).params
    assert report_parameters["report_id"] == REPORT.report_id
    assert report_parameters["evidence"] == (
        OperationalReadinessReportMapper.to_row(REPORT)[0].evidence
    )
    check_inserts = [
        statement
        for statement in session.inserted
        if statement.table.name == "readiness_checks"
    ]
    assert len(check_inserts) == len(REPORT.checks)
    check_parameters = [
        statement.compile(dialect=postgresql.dialect()).params
        for statement in check_inserts
    ]
    assert {parameters["report_id"] for parameters in check_parameters} == {
        REPORT.report_id,
    }
    assert {parameters["check_id"] for parameters in check_parameters} == {
        check.check_id for check in REPORT.checks
    }
    assert not hasattr(repository, "_current_report_id")
    assert not hasattr(repository, "add_evidence")
    assert_no_transaction_control(session)


def test_readiness_add_report_append_only_retry_matrix() -> None:
    new_session = RecordingSession()
    readiness_repository(new_session).add_report(REPORT)
    assert new_session.added == []
    assert [statement.table.name for statement in new_session.inserted] == [
        "readiness_reports",
    ]

    persisted = OperationalReadinessReportMapper.to_row(REPORT)[0]
    identical_session = RecordingSession(scalar_results=(persisted,), rowcount=0)
    persisted_before = row_values(persisted)
    readiness_repository(identical_session).add_report(REPORT)
    assert identical_session.added == []
    assert row_values(persisted) == persisted_before

    divergent_report = REPORT.model_copy(
        update={"warnings": ("configuration_integrity",)},
    )
    divergent_session = RecordingSession(scalar_results=(persisted,), rowcount=0)
    with pytest.raises(AppendOnlyConflictError) as captured:
        readiness_repository(divergent_session).add_report(divergent_report)

    assert str(captured.value) == "readiness report content conflict"
    assert divergent_session.added == []
    assert row_values(persisted) == persisted_before


def test_readiness_add_report_uses_conflict_safe_insert_before_read() -> None:
    session = RecordingSession()

    readiness_repository(session).add_report(REPORT)

    assert session.scalar_statements == []
    assert session.added == []
    assert len(session.inserted) == 1
    insert = session.inserted[0]
    assert insert.table.name == "readiness_reports"
    assert "ON CONFLICT DO NOTHING" in str(
        insert.compile(dialect=postgresql.dialect()),
    )
    assert session.commits == 0


def test_readiness_add_checks_append_only_retry_matrix_per_check() -> None:
    check = REPORT.checks[0]
    persisted = ReadinessCheckMapper.to_row(check, report_id=REPORT.report_id)
    divergent_check = readiness_check(
        check.check_id,
        status=ReadinessCheckStatus.FAIL,
    )

    new_session = RecordingSession()
    readiness_repository(new_session).add_checks(REPORT.report_id, (check,))
    assert new_session.added == []
    assert [statement.table.name for statement in new_session.inserted] == [
        "readiness_checks",
    ]

    identical_session = RecordingSession(scalar_results=(persisted,), rowcount=0)
    persisted_before = row_values(persisted)
    readiness_repository(identical_session).add_checks(REPORT.report_id, (check,))
    assert identical_session.added == []
    assert row_values(persisted) == persisted_before

    divergent_session = RecordingSession(scalar_results=(persisted,), rowcount=0)
    with pytest.raises(AppendOnlyConflictError) as captured:
        readiness_repository(divergent_session).add_checks(
            REPORT.report_id,
            (divergent_check,),
        )

    assert str(captured.value) == "readiness check content conflict"
    assert divergent_session.added == []
    assert row_values(persisted) == persisted_before


def test_readiness_add_checks_uses_conflict_safe_insert_before_read() -> None:
    check = REPORT.checks[0]
    session = RecordingSession()

    readiness_repository(session).add_checks(REPORT.report_id, (check,))

    assert session.scalar_statements == []
    assert session.added == []
    assert len(session.inserted) == 1
    insert = session.inserted[0]
    assert insert.table.name == "readiness_checks"
    assert "ON CONFLICT DO NOTHING" in str(
        insert.compile(dialect=postgresql.dialect()),
    )
    assert session.commits == 0


def test_readiness_add_checks_uses_the_explicit_mapper_with_report_id_kwarg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []
    patch_mapper(monkeypatch, ReadinessCheckMapper, "to_row", seen)
    session = RecordingSession(scalar_results=(None,) * len(REPORT.checks))

    readiness_repository(session).add_checks(REPORT.report_id, REPORT.checks)

    assert seen == list(REPORT.checks)


def test_readiness_get_returns_the_report_with_checks_in_canonical_order() -> None:
    report_row, check_rows = OperationalReadinessReportMapper.to_row(REPORT)
    session = RecordingSession(
        scalar_results=(report_row,),
        scalars_results=check_rows,
    )

    loaded = readiness_repository(session).get(REPORT.report_id)

    assert loaded == REPORT
    assert [check.check_id for check in loaded.checks] == sorted(
        check.check_id for check in REPORT.checks
    )
    assert_no_transaction_control(session)


def test_readiness_exists_reports_whether_the_report_row_is_present() -> None:
    present = RecordingSession(scalar_results=(1,))
    absent = RecordingSession(scalar_results=(None,))

    assert readiness_repository(present).exists(REPORT.report_id) is True
    assert readiness_repository(absent).exists(REPORT.report_id) is False


def test_readiness_complete_links_the_report_id_and_advances_one_revision(
) -> None:
    locked = readiness_evaluation(
        status=ReadinessEvaluationStatus.RUNNING,
        revision=1,
    )
    session = RecordingSession(rowcount=1)

    completed = readiness_repository(session).complete(locked, REPORT)

    assert completed.readiness_run_id == EVALUATION_ID
    assert completed.report_id == REPORT.report_id
    assert completed.status is ReadinessEvaluationStatus.COMPLETED
    assert completed.completed_at is not None
    assert completed.revision == locked.revision + 1
    assert "update" in statement_kinds(session)


## Ready Gate — Task 4

DECISION_ID = UUID("00000000-0000-0000-0000-000000000931")
TRANSITION_ID_A = UUID("00000000-0000-0000-0000-000000000932")
TRANSITION_ID_B = UUID("00000000-0000-0000-0000-000000000933")


def gate_decision() -> ReadyGateDecision:
    """Build one GRANTED decision consuming the shared readiness report."""
    return ReadyGateDecision(
        decision_id=DECISION_ID,
        report_id=REPORT_ID,
        system_identity_id=SYSTEM_IDENTITY_ID,
        worker_id=WORKER_ID,
        outcome=ReadyGateOutcome.GRANTED,
        decided_at=NOW,
        policy_version=PROFILE_VERSION,
        operational_profile_id=OPERATIONAL_PROFILE_ID,
        operational_profile_version=OTHER_PROFILE_VERSION,
        reason_codes=(),
        evidence_reference=PROVIDER_A,
        provenance=PROVENANCE,
    )


def transition_record(
    *,
    transition_id: UUID = TRANSITION_ID_A,
    status: ReadyTransitionStatus = ReadyTransitionStatus.PENDING,
    created_at: datetime = NOW,
    revision: int = 1,
) -> ReadyTransitionRecord:
    """Build one versioned INITIALIZING -> READY transition contract."""
    return ReadyTransitionRecord(
        transition_id=transition_id,
        decision_id=DECISION_ID,
        report_id=REPORT_ID,
        from_state=SystemState.INITIALIZING,
        to_state=SystemState.READY,
        status=status,
        created_at=created_at,
        updated_at=created_at,
        failure_code=None,
        revision=revision,
        provenance=PROVENANCE,
    )

def test_ready_gate_add_decision_append_only_retry_matrix() -> None:
    new_session = RecordingSession()
    ready_gate_repository(new_session).add_decision(gate_decision())
    assert new_session.added == []
    assert [statement.table.name for statement in new_session.inserted] == [
        "ready_gate_decisions",
    ]

    persisted = ReadyGateDecisionMapper.to_row(gate_decision())
    identical_session = RecordingSession(scalar_results=(persisted,), rowcount=0)
    persisted_before = row_values(persisted)
    ready_gate_repository(identical_session).add_decision(gate_decision())
    assert identical_session.added == []
    assert row_values(persisted) == persisted_before

    divergent = gate_decision().model_copy(
        update={
            "outcome": ReadyGateOutcome.DENIED,
            "reason_codes": (GateDenialCode.REPORT_EXPIRED,),
        },
    )
    divergent_session = RecordingSession(scalar_results=(persisted,), rowcount=0)
    with pytest.raises(AppendOnlyConflictError) as captured:
        ready_gate_repository(divergent_session).add_decision(divergent)

    assert str(captured.value) == "ready gate decision content conflict"
    assert divergent_session.added == []
    assert row_values(persisted) == persisted_before
    assert_no_transaction_control(divergent_session)


def test_ready_gate_add_decision_uses_the_explicit_mapper_for_a_new_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mapped: list[object] = []
    loaded: list[object] = []
    patch_mapper(monkeypatch, ReadyGateDecisionMapper, "to_row", mapped)
    patch_mapper(monkeypatch, ReadyGateDecisionMapper, "from_row", loaded)
    session = RecordingSession()

    ready_gate_repository(session).add_decision(gate_decision())

    assert mapped == [gate_decision()]
    assert loaded == []


def test_ready_gate_add_decision_uses_the_explicit_mapper_for_an_existing_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = ReadyGateDecisionMapper.to_row(gate_decision())
    mapped: list[object] = []
    loaded: list[object] = []
    patch_mapper(monkeypatch, ReadyGateDecisionMapper, "to_row", mapped)
    patch_mapper(monkeypatch, ReadyGateDecisionMapper, "from_row", loaded)
    session = RecordingSession(scalar_results=(existing,), rowcount=0)

    ready_gate_repository(session).add_decision(gate_decision())

    assert loaded == [existing]
    assert mapped == [gate_decision()]
    assert session.added == []


def test_ready_gate_get_decision_returns_the_domain_contract() -> None:
    session = RecordingSession(
        scalar_results=(ReadyGateDecisionMapper.to_row(gate_decision()),),
    )
    decision = ready_gate_repository(session).get_decision(DECISION_ID)
    assert decision == gate_decision()
    assert isinstance(decision, ReadyGateDecision)
    assert not isinstance(decision, ReadyGateDecisionRow)
    assert isinstance(decision.provenance, tuple)
    assert statement_kinds(session) == ["select"]
    assert_no_transaction_control(session)


def test_ready_gate_get_decision_returns_none_when_absent() -> None:
    session = RecordingSession(scalar_results=(None,))
    assert ready_gate_repository(session).get_decision(DECISION_ID) is None
    assert_no_transaction_control(session)


def ready_gate_repository(session: RecordingSession) -> object:
    """Build the ready gate adapter over a duck-typed session double."""
    return repositories.SqlReadyGateRepository(session)  # type: ignore[attr-defined]


def test_ready_gate_add_decision_inserts_a_new_identity_once() -> None:
    session = RecordingSession()
    ready_gate_repository(session).add_decision(gate_decision())

    assert session.added == []
    assert len(session.inserted) == 1
    assert session.inserted[0].table.name == "ready_gate_decisions"
    assert statement_kinds(session) == ["insert"]
    assert session.deleted == []
    assert_no_transaction_control(session)


def test_ready_gate_add_decision_uses_conflict_safe_insert_before_read() -> None:
    session = RecordingSession()

    ready_gate_repository(session).add_decision(gate_decision())

    assert session.scalar_statements == []
    assert session.added == []
    assert len(session.inserted) == 1
    insert = session.inserted[0]
    assert insert.table.name == "ready_gate_decisions"
    assert "ON CONFLICT DO NOTHING" in str(
        insert.compile(dialect=postgresql.dialect()),
    )
    assert session.commits == 0

def test_ready_gate_add_transition_persists_the_mapped_row_and_returns_the_contract() -> None:
    record = transition_record()
    session = RecordingSession()

    added = ready_gate_repository(session).add_transition(record)

    assert added == record
    assert isinstance(added, ReadyTransitionRecord)
    assert len(session.added) == 1
    assert isinstance(session.added[0], ReadyTransitionRecordRow)
    assert row_values(session.added[0]) == row_values(
        ReadyTransitionRecordMapper.to_row(record),
    )
    assert statement_kinds(session) == []
    assert session.deleted == []
    assert_no_transaction_control(session)


def test_ready_gate_get_transition_returns_the_domain_contract() -> None:
    session = RecordingSession(
        scalar_results=(ReadyTransitionRecordMapper.to_row(transition_record()),),
    )
    record = ready_gate_repository(session).get_transition(TRANSITION_ID_A)
    assert record == transition_record()
    assert isinstance(record, ReadyTransitionRecord)
    assert not isinstance(record, ReadyTransitionRecordRow)
    assert statement_kinds(session) == ["select"]
    assert_no_transaction_control(session)


def test_ready_gate_get_transition_returns_none_when_absent() -> None:
    session = RecordingSession(scalar_results=(None,))
    assert ready_gate_repository(session).get_transition(TRANSITION_ID_A) is None
    assert_no_transaction_control(session)


def test_ready_gate_require_raises_a_stable_missing_record_error() -> None:
    session = RecordingSession(scalar_results=(None,))
    with pytest.raises(OperationalPersistenceError) as captured:
        ready_gate_repository(session).require(TRANSITION_ID_A)

    assert not isinstance(captured.value, OptimisticConcurrencyError)
    assert not isinstance(captured.value, AppendOnlyConflictError)
    assert_error_is_sanitized(captured.value)

def test_ready_gate_list_pending_scopes_only_the_pending_pair() -> None:
    session = RecordingSession(scalars_results=())
    ready_gate_repository(session).list_pending(SYSTEM_IDENTITY_ID, WORKER_ID)

    assert where_values(session.scalars_statements[0]) == {
        "system_identity_id": SYSTEM_IDENTITY_ID,
        "worker_id": WORKER_ID,
        "status": ReadyTransitionStatus.PENDING,
    }
    assert statement_kinds(session) == ["select"]
    assert_no_transaction_control(session)


def test_ready_gate_list_pending_orders_created_at_then_transition_id() -> None:
    session = RecordingSession(scalars_results=())
    ready_gate_repository(session).list_pending(SYSTEM_IDENTITY_ID, WORKER_ID)

    statement = session.scalars_statements[0]
    assert [clause.name for clause in statement._order_by_clauses] == [
        "created_at",
        "transition_id",
    ]


def test_ready_gate_list_pending_is_deterministically_ordered() -> None:
    transition_a = transition_record(transition_id=TRANSITION_ID_A)
    transition_b = transition_record(
        transition_id=TRANSITION_ID_B,
        created_at=NOW + timedelta(seconds=1),
    )
    row_b = ReadyTransitionRecordMapper.to_row(transition_b)
    row_a = ReadyTransitionRecordMapper.to_row(transition_a)
    session = RecordingSession(scalars_results=(row_b, row_a))

    assert ready_gate_repository(session).list_pending(
        SYSTEM_IDENTITY_ID,
        WORKER_ID,
    ) == (transition_a, transition_b)


def test_ready_gate_list_pending_materializes_rows_before_returning_them() -> None:
    row_a = ReadyTransitionRecordMapper.to_row(
        transition_record(transition_id=TRANSITION_ID_A),
    )
    row_b = ReadyTransitionRecordMapper.to_row(
        transition_record(transition_id=TRANSITION_ID_B),
    )
    session = RecordingSession(scalars_results=(row_a, row_b))

    records = ready_gate_repository(session).list_pending(
        SYSTEM_IDENTITY_ID,
        WORKER_ID,
    )

    row_a.status = ReadyTransitionStatus.APPLIED
    assert records[0].status is ReadyTransitionStatus.PENDING
    assert isinstance(records[0].provenance, tuple)
    assert [record.transition_id for record in records] == [
        TRANSITION_ID_A,
        TRANSITION_ID_B,
    ]


def test_ready_gate_list_pending_maps_every_row_through_the_explicit_mapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []
    patch_mapper(monkeypatch, ReadyTransitionRecordMapper, "from_row", seen)
    row_a = ReadyTransitionRecordMapper.to_row(
        transition_record(transition_id=TRANSITION_ID_A),
    )
    row_b = ReadyTransitionRecordMapper.to_row(
        transition_record(transition_id=TRANSITION_ID_B),
    )
    session = RecordingSession(scalars_results=(row_b, row_a))

    ready_gate_repository(session).list_pending(SYSTEM_IDENTITY_ID, WORKER_ID)

    assert seen == [row_b, row_a]

def test_ready_gate_put_transition_conditions_a_single_update_on_the_expected_revision() -> None:
    applied = transition_record(
        transition_id=TRANSITION_ID_A,
        status=ReadyTransitionStatus.APPLIED,
        revision=3,
    )
    session = RecordingSession(rowcount=1)

    updated = ready_gate_repository(session).put_transition(
        applied,
        expected_revision=3,
    )

    assert statement_kinds(session) == ["update"]
    assert session.scalar_statements == []
    statement = session.statements[0]
    assert where_values(statement) == {
        "transition_id": TRANSITION_ID_A,
        "revision": 3,
    }
    assert update_values(statement)["revision"] == 4
    assert updated.revision == 4
    assert updated == applied.model_copy(update={"revision": 4})
    assert len(session.statements) == 1
    assert_no_transaction_control(session)


def test_ready_gate_put_transition_zero_rows_raises_without_retry_or_overwrite() -> None:
    session = RecordingSession(rowcount=0)

    with pytest.raises(OptimisticConcurrencyError) as captured:
        ready_gate_repository(session).put_transition(
            transition_record(revision=3),
            expected_revision=3,
        )

    assert_error_is_sanitized(captured.value)
    assert len(session.statements) == 1
    assert session.added == []
    assert_no_transaction_control(session)


## Operational Audit — Task 5

AUDIT_ID_A = UUID("00000000-0000-0000-0000-000000000941")
AUDIT_ID_B = UUID("00000000-0000-0000-0000-000000000942")
CORRELATION_ID = UUID("00000000-0000-0000-0000-000000000943")
CAUSATION_ID = UUID("00000000-0000-0000-0000-000000000944")


def audit_repository(session: RecordingSession) -> object:
    """Build the Task 5 adapter; the class is not implemented yet (RED)."""
    return repositories.SqlOperationalAuditRepository(session)  # type: ignore[attr-defined]


def audit_record(
    *,
    audit_id: UUID = AUDIT_ID_A,
    occurred_at: datetime = NOW,
) -> OperationalAuditRecord:
    """Build one canonical READY_GATE_GRANTED audit fact (closed contract)."""
    return OperationalAuditRecord(
        audit_id=audit_id,
        event_type=OperationalAuditEventType.READY_GATE_GRANTED,
        code=OperationalAuditCode.GATE_GRANTED,
        occurred_at=occurred_at,
        system_identity_id=SYSTEM_IDENTITY_ID,
        worker_id=WORKER_ID,
        report_id=REPORT_ID,
        decision_id=DECISION_ID,
        transition_id=TRANSITION_ID_A,
        capability_id=None,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
        evidence_reference=PROVIDER_A,
        provenance=PROVENANCE,
    )


def revocation_cleared_record(*, audit_id: UUID = AUDIT_ID_B) -> OperationalAuditRecord:
    """Build one canonical CAPABILITY_REVOCATION_CLEARED audit fact."""
    return OperationalAuditRecord(
        audit_id=audit_id,
        event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
        code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED,
        occurred_at=NOW,
        system_identity_id=SYSTEM_IDENTITY_ID,
        worker_id=WORKER_ID,
        report_id=None,
        decision_id=None,
        transition_id=None,
        capability_id=CAPABILITY_ID_A,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
        evidence_reference=None,
        provenance=PROVENANCE,
    )


def test_audit_append_inserts_once_for_a_new_audit_id() -> None:
    record = audit_record()
    session = RecordingSession()

    audit_repository(session).append(record)

    assert session.added == []
    assert len(session.inserted) == 1
    compiled = session.inserted[0].compile(dialect=postgresql.dialect())
    assert "ON CONFLICT DO NOTHING" in str(compiled)
    assert compiled.params == row_values(OperationalAuditMapper.to_row(record))
    assert statement_kinds(session) == ["insert"]
    assert session.deleted == []
    assert_no_transaction_control(session)


def test_audit_append_identical_retry_is_a_noop_without_mutation() -> None:
    persisted = OperationalAuditMapper.to_row(audit_record())
    persisted_before = row_values(persisted)
    session = RecordingSession(rowcount=0, scalar_results=(persisted,))

    assert audit_repository(session).append(audit_record()) is None

    assert session.added == []
    assert len(session.inserted) == 1
    assert session.deleted == []
    assert row_values(persisted) == persisted_before
    assert_no_transaction_control(session)


def test_audit_append_divergent_retry_conflicts_and_keeps_the_original_row() -> None:
    persisted = OperationalAuditMapper.to_row(audit_record())
    persisted_before = row_values(persisted)
    divergent = audit_record(occurred_at=NOW + timedelta(seconds=1))
    session = RecordingSession(rowcount=0, scalar_results=(persisted,))

    with pytest.raises(AppendOnlyConflictError) as captured:
        audit_repository(session).append(divergent)

    assert session.added == []
    assert len(session.inserted) == 1
    assert session.deleted == []
    assert row_values(persisted) == persisted_before
    assert "update" not in statement_kinds(session)
    assert_no_transaction_control(session)


def test_audit_get_returns_the_domain_contract_when_present() -> None:
    record = audit_record()
    session = RecordingSession(
        scalar_results=(OperationalAuditMapper.to_row(record),),
    )

    loaded = audit_repository(session).get(AUDIT_ID_A)

    assert loaded == record
    assert isinstance(loaded, OperationalAuditRecord)
    assert not isinstance(loaded, OperationalAuditRecordRow)
    assert isinstance(loaded.provenance, tuple)
    assert where_values(session.scalar_statements[0]) == {"audit_id": AUDIT_ID_A}
    assert statement_kinds(session) == ["select"]
    assert_no_transaction_control(session)


def test_audit_get_returns_none_when_absent() -> None:
    session = RecordingSession(scalar_results=(None,))

    assert audit_repository(session).get(AUDIT_ID_A) is None
    assert_no_transaction_control(session)


def test_audit_query_combines_all_typed_filters_with_and() -> None:
    record = revocation_cleared_record()
    session = RecordingSession(
        scalars_results=(OperationalAuditMapper.to_row(record),),
    )

    records = audit_repository(session).query(
        event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
        code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED,
        system_identity_id=SYSTEM_IDENTITY_ID,
        worker_id=WORKER_ID,
        correlation_id=CORRELATION_ID,
        capability_id=CAPABILITY_ID_A,
    )

    assert records == (record,)
    assert where_values(session.scalars_statements[0]) == {
        "event_type": OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
        "code": OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED,
        "system_identity_id": SYSTEM_IDENTITY_ID,
        "worker_id": WORKER_ID,
        "correlation_id": CORRELATION_ID,
        "capability_id": CAPABILITY_ID_A,
    }
    assert statement_kinds(session) == ["select"]
    assert_no_transaction_control(session)


def test_audit_query_omits_none_filters_and_returns_an_empty_tuple() -> None:
    session = RecordingSession(scalars_results=())

    records = audit_repository(session).query()

    assert records == ()
    assert where_values(session.scalars_statements[0]) == {}
    assert_no_transaction_control(session)


def test_audit_query_orders_occurred_at_then_audit_id() -> None:
    session = RecordingSession(scalars_results=())

    audit_repository(session).query(
        event_type=OperationalAuditEventType.READY_GATE_GRANTED,
    )

    assert [clause.name for clause in session.scalars_statements[0]._order_by_clauses] == [
        "occurred_at",
        "audit_id",
    ]


def test_audit_query_is_deterministically_ordered_when_rows_arrive_inverted() -> None:
    record_a = audit_record()
    record_b = audit_record(audit_id=AUDIT_ID_B)
    row_b = OperationalAuditMapper.to_row(record_b)
    row_a = OperationalAuditMapper.to_row(record_a)
    session = RecordingSession(scalars_results=(row_b, row_a))

    records = audit_repository(session).query()

    assert records == (record_a, record_b)


def test_audit_query_materializes_rows_before_returning_them() -> None:
    record_a = audit_record()
    record_b = revocation_cleared_record()
    row_a = OperationalAuditMapper.to_row(record_a)
    row_b = OperationalAuditMapper.to_row(record_b)
    session = RecordingSession(scalars_results=(row_a, row_b))

    records = audit_repository(session).query()

    row_a.event_type = OperationalAuditEventType.READY_GATE_DENIED
    assert records[0].event_type is OperationalAuditEventType.READY_GATE_GRANTED
    assert records == (record_a, record_b)
    assert all(isinstance(record.provenance, tuple) for record in records)


def test_audit_query_maps_every_row_through_the_explicit_mapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []
    patch_mapper(monkeypatch, OperationalAuditMapper, "from_row", seen)
    row_a = OperationalAuditMapper.to_row(audit_record())
    row_b = OperationalAuditMapper.to_row(audit_record(audit_id=AUDIT_ID_B))
    session = RecordingSession(scalars_results=(row_b, row_a))

    audit_repository(session).query()

    assert seen == [row_b, row_a]


## Task 7 — Mapper Failure Sanitization and Forbidden Infrastructure Guards

NAIVE_UTC_VIOLATION = datetime(2026, 9, 20, 12, 0, tzinfo=timezone(timedelta(hours=2)))
LOCK_ROW = ReadinessClaimLockRow(
    system_identity_id=SYSTEM_IDENTITY_ID,
    worker_id=WORKER_ID,
)


def _failing_to_row(contract: object) -> object:
    """Replace any ``to_row`` mapper with this failure under monkeypatch."""
    raise ValueError(DRIVER_TEXT)


TO_ROW_FAILURE_CASES = (
    (
        "probe-result",
        ProbeResultMapper,
        "probe result mapping failed",
        lambda: RecordingSession(),
        lambda session: qualification_repository(session).add_results(
            (probe_result(),),
        ),
    ),
    (
        "qualification-complete",
        QualificationRunMapper,
        "qualification run mapping failed",
        lambda: RecordingSession(),
        lambda session: qualification_repository(session).complete(
            qualification_run(
                status=QualificationRunStatus.COMPLETED,
                completed_at=STARTED_AT,
            ),
            (probe_result(),),
        ),
    ),
    (
        "readiness-claim",
        ReadinessEvaluationRecordMapper,
        "readiness evaluation mapping failed",
        lambda: RecordingSession(scalar_results=(LOCK_ROW, None)),
        lambda session: readiness_claim(readiness_repository(session)),
    ),
    (
        "readiness-report",
        OperationalReadinessReportMapper,
        "readiness report mapping failed",
        lambda: RecordingSession(),
        lambda session: readiness_repository(session).add_report(REPORT),
    ),
    (
        "readiness-check",
        ReadinessCheckMapper,
        "readiness check mapping failed",
        lambda: RecordingSession(),
        lambda session: readiness_repository(session).add_checks(
            REPORT.report_id,
            REPORT.checks,
        ),
    ),
    (
        "ready-gate-decision",
        ReadyGateDecisionMapper,
        "ready gate decision mapping failed",
        lambda: RecordingSession(),
        lambda session: ready_gate_repository(session).add_decision(gate_decision()),
    ),
    (
        "ready-gate-transition",
        ReadyTransitionRecordMapper,
        "ready gate transition mapping failed",
        lambda: RecordingSession(),
        lambda session: ready_gate_repository(session).add_transition(
            transition_record(),
        ),
    ),
    (
        "operational-audit",
        OperationalAuditMapper,
        "operational audit record mapping failed",
        lambda: RecordingSession(),
        lambda session: audit_repository(session).append(audit_record()),
    ),
)


@pytest.mark.parametrize(
    ("name", "mapper", "expected_message", "new_session", "invoke"),
    TO_ROW_FAILURE_CASES,
    ids=[case[0] for case in TO_ROW_FAILURE_CASES],
)
def test_mapper_to_row_failures_are_sanitized_for_every_persisted_family(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    mapper: object,
    expected_message: str,
    new_session: Callable[[], RecordingSession],
    invoke: Callable[[RecordingSession], object],
) -> None:
    monkeypatch.setattr(mapper, "to_row", staticmethod(_failing_to_row))
    session = new_session()

    with pytest.raises(OperationalPersistenceError) as captured:
        invoke(session)

    assert str(captured.value) == expected_message, name
    assert_error_is_sanitized(captured.value)
    assert session.added == [], name
    assert session.deleted == [], name


def _malformed_capability_record_observed_at(
) -> tuple[RecordingSession, Callable[[], object]]:
    malformed = CapabilityRecordMapper.to_row(RECORD_A)
    malformed.observed_at = NAIVE_UTC_VIOLATION
    session = RecordingSession(scalar_results=(malformed,), rowcount=0)
    return session, lambda: repository_for(session).require(KEY_A)


def _malformed_capability_assessment_probe_ids(
) -> tuple[RecordingSession, Callable[[], object]]:
    malformed = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    malformed.probe_result_ids = [DRIVER_TEXT]
    session = RecordingSession(scalar_results=(malformed,), rowcount=0)
    return session, lambda: repository_for(session).add_assessment(ASSESSMENT)


def _malformed_qualification_run_probe_ids(
) -> tuple[RecordingSession, Callable[[], object]]:
    malformed = QualificationRunMapper.to_row(qualification_run())
    malformed.probe_result_ids = [DRIVER_TEXT]
    session = RecordingSession(scalar_results=(malformed,))
    return session, lambda: qualification_repository(
        session,
    ).require_owned_live_run_for_update(RUN_ID, STARTED_AT)


def _malformed_probe_result_outcome(
) -> tuple[RecordingSession, Callable[[], object]]:
    malformed = ProbeResultMapper.to_row(probe_result())
    malformed.outcome = DRIVER_TEXT
    session = RecordingSession(scalar_results=(malformed,), rowcount=0)
    return session, lambda: qualification_repository(session).add_results(
        (probe_result(),),
    )


def _malformed_readiness_evaluation_report_id(
) -> tuple[RecordingSession, Callable[[], object]]:
    malformed = ReadinessEvaluationRecordMapper.to_row(readiness_evaluation())
    malformed.report_id = DRIVER_TEXT
    session = RecordingSession(scalar_results=(malformed,))
    return session, lambda: readiness_repository(
        session,
    ).require_owned_live_claim_for_update(EVALUATION_ID, STARTED_AT)


def _malformed_readiness_report_evidence(
) -> tuple[RecordingSession, Callable[[], object]]:
    report_row, check_rows = OperationalReadinessReportMapper.to_row(REPORT)
    report_row.evidence = DRIVER_TEXT
    session = RecordingSession(
        scalar_results=(report_row,),
        scalars_results=check_rows,
    )
    return session, lambda: readiness_repository(session).get(REPORT.report_id)


def _malformed_readiness_check_status(
) -> tuple[RecordingSession, Callable[[], object]]:
    report_row, check_rows = OperationalReadinessReportMapper.to_row(REPORT)
    check_rows[0].status = DRIVER_TEXT
    session = RecordingSession(
        scalar_results=(report_row,),
        scalars_results=check_rows,
    )
    return session, lambda: readiness_repository(session).get(REPORT.report_id)


def _malformed_readiness_check_evidence(
) -> tuple[RecordingSession, Callable[[], object]]:
    malformed = ReadinessCheckMapper.to_row(REPORT.checks[0], report_id=REPORT.report_id)
    malformed.evidence = DRIVER_TEXT
    session = RecordingSession(scalar_results=(malformed,), rowcount=0)
    return session, lambda: readiness_repository(session).add_checks(
        REPORT.report_id,
        (REPORT.checks[0],),
    )


def _malformed_ready_gate_decision_reason_codes(
) -> tuple[RecordingSession, Callable[[], object]]:
    malformed = ReadyGateDecisionMapper.to_row(gate_decision())
    malformed.reason_codes = [DRIVER_TEXT]
    session = RecordingSession(scalar_results=(malformed,))
    return session, lambda: ready_gate_repository(session).get_decision(DECISION_ID)


def _malformed_ready_gate_transition_revision(
) -> tuple[RecordingSession, Callable[[], object]]:
    malformed = ReadyTransitionRecordMapper.to_row(transition_record())
    malformed.revision = DRIVER_TEXT
    session = RecordingSession(scalar_results=(malformed,))
    return session, lambda: ready_gate_repository(session).get_transition(
        TRANSITION_ID_A,
    )


def _malformed_operational_audit_provenance(
) -> tuple[RecordingSession, Callable[[], object]]:
    malformed = OperationalAuditMapper.to_row(audit_record())
    malformed.provenance = DRIVER_TEXT
    session = RecordingSession(scalar_results=(malformed,))
    return session, lambda: audit_repository(session).get(AUDIT_ID_A)


MALFORMED_PERSISTED_ROW_CASES = (
    (
        "capability-record-observed-at",
        "capability record mapping failed",
        _malformed_capability_record_observed_at,
    ),
    (
        "capability-assessment-probe-ids",
        "capability assessment mapping failed",
        _malformed_capability_assessment_probe_ids,
    ),
    (
        "qualification-run-probe-ids",
        "qualification run mapping failed",
        _malformed_qualification_run_probe_ids,
    ),
    (
        "probe-result-outcome",
        "probe result mapping failed",
        _malformed_probe_result_outcome,
    ),
    (
        "readiness-evaluation-report-id",
        "readiness evaluation mapping failed",
        _malformed_readiness_evaluation_report_id,
    ),
    (
        "readiness-report-evidence",
        "readiness report mapping failed",
        _malformed_readiness_report_evidence,
    ),
    (
        "readiness-report-check-status",
        "readiness report mapping failed",
        _malformed_readiness_check_status,
    ),
    (
        "readiness-check-evidence",
        "readiness check mapping failed",
        _malformed_readiness_check_evidence,
    ),
    (
        "ready-gate-decision-reason-codes",
        "ready gate decision mapping failed",
        _malformed_ready_gate_decision_reason_codes,
    ),
    (
        "ready-gate-transition-revision",
        "ready gate transition mapping failed",
        _malformed_ready_gate_transition_revision,
    ),
    (
        "operational-audit-provenance",
        "operational audit record mapping failed",
        _malformed_operational_audit_provenance,
    ),
)


@pytest.mark.parametrize(
    ("name", "expected_message", "malformed_case"),
    MALFORMED_PERSISTED_ROW_CASES,
    ids=[case[0] for case in MALFORMED_PERSISTED_ROW_CASES],
)
def test_persisted_mapper_malformed_rows_are_sanitized_across_families(
    name: str,
    expected_message: str,
    malformed_case: Callable[[], tuple[RecordingSession, Callable[[], object]]],
) -> None:
    session, invoke = malformed_case()

    with pytest.raises(OperationalPersistenceError) as captured:
        invoke()

    assert str(captured.value) == expected_message, name
    assert_error_is_sanitized(captured.value)
    assert session.added == [], name
    assert session.deleted == [], name


def _claim_lock_write_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[RecordingSession, Callable[[], object]]:
    del monkeypatch
    session = RecordingSession(
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("execute",),
    )
    return session, lambda: readiness_claim(readiness_repository(session))


def _claim_lock_read_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[RecordingSession, Callable[[], object]]:
    del monkeypatch
    session = RecordingSession(
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("scalar",),
    )
    return session, lambda: readiness_claim(readiness_repository(session))


def _claim_evaluation_read_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[RecordingSession, Callable[[], object]]:
    del monkeypatch
    session = RecordingSession(
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("scalar",),
    )
    return session, lambda: readiness_repository(
        session,
    ).require_owned_live_claim_for_update(EVALUATION_ID, STARTED_AT)


def _claim_evaluation_write_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[RecordingSession, Callable[[], object]]:
    del monkeypatch
    session = RecordingSession(
        scalar_results=(LOCK_ROW, None),
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("add",),
    )
    return session, lambda: readiness_claim(readiness_repository(session))


def _claim_mapping_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[RecordingSession, Callable[[], object]]:
    monkeypatch.setattr(
        ReadinessEvaluationRecordMapper,
        "to_row",
        staticmethod(_failing_to_row),
    )
    session = RecordingSession(scalar_results=(LOCK_ROW, None))
    return session, lambda: readiness_claim(readiness_repository(session))


READINESS_CLAIM_FAILURE_CASES = (
    (
        "lock-write",
        "readiness claim lock write failed",
        _claim_lock_write_failure,
    ),
    (
        "lock-read",
        "readiness claim lock write failed",
        _claim_lock_read_failure,
    ),
    (
        "evaluation-read",
        "readiness evaluation read failed",
        _claim_evaluation_read_failure,
    ),
    (
        "evaluation-write",
        "readiness evaluation write failed",
        _claim_evaluation_write_failure,
    ),
    (
        "claim-mapping",
        "readiness evaluation mapping failed",
        _claim_mapping_failure,
    ),
)


@pytest.mark.parametrize(
    ("name", "expected_message", "failure_case"),
    READINESS_CLAIM_FAILURE_CASES,
    ids=[case[0] for case in READINESS_CLAIM_FAILURE_CASES],
)
def test_readiness_claim_failures_are_sanitized_at_the_claim_boundary(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    expected_message: str,
    failure_case: Callable[
        [pytest.MonkeyPatch],
        tuple[RecordingSession, Callable[[], object]],
    ],
) -> None:
    session, invoke = failure_case(monkeypatch)

    with pytest.raises(OperationalPersistenceError) as captured:
        invoke()

    assert str(captured.value) == expected_message, name
    assert_error_is_sanitized(captured.value)
    assert session.added == [], name


@pytest.mark.parametrize(
    "error_type",
    (OptimisticConcurrencyError, ClaimUnavailableError, AppendOnlyConflictError),
)
@pytest.mark.parametrize(
    ("name", "invoke"),
    (
        (
            "qualification-results",
            lambda session: qualification_repository(session).add_results(
                (probe_result(),),
            ),
        ),
        (
            "readiness-ownership",
            lambda session: readiness_repository(
                session,
            ).require_owned_live_claim_for_update(EVALUATION_ID, STARTED_AT),
        ),
        (
            "ready-gate-decision",
            lambda session: ready_gate_repository(session).add_decision(
                gate_decision(),
            ),
        ),
        (
            "operational-audit",
            lambda session: audit_repository(session).append(audit_record()),
        ),
    ),
)
def test_typed_persistence_errors_are_preserved_unsanitized_across_repositories(
    name: str,
    invoke: Callable[[RecordingSession], object],
    error_type: type[OperationalPersistenceError],
) -> None:
    failure = error_type("typed persistence failure")
    session = RecordingSession(failure=failure)

    with pytest.raises(error_type) as captured:
        invoke(session)

    assert captured.value is failure, name
    assert str(captured.value) == "typed persistence failure", name
    assert session.added == [], name


def _append_only_cases() -> tuple:
    """The three-case append-only matrix of every Task 12 append operation."""
    return (
        (
            "capability-assessment",
            lambda session: repository_for(session).add_assessment(assessment()),
            lambda session: repository_for(session).add_assessment(assessment()),
            lambda session: repository_for(session).add_assessment(
                assessment(profile_version="9"),
            ),
            lambda: CapabilityAssessmentMapper.to_row(assessment()),
            "capability assessment content conflict",
        ),
        (
            "qualification-results",
            lambda session: qualification_repository(session).add_results(
                (probe_result(PROBE_RESULT_ID_B),),
            ),
            lambda session: qualification_repository(session).add_results(
                (probe_result(PROBE_RESULT_ID_B),),
            ),
            lambda session: qualification_repository(session).add_results(
                (probe_result(PROBE_RESULT_ID_B, outcome=ProbeOutcome.TIMEOUT),),
            ),
            lambda: ProbeResultMapper.to_row(probe_result(PROBE_RESULT_ID_B)),
            "probe result content conflict",
        ),
        (
            "qualification-assessment",
            lambda session: qualification_repository(session).add_assessment(
                assessment(),
            ),
            lambda session: qualification_repository(session).add_assessment(
                assessment(),
            ),
            lambda session: qualification_repository(session).add_assessment(
                assessment(profile_version="9"),
            ),
            lambda: CapabilityAssessmentMapper.to_row(assessment()),
            "capability assessment content conflict",
        ),
        (
            "readiness-report",
            lambda session: readiness_repository(session).add_report(
                readiness_report(),
            ),
            lambda session: readiness_repository(session).add_report(
                readiness_report(),
            ),
            lambda session: readiness_repository(session).add_report(
                readiness_report().model_copy(
                    update={"warnings": ("configuration_integrity",)},
                ),
            ),
            lambda: OperationalReadinessReportMapper.to_row(readiness_report())[0],
            "readiness report content conflict",
        ),
        (
            "readiness-check",
            lambda session: readiness_repository(session).add_checks(
                REPORT.report_id,
                (REPORT.checks[0],),
            ),
            lambda session: readiness_repository(session).add_checks(
                REPORT.report_id,
                (REPORT.checks[0],),
            ),
            lambda session: readiness_repository(session).add_checks(
                REPORT.report_id,
                (
                    readiness_check(
                        REPORT.checks[0].check_id,
                        status=ReadinessCheckStatus.FAIL,
                    ),
                ),
            ),
            lambda: ReadinessCheckMapper.to_row(
                REPORT.checks[0],
                report_id=REPORT.report_id,
            ),
            "readiness check content conflict",
        ),
        (
            "ready-gate-decision",
            lambda session: ready_gate_repository(session).add_decision(
                gate_decision(),
            ),
            lambda session: ready_gate_repository(session).add_decision(
                gate_decision(),
            ),
            lambda session: ready_gate_repository(session).add_decision(
                gate_decision().model_copy(
                    update={
                        "outcome": ReadyGateOutcome.DENIED,
                        "reason_codes": (GateDenialCode.REPORT_EXPIRED,),
                    },
                ),
            ),
            lambda: ReadyGateDecisionMapper.to_row(gate_decision()),
            "ready gate decision content conflict",
        ),
        (
            "operational-audit",
            lambda session: audit_repository(session).append(audit_record()),
            lambda session: audit_repository(session).append(audit_record()),
            lambda session: audit_repository(session).append(
                audit_record().model_copy(update={"evidence_reference": PROVIDER_B}),
            ),
            lambda: OperationalAuditMapper.to_row(audit_record()),
            "operational audit record content conflict",
        ),
    )


APPEND_ONLY_CASES = _append_only_cases()


@pytest.mark.parametrize(
    (
        "name",
        "insert_new",
        "retry_identical",
        "retry_divergent",
        "persisted_row",
        "conflict_message",
    ),
    APPEND_ONLY_CASES,
    ids=[case[0] for case in APPEND_ONLY_CASES],
)
def test_append_only_guard_holds_for_every_task12_append_operation(
    name: str,
    insert_new: Callable[[RecordingSession], object],
    retry_identical: Callable[[RecordingSession], object],
    retry_divergent: Callable[[RecordingSession], object],
    persisted_row: Callable[[], object],
    conflict_message: str,
) -> None:
    uses_conflict_safe_insert = name in {
        "capability-assessment",
        "qualification-assessment",
        "qualification-results",
        "ready-gate-decision",
        "readiness-report",
        "readiness-check",
        "operational-audit",
    }
    new_session = RecordingSession(scalar_results=(None,))
    insert_new(new_session)

    if uses_conflict_safe_insert:
        assert new_session.added == [], name
        assert len(new_session.inserted) == 1, name
        assert "ON CONFLICT DO NOTHING" in str(
            new_session.inserted[0].compile(dialect=postgresql.dialect()),
        ), name
    else:
        assert len(new_session.added) == 1, name
        assert row_values(new_session.added[0]) == row_values(persisted_row()), name
    assert new_session.deleted == [], name
    assert_no_transaction_control(new_session)

    persisted = persisted_row()
    before = row_values(persisted)

    retry_session = RecordingSession(
        scalar_results=(persisted,),
        rowcount=0 if uses_conflict_safe_insert else 1,
    )
    retry_identical(retry_session)

    assert retry_session.added == [], name
    assert retry_session.deleted == [], name
    assert row_values(persisted) == before, name
    assert_no_transaction_control(retry_session)

    divergent_session = RecordingSession(
        scalar_results=(persisted,),
        rowcount=0 if uses_conflict_safe_insert else 1,
    )
    with pytest.raises(AppendOnlyConflictError) as captured:
        retry_divergent(divergent_session)

    assert str(captured.value) == conflict_message, name
    assert divergent_session.added == [], name
    assert divergent_session.deleted == [], name
    assert row_values(persisted) == before, name
    assert_no_transaction_control(divergent_session)


def test_repository_public_surfaces_have_no_infrastructure_leakage() -> None:
    adapters = (
        (SqlCapabilityRepository, CapabilityRepository),
        (SqlQualificationRepository, QualificationRepository),
        (repositories.SqlReadinessRepository, ReadinessRepository),
        (repositories.SqlReadyGateRepository, ReadyGateRepository),
        (repositories.SqlOperationalAuditRepository, OperationalAuditRepository),
    )
    forbidden = (
        "sqlalchemy",
        "Session",
        "Row",
        "Connection",
        "Engine",
        "typing.Any",
        "<class 'object'>",
        "list[",
        "dict[",
    )
    for adapter, port in adapters:
        public = {name for name in vars(adapter) if not name.startswith("_")}
        expected = {name for name in vars(port) if not name.startswith("_")}
        assert public == expected, adapter.__name__
        for name in sorted(public):
            rendered = " ".join(
                str(value)
                for value in get_type_hints(getattr(adapter, name)).values()
            )
            assert all(token not in rendered for token in forbidden), (
                adapter.__name__,
                name,
                rendered,
            )
