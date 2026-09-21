"""Session-double tests for the Task 12 operational adapter boundary.

Task 1 scope only: the shared sanitized adapter helpers and
``SqlCapabilityRepository`` for ``get``, ``require``, ``require_for_update``,
``list_current``, ``add``, ``put`` and ``add_assessment``. Doubles verify
mapper selection, predicates, canonical ordering, requested row locks,
deterministic affected-row handling, exact revision progression, canonical
append-only equivalence/divergence, sanitization and transaction ownership;
real PostgreSQL locking and contention belong to the Task 13 gate.
"""

from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import get_type_hints
from uuid import UUID

import pytest
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.infrastructure.operational.postgresql import repositories
from orchestrator.infrastructure.operational.postgresql.mappers import (
    CapabilityAssessmentMapper,
    CapabilityRecordMapper,
)
from orchestrator.infrastructure.operational.postgresql.models import (
    CapabilityAssessmentRow,
    CapabilityRecordRow,
)
from orchestrator.infrastructure.operational.postgresql.repositories import (
    SqlCapabilityRepository,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.ports.persistence import (
    AppendOnlyConflictError,
    CapabilityKey,
    CapabilityRepository,
    ClaimUnavailableError,
    OperationalPersistenceError,
    OptimisticConcurrencyError,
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
        self.failure = failure
        self.failure_methods = failure_methods
        self.statements: list[object] = []
        self.scalar_statements: list[object] = []
        self.scalars_statements: list[object] = []
        self.added: list[object] = []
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
        self._record("execute", statement)
        return FakeResult(self.rowcount)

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

    def spy(*args: object) -> object:
        seen.append(args[0])
        return original(*args)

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
    session = RecordingSession(scalar_results=(None,))
    repository_for(session).add_assessment(ASSESSMENT)

    assert where_values(session.scalar_statements[0]) == {
        "assessment_id": ASSESSMENT_ID,
    }
    assert len(session.added) == 1
    assert isinstance(session.added[0], CapabilityAssessmentRow)
    assert row_values(session.added[0]) == row_values(
        CapabilityAssessmentMapper.to_row(ASSESSMENT),
    )
    assert statement_kinds(session) == ["select"]
    assert session.deleted == []
    assert session.commits == 0


def test_capability_add_assessment_identical_retry_is_an_idempotent_noop() -> None:
    existing = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    before = row_values(existing)
    session = RecordingSession(scalar_results=(existing,))

    repository_for(session).add_assessment(ASSESSMENT)

    assert session.added == []
    assert session.deleted == []
    assert statement_kinds(session) == ["select"]
    assert row_values(existing) == before
    assert session.commits == 0


def test_capability_add_assessment_canonically_equal_retry_is_an_idempotent_noop() -> None:
    existing = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    existing.evidence = list(reversed(existing.evidence))
    existing.provenance = list(reversed(existing.provenance))
    before = row_values(existing)
    session = RecordingSession(scalar_results=(existing,))

    repository_for(session).add_assessment(ASSESSMENT)

    assert row_values(existing)["evidence"] == before["evidence"]
    assert session.added == []
    assert session.deleted == []


def test_capability_add_assessment_divergent_retry_raises_append_only_conflict() -> None:
    existing = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    before = row_values(existing)
    session = RecordingSession(scalar_results=(existing,))

    with pytest.raises(AppendOnlyConflictError) as captured:
        repository_for(session).add_assessment(assessment(profile_version="2"))

    assert str(captured.value) == "capability assessment content conflict"
    assert session.added == []
    assert session.deleted == []
    assert statement_kinds(session) == ["select"]
    assert row_values(existing) == before
    assert session.commits == 0


def test_capability_add_assessment_never_mutates_the_persisted_row() -> None:
    existing = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    before = row_values(existing)

    identical = RecordingSession(scalar_results=(existing,))
    repository_for(identical).add_assessment(ASSESSMENT)
    divergent = RecordingSession(scalar_results=(existing,))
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
    session = RecordingSession(scalar_results=(None,))

    repository_for(session).add_assessment(ASSESSMENT)

    assert mapped == [ASSESSMENT]
    assert loaded == []


def test_capability_add_assessment_uses_the_explicit_mapper_for_an_existing_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = CapabilityAssessmentMapper.to_row(ASSESSMENT)
    mapped: list[object] = []
    loaded: list[object] = []
    patch_mapper(monkeypatch, CapabilityAssessmentMapper, "to_row", mapped)
    patch_mapper(monkeypatch, CapabilityAssessmentMapper, "from_row", loaded)
    session = RecordingSession(scalar_results=(existing,))

    repository_for(session).add_assessment(ASSESSMENT)

    assert loaded == [existing]
    assert mapped == []
    assert session.added == []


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
    session = RecordingSession(failure=RuntimeError(DRIVER_TEXT))
    with pytest.raises(OperationalPersistenceError) as captured:
        repository_for(session).add_assessment(ASSESSMENT)

    assert str(captured.value) == "capability assessment read failed"
    assert_error_is_sanitized(captured.value)


def test_capability_add_assessment_write_failures_are_sanitized() -> None:
    session = RecordingSession(
        scalar_results=(None,),
        failure=RuntimeError(DRIVER_TEXT),
        failure_methods=("add",),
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
    session = RecordingSession(scalar_results=(malformed,))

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
