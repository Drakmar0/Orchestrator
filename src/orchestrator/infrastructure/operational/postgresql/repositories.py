"""Shared SQLAlchemy adapter boundary and the operational record repositories.

Every operational repository adapter receives the single ``Session`` owned by
the operational unit of work, reads and writes only through the explicit
contract-to-row mappers, and returns fully materialized domain contracts.
Repositories never commit or roll back on their own, never resolve secrets,
never build database engines and never touch schema management: unexpected
persistence and mapping failures are translated once at this boundary into
stable sanitized ``OperationalPersistenceError`` messages that never carry
statements, connection material, credentials or text from the driver.

The qualification adapter adds the claim and lease contract: ``claim`` decides
acquisition liveness only from the incoming ``started_at``, persists the
``profile_version`` selected by the qualification engine verbatim, replaces an
expired claim while marking the superseded run ``ABANDONED``, and keeps
ownership checks, append-only result/assessment retries, and completion inside
the caller's transaction and row locks.

The readiness adapter serializes claims by ``(system_identity_id,
worker_id)``: ``claim`` first ensures the infrastructure-only
``readiness_claim_locks`` coordination row (``INSERT ... ON CONFLICT DO
NOTHING``), locks it with ``SELECT ... FOR UPDATE``, and only then inspects
the active evaluation, deciding liveness from the incoming ``started_at``
alone, replacing an expired claim with an ``ABANDONED`` evaluation, and
persisting both operational profile values verbatim.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TypeVar
from uuid import UUID

from sqlalchemy import Select, Update, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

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
    ProbeResultRow,
    QualificationRunRow,
    ReadinessCheckRow,
    ReadinessClaimLockRow,
    ReadinessEvaluationRecordRow,
    ReadyGateDecisionRow,
    ReadyTransitionRecordRow,
    OperationalAuditRecordRow,
)
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityFailureCode,
    CapabilityRecord,
)
from orchestrator.operational.contracts.qualification import (
    ProbeResult,
    QualificationRun,
    QualificationRunStatus,
)
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessReport,
    ReadinessCheck,
    ReadinessEvaluationFailureCode,
    ReadinessEvaluationRecord,
    ReadinessEvaluationStatus,
)
from orchestrator.operational.contracts.ready_gate import (
    ReadyGateDecision,
    ReadyTransitionRecord,
    ReadyTransitionStatus,
)
from orchestrator.operational.ports.persistence import (
    AppendOnlyConflictError,
    CapabilityKey,
    ClaimUnavailableError,
    OperationalPersistenceError,
    OptimisticConcurrencyError,
)

DomainT = TypeVar("DomainT")
RowT = TypeVar("RowT")

_CAPABILITY_READ_FAILED = "capability record read failed"
_CAPABILITY_LIST_FAILED = "capability records read failed"
_CAPABILITY_MAPPING_FAILED = "capability record mapping failed"
_CAPABILITY_WRITE_FAILED = "capability record write failed"
_CAPABILITY_NOT_FOUND = "capability record not found"
_CAPABILITY_REVISION_CHANGED = "capability revision changed"
_ASSESSMENT_READ_FAILED = "capability assessment read failed"
_ASSESSMENT_MAPPING_FAILED = "capability assessment mapping failed"
_ASSESSMENT_WRITE_FAILED = "capability assessment write failed"
_ASSESSMENT_CONTENT_CONFLICT = "capability assessment content conflict"

_QUALIFICATION_CLAIM_UNAVAILABLE = "qualification claim unavailable"
_QUALIFICATION_READ_FAILED = "qualification run read failed"
_QUALIFICATION_CAPABILITY_NOT_FOUND = "qualification capability record not found"
_QUALIFICATION_MAPPING_FAILED = "qualification run mapping failed"
_QUALIFICATION_WRITE_FAILED = "qualification run write failed"
_QUALIFICATION_NOT_FOUND = "qualification run not found"
_QUALIFICATION_TERMINAL_FAILURE_REJECTED = (
    "qualification run cannot fail from terminal status"
)
_QUALIFICATION_REVISION_CHANGED = "qualification revision changed"
_PROBE_RESULT_READ_FAILED = "probe result read failed"
_PROBE_RESULT_MAPPING_FAILED = "probe result mapping failed"
_PROBE_RESULT_WRITE_FAILED = "probe result write failed"
_PROBE_RESULT_CONTENT_CONFLICT = "probe result content conflict"
_READINESS_CLAIM_UNAVAILABLE = "readiness claim unavailable"
_READINESS_EVALUATION_READ_FAILED = "readiness evaluation read failed"
_READINESS_EVALUATION_MAPPING_FAILED = "readiness evaluation mapping failed"
_READINESS_EVALUATION_WRITE_FAILED = "readiness evaluation write failed"
_READINESS_LOCK_WRITE_FAILED = "readiness claim lock write failed"
_READINESS_REPORT_READ_FAILED = "readiness report read failed"
_READINESS_REPORT_MAPPING_FAILED = "readiness report mapping failed"
_READINESS_REPORT_WRITE_FAILED = "readiness report write failed"
_READINESS_REPORT_CONTENT_CONFLICT = "readiness report content conflict"
_READINESS_CHECK_READ_FAILED = "readiness check read failed"
_READINESS_CHECK_MAPPING_FAILED = "readiness check mapping failed"
_READINESS_CHECK_WRITE_FAILED = "readiness check write failed"
_READINESS_CHECK_CONTENT_CONFLICT = "readiness check content conflict"
_READINESS_EVALUATION_REVISION_CHANGED = "readiness evaluation revision changed"

_ACTIVE_QUALIFICATION_STATUSES = (
    QualificationRunStatus.CLAIMED,
    QualificationRunStatus.RUNNING,
)

_CAPABILITY_KEY_COLUMNS = frozenset(
    {"worker_id", "capability_id", "provider_reference"},
)


def _map_from_row(
    message: str,
    mapper: Callable[[RowT], DomainT],
    row: RowT,
) -> DomainT:
    """Map a persisted row, preserving typed errors and sanitizing the rest."""
    try:
        return mapper(row)
    except OperationalPersistenceError:
        raise
    except Exception:
        raise OperationalPersistenceError(message) from None


def _map_to_row(
    message: str,
    mapper: Callable[[DomainT], RowT],
    contract: DomainT,
) -> RowT:
    """Map a domain contract to its row, sanitizing mapping failures."""
    try:
        return mapper(contract)
    except OperationalPersistenceError:
        raise
    except Exception:
        raise OperationalPersistenceError(message) from None


def _fetch_row(
    message: str,
    session: Session,
    statement: Select[tuple[RowT]],
) -> RowT | None:
    """Read at most one persisted row, sanitizing read failures."""
    try:
        return session.scalar(statement)
    except OperationalPersistenceError:
        raise
    except Exception:
        raise OperationalPersistenceError(message) from None


def _fetch_rows(
    message: str,
    session: Session,
    statement: Select[tuple[RowT]],
) -> tuple[RowT, ...]:
    """Materialize every persisted row of a read, sanitizing read failures."""
    try:
        return tuple(session.scalars(statement).all())
    except OperationalPersistenceError:
        raise
    except Exception:
        raise OperationalPersistenceError(message) from None


def _add_row(message: str, session: Session, row: object) -> None:
    """Stage a new row in the shared transaction, sanitizing staging failures."""
    try:
        session.add(row)
    except OperationalPersistenceError:
        raise
    except Exception:
        raise OperationalPersistenceError(message) from None


def _execute_rowcount(message: str, session: Session, statement: object) -> int:
    """Execute one revision-conditioned statement and expose affected rows."""
    try:
        return session.execute(statement).rowcount
    except OperationalPersistenceError:
        raise
    except Exception:
        raise OperationalPersistenceError(message) from None


def _capability_by_key(key: CapabilityKey) -> Select[tuple[CapabilityRecordRow]]:
    """Select the exact persisted row of a composite capability identity."""
    return select(CapabilityRecordRow).where(
        CapabilityRecordRow.worker_id == key.worker_id,
        CapabilityRecordRow.capability_id == key.capability_id,
        CapabilityRecordRow.provider_reference == key.provider_reference,
    )


def _capabilities_for_worker(worker_id: UUID) -> Select[tuple[CapabilityRecordRow]]:
    """Select every current capability of one worker in canonical order."""
    return (
        select(CapabilityRecordRow)
        .where(CapabilityRecordRow.worker_id == worker_id)
        .order_by(
            CapabilityRecordRow.capability_id.asc(),
            CapabilityRecordRow.provider_reference.asc(),
        )
    )


def _capability_read_order(record: CapabilityRecord) -> tuple[str, str]:
    """Canonical read order: ``capability_id`` then ``provider_reference``."""
    return (record.capability_id, record.provider_reference)


def _capability_row_values(record: CapabilityRecord) -> dict[str, object]:
    """Column values taken only from the explicit capability mapper row.

    The composite identity selects the row and the persisted revision is
    always ``expected_revision + 1``, so neither is part of these values.
    """
    mapped_row = _map_to_row(
        _CAPABILITY_MAPPING_FAILED,
        CapabilityRecordMapper.to_row,
        record,
    )
    return {
        column.name: getattr(mapped_row, column.name)
        for column in CapabilityRecordRow.__table__.columns
        if column.name not in _CAPABILITY_KEY_COLUMNS
        and column.name != "revision"
    }


def _capability_revision_update(
    record: CapabilityRecord,
    expected_revision: int,
) -> Update:
    """One revision-conditioned update; a lost race affects zero rows."""
    return (
        update(CapabilityRecordRow)
        .where(
            CapabilityRecordRow.worker_id == record.worker_id,
            CapabilityRecordRow.capability_id == record.capability_id,
            CapabilityRecordRow.provider_reference == record.provider_reference,
            CapabilityRecordRow.revision == expected_revision,
        )
        .values(**_capability_row_values(record), revision=expected_revision + 1)
    )


def _assessment_by_id(
    assessment_id: UUID,
) -> Select[tuple[CapabilityAssessmentRow]]:
    """Select one append-only assessment by its identifier."""
    return select(CapabilityAssessmentRow).where(
        CapabilityAssessmentRow.assessment_id == assessment_id,
    )


class SqlCapabilityRepository:
    """PostgreSQL adapter for the committed ``CapabilityRepository`` port.

    The adapter holds only the session injected by the operational unit of
    work: it stages writes for the surrounding transaction, keeps optimistic
    concurrency inside the revision-conditioned statement, keeps append-only
    semantics in canonical content comparison and returns domain contracts.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, key: CapabilityKey) -> CapabilityRecord | None:
        row = _fetch_row(
            _CAPABILITY_READ_FAILED,
            self._session,
            _capability_by_key(key),
        )
        if row is None:
            return None
        return _map_from_row(
            _CAPABILITY_MAPPING_FAILED,
            CapabilityRecordMapper.from_row,
            row,
        )

    def require(self, key: CapabilityKey) -> CapabilityRecord:
        return self._require(_capability_by_key(key))

    def require_for_update(self, key: CapabilityKey) -> CapabilityRecord:
        return self._require(_capability_by_key(key).with_for_update())

    def list_current(self, worker_id: UUID) -> tuple[CapabilityRecord, ...]:
        rows = _fetch_rows(
            _CAPABILITY_LIST_FAILED,
            self._session,
            _capabilities_for_worker(worker_id),
        )
        records = tuple(
            _map_from_row(
                _CAPABILITY_MAPPING_FAILED,
                CapabilityRecordMapper.from_row,
                row,
            )
            for row in rows
        )
        return tuple(sorted(records, key=_capability_read_order))

    def add(self, record: CapabilityRecord) -> CapabilityRecord:
        _add_row(
            _CAPABILITY_WRITE_FAILED,
            self._session,
            _map_to_row(
                _CAPABILITY_MAPPING_FAILED,
                CapabilityRecordMapper.to_row,
                record,
            ),
        )
        return record

    def put(
        self,
        record: CapabilityRecord,
        *,
        expected_revision: int,
    ) -> CapabilityRecord:
        affected = _execute_rowcount(
            _CAPABILITY_WRITE_FAILED,
            self._session,
            _capability_revision_update(record, expected_revision),
        )
        if affected != 1:
            raise OptimisticConcurrencyError(_CAPABILITY_REVISION_CHANGED)
        return record.model_copy(update={"revision": expected_revision + 1})

    def add_assessment(self, assessment: CapabilityAssessment) -> None:
        mapped = _map_to_row(
            _ASSESSMENT_MAPPING_FAILED,
            CapabilityAssessmentMapper.to_row,
            assessment,
        )
        inserted = _execute_rowcount(
            _ASSESSMENT_WRITE_FAILED,
            self._session,
            pg_insert(CapabilityAssessmentRow)
            .values(
                **{
                    column.name: getattr(mapped, column.name)
                    for column in CapabilityAssessmentRow.__table__.columns
                },
            )
            .on_conflict_do_nothing(),
        )
        if inserted == 1:
            return
        row = _fetch_row(
            _ASSESSMENT_READ_FAILED,
            self._session,
            _assessment_by_id(assessment.assessment_id),
        )
        if row is None:
            raise OperationalPersistenceError(_ASSESSMENT_READ_FAILED) from None
        persisted = _map_from_row(
            _ASSESSMENT_MAPPING_FAILED,
            CapabilityAssessmentMapper.from_row,
            row,
        )
        if persisted != assessment:
            raise AppendOnlyConflictError(_ASSESSMENT_CONTENT_CONFLICT)

    def _require(
        self,
        statement: Select[tuple[CapabilityRecordRow]],
    ) -> CapabilityRecord:
        row = _fetch_row(_CAPABILITY_READ_FAILED, self._session, statement)
        if row is None:
            raise OperationalPersistenceError(_CAPABILITY_NOT_FOUND)
        return _map_from_row(
            _CAPABILITY_MAPPING_FAILED,
            CapabilityRecordMapper.from_row,
            row,
        )


def _qualification_run_by_id(
    run_id: UUID,
) -> Select[tuple[QualificationRunRow]]:
    """Select the exact run of one qualification attempt."""
    return select(QualificationRunRow).where(
        QualificationRunRow.qualification_run_id == run_id,
    )


def _active_qualification_for_key(
    key: CapabilityKey,
) -> Select[tuple[QualificationRunRow]]:
    """Select the only live-claim candidate of a composite capability identity."""
    return select(QualificationRunRow).where(
        QualificationRunRow.worker_id == key.worker_id,
        QualificationRunRow.capability_id == key.capability_id,
        QualificationRunRow.provider_reference == key.provider_reference,
        QualificationRunRow.status.in_(_ACTIVE_QUALIFICATION_STATUSES),
    )


def _mark_qualification_abandoned(
    row: QualificationRunRow,
    *,
    completed_at: datetime,
) -> None:
    """Mark the superseded claim of the already locked row as abandoned.

    The caller holds the row lock, so the terminal status, its failure code and
    the single revision step are written through the same session and
    transaction that stages the replacement claim.
    """
    row.status = QualificationRunStatus.ABANDONED
    row.completed_at = completed_at
    row.failure_code = CapabilityFailureCode.QUALIFICATION_FAILED
    row.revision = row.revision + 1


def _probe_result_by_id(
    probe_result_id: UUID,
) -> Select[tuple[ProbeResultRow]]:
    """Select one append-only probe result by its identifier."""
    return select(ProbeResultRow).where(
        ProbeResultRow.probe_result_id == probe_result_id,
    )


def _canonical_probe_result_ids(
    results: tuple[ProbeResult, ...],
) -> tuple[UUID, ...]:
    """The canonical probe-result identity tuple of a finalized run."""
    return tuple(sorted({result.probe_result_id for result in results}, key=str))


def _qualification_completion_update(
    completed: QualificationRun,
    *,
    observed_revision: int,
) -> Update:
    """One revision-conditioned terminal update of the already locked run.

    Only the terminal state, its canonical probe identities and the single
    revision step are written: the identity, profile and lease of the locked
    claim stay exactly as they were acquired.
    """
    mapped_row = _map_to_row(
        _QUALIFICATION_MAPPING_FAILED,
        QualificationRunMapper.to_row,
        completed,
    )
    return (
        update(QualificationRunRow)
        .where(
            QualificationRunRow.qualification_run_id
            == completed.qualification_run_id,
            QualificationRunRow.revision == observed_revision,
        )
        .values(
            status=mapped_row.status,
            completed_at=mapped_row.completed_at,
            probe_result_ids=mapped_row.probe_result_ids,
            failure_code=mapped_row.failure_code,
            revision=completed.revision,
        )
    )


class SqlQualificationRepository:
    """PostgreSQL adapter for the committed ``QualificationRepository`` port.

    The adapter holds only the session injected by the operational unit of
    work. Claim acquisition first locks the parent capability of the composite
    identity, then inspects the active claim and decides liveness from the
    incoming ``started_at`` alone — replacing an
    expired claim and marking the superseded run as ``ABANDONED`` — and
    persists the supplied ``profile_version`` verbatim without ever reading a
    clock. Ownership verification locks the exact run and rejects missing,
    replaced, terminal or expired runs without renewal. Results and
    assessments are append-only by canonical content; completion finalizes the
    already locked run with one revision-conditioned statement.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(
        self,
        key: CapabilityKey,
        run_id: UUID,
        profile_version: str,
        started_at: datetime,
        lease_expires_at: datetime,
    ) -> QualificationRun:
        capability = _fetch_row(
            _QUALIFICATION_READ_FAILED,
            self._session,
            _capability_by_key(key).with_for_update(),
        )
        if capability is None:
            raise OperationalPersistenceError(_QUALIFICATION_CAPABILITY_NOT_FOUND)
        existing = _fetch_row(
            _QUALIFICATION_READ_FAILED,
            self._session,
            _active_qualification_for_key(key).with_for_update(),
        )
        if existing is not None and existing.lease_expires_at > started_at:
            raise ClaimUnavailableError(_QUALIFICATION_CLAIM_UNAVAILABLE)
        if existing is not None:
            _mark_qualification_abandoned(existing, completed_at=started_at)
        claimed = QualificationRun(
            qualification_run_id=run_id,
            capability_id=key.capability_id,
            worker_id=key.worker_id,
            provider_reference=key.provider_reference,
            profile_version=profile_version,
            status=QualificationRunStatus.CLAIMED,
            started_at=started_at,
            completed_at=None,
            lease_expires_at=lease_expires_at,
            probe_result_ids=(),
            failure_code=None,
            revision=1,
        )
        _add_row(
            _QUALIFICATION_WRITE_FAILED,
            self._session,
            _map_to_row(
                _QUALIFICATION_MAPPING_FAILED,
                QualificationRunMapper.to_row,
                claimed,
            ),
        )
        return claimed

    def require(self, run_id: UUID) -> QualificationRun:
        row = _fetch_row(
            _QUALIFICATION_READ_FAILED,
            self._session,
            _qualification_run_by_id(run_id),
        )
        if row is None:
            raise OperationalPersistenceError(_QUALIFICATION_NOT_FOUND) from None
        return _map_from_row(
            _QUALIFICATION_MAPPING_FAILED,
            QualificationRunMapper.from_row,
            row,
        )

    def require_owned_live_run_for_update(
        self,
        run_id: UUID,
        now: datetime,
    ) -> QualificationRun:
        row = _fetch_row(
            _QUALIFICATION_READ_FAILED,
            self._session,
            _qualification_run_by_id(run_id).with_for_update(),
        )
        if row is None:
            raise ClaimUnavailableError(_QUALIFICATION_CLAIM_UNAVAILABLE)
        run = _map_from_row(
            _QUALIFICATION_MAPPING_FAILED,
            QualificationRunMapper.from_row,
            row,
        )
        if (
            run.status not in _ACTIVE_QUALIFICATION_STATUSES
            or now >= run.lease_expires_at
        ):
            raise ClaimUnavailableError(_QUALIFICATION_CLAIM_UNAVAILABLE)
        return run

    def fail(
        self,
        run: QualificationRun,
        completed_at: datetime,
    ) -> QualificationRun:
        if run.status not in _ACTIVE_QUALIFICATION_STATUSES:
            raise OperationalPersistenceError(
                _QUALIFICATION_TERMINAL_FAILURE_REJECTED,
            ) from None
        failed = run.model_copy(
            update={
                "status": QualificationRunStatus.FAILED,
                "completed_at": completed_at,
                "failure_code": CapabilityFailureCode.QUALIFICATION_FAILED,
                "revision": run.revision + 1,
            },
        )
        affected = _execute_rowcount(
            _QUALIFICATION_WRITE_FAILED,
            self._session,
            _qualification_completion_update(
                failed,
                observed_revision=run.revision,
            ),
        )
        if affected != 1:
            raise OptimisticConcurrencyError(_QUALIFICATION_REVISION_CHANGED) from None
        return failed

    def add_results(self, results: tuple[ProbeResult, ...]) -> None:
        for result in results:
            self._append_probe_result(result)

    def add_assessment(self, assessment: CapabilityAssessment) -> None:
        mapped = _map_to_row(
            _ASSESSMENT_MAPPING_FAILED,
            CapabilityAssessmentMapper.to_row,
            assessment,
        )
        inserted = _execute_rowcount(
            _ASSESSMENT_WRITE_FAILED,
            self._session,
            pg_insert(CapabilityAssessmentRow)
            .values(
                **{
                    column.name: getattr(mapped, column.name)
                    for column in CapabilityAssessmentRow.__table__.columns
                },
            )
            .on_conflict_do_nothing(),
        )
        if inserted == 1:
            return
        row = _fetch_row(
            _ASSESSMENT_READ_FAILED,
            self._session,
            _assessment_by_id(assessment.assessment_id),
        )
        if row is None:
            raise OperationalPersistenceError(_ASSESSMENT_READ_FAILED) from None
        persisted = _map_from_row(
            _ASSESSMENT_MAPPING_FAILED,
            CapabilityAssessmentMapper.from_row,
            row,
        )
        if persisted != assessment:
            raise AppendOnlyConflictError(_ASSESSMENT_CONTENT_CONFLICT)

    def complete(
        self,
        run: QualificationRun,
        results: tuple[ProbeResult, ...],
    ) -> QualificationRun:
        completed = run.model_copy(
            update={
                "probe_result_ids": _canonical_probe_result_ids(results),
                "revision": run.revision + 1,
            },
        )
        affected = _execute_rowcount(
            _QUALIFICATION_WRITE_FAILED,
            self._session,
            _qualification_completion_update(
                completed,
                observed_revision=run.revision,
            ),
        )
        if affected != 1:
            raise OptimisticConcurrencyError(_QUALIFICATION_REVISION_CHANGED)
        return completed

    def _append_probe_result(self, result: ProbeResult) -> None:
        mapped = _map_to_row(
            _PROBE_RESULT_MAPPING_FAILED,
            ProbeResultMapper.to_row,
            result,
        )
        inserted = _execute_rowcount(
            _PROBE_RESULT_WRITE_FAILED,
            self._session,
            pg_insert(ProbeResultRow)
            .values(
                **{
                    column.name: getattr(mapped, column.name)
                    for column in ProbeResultRow.__table__.columns
                },
            )
            .on_conflict_do_nothing(),
        )
        if inserted == 1:
            return
        row = _fetch_row(
            _PROBE_RESULT_READ_FAILED,
            self._session,
            _probe_result_by_id(result.probe_result_id),
        )
        if row is None:
            raise OperationalPersistenceError(_PROBE_RESULT_READ_FAILED) from None
        persisted = _map_from_row(
            _PROBE_RESULT_MAPPING_FAILED,
            ProbeResultMapper.from_row,
            row,
        )
        if persisted != result:
            raise AppendOnlyConflictError(_PROBE_RESULT_CONTENT_CONFLICT)

_ACTIVE_READINESS_STATUSES = frozenset(
    {
        ReadinessEvaluationStatus.CLAIMED,
        ReadinessEvaluationStatus.RUNNING,
    }
)


def _readiness_claim_lock_insert(
    system_identity_id: UUID,
    worker_id: UUID,
) -> object:
    """Ensure the pair coordination row, tolerating an existing one."""
    return pg_insert(ReadinessClaimLockRow).values(
        system_identity_id=system_identity_id,
        worker_id=worker_id,
    ).on_conflict_do_nothing()


def _readiness_lock_by_pair(
    system_identity_id: UUID,
    worker_id: UUID,
) -> Select[tuple[ReadinessClaimLockRow]]:
    """Select the pair coordination row to lock it for this transaction."""
    return select(ReadinessClaimLockRow).where(
        ReadinessClaimLockRow.system_identity_id == system_identity_id,
        ReadinessClaimLockRow.worker_id == worker_id,
    )


def _active_readiness_evaluation_for_pair(
    system_identity_id: UUID,
    worker_id: UUID,
) -> Select[tuple[ReadinessEvaluationRecordRow]]:
    """Select the live-claim candidate of one system/worker pair."""
    return select(ReadinessEvaluationRecordRow).where(
        ReadinessEvaluationRecordRow.system_identity_id == system_identity_id,
        ReadinessEvaluationRecordRow.worker_id == worker_id,
        ReadinessEvaluationRecordRow.status.in_(_ACTIVE_READINESS_STATUSES),
    )


def _readiness_evaluation_by_id(
    evaluation_id: UUID,
) -> Select[tuple[ReadinessEvaluationRecordRow]]:
    """Select the exact evaluation of one readiness attempt."""
    return select(ReadinessEvaluationRecordRow).where(
        ReadinessEvaluationRecordRow.readiness_run_id == evaluation_id,
    )


def _mark_readiness_abandoned(
    row: ReadinessEvaluationRecordRow,
    *,
    completed_at: datetime,
) -> None:
    """Mark the superseded claim of the already locked row as abandoned."""
    row.status = ReadinessEvaluationStatus.ABANDONED
    row.completed_at = completed_at
    row.failure_code = ReadinessEvaluationFailureCode.LEASE_EXPIRED
    row.revision = row.revision + 1


def _row_values(row: object) -> dict[str, object]:
    """The exact column values of one persisted ORM row instance."""
    return {
        column.name: getattr(row, column.name)
        for column in row.__table__.columns  # type: ignore[attr-defined]
    }


def _fetch_all_rows(
    message: str,
    session: Session,
    statement: Select,
) -> tuple[object, ...]:
    """Materialize every matched row, sanitizing read failures."""
    try:
        return tuple(session.scalars(statement).all())
    except OperationalPersistenceError:
        raise
    except Exception:
        raise OperationalPersistenceError(message) from None


def _readiness_report_by_id(
    report_id: UUID,
) -> Select[tuple[OperationalReadinessReportRow]]:
    """Select one append-only readiness report by its identifier."""
    return select(OperationalReadinessReportRow).where(
        OperationalReadinessReportRow.report_id == report_id,
    )


def _readiness_report_exists(
    report_id: UUID,
) -> Select[tuple[UUID]]:
    """Select only the identity of one readiness report, if present."""
    return select(OperationalReadinessReportRow.report_id).where(
        OperationalReadinessReportRow.report_id == report_id,
    )


def _readiness_checks_for_report(
    report_id: UUID,
) -> Select[tuple[ReadinessCheckRow]]:
    """Select every check of one report in canonical ``check_id`` order."""
    return (
        select(ReadinessCheckRow)
        .where(ReadinessCheckRow.report_id == report_id)
        .order_by(ReadinessCheckRow.check_id.asc())
    )


def _readiness_check_by_identity(
    report_id: UUID,
    check_id: str,
) -> Select[tuple[ReadinessCheckRow]]:
    """Select one append-only check of its explicit parent report."""
    return select(ReadinessCheckRow).where(
        ReadinessCheckRow.report_id == report_id,
        ReadinessCheckRow.check_id == check_id,
    )


def _readiness_completion_update(
    completed: ReadinessEvaluationRecord,
    *,
    observed_revision: int,
) -> Update:
    """One revision-conditioned terminal update of the already locked claim.

    Only the terminal state, its report association and the single revision
    step are written: the identity, profile and lease of the locked claim
    stay exactly as they were acquired.
    """
    mapped_row = _map_to_row(
        _READINESS_EVALUATION_MAPPING_FAILED,
        ReadinessEvaluationRecordMapper.to_row,
        completed,
    )
    return (
        update(ReadinessEvaluationRecordRow)
        .where(
            ReadinessEvaluationRecordRow.readiness_run_id
            == completed.readiness_run_id,
            ReadinessEvaluationRecordRow.revision == observed_revision,
        )
        .values(
            status=mapped_row.status,
            completed_at=mapped_row.completed_at,
            report_id=mapped_row.report_id,
            revision=completed.revision,
        )
    )


class SqlReadinessRepository:
    """PostgreSQL adapter for the committed ``ReadinessRepository`` port.

    Claim acquisition first ensures the ``(system_identity_id, worker_id)``
    coordination row in ``readiness_claim_locks`` (``INSERT ... ON CONFLICT
    DO NOTHING``), locks that row with ``SELECT ... FOR UPDATE``, and only
    then inspects the active evaluation, deciding liveness from the incoming
    ``started_at`` alone — replacing an expired claim with an ``ABANDONED``
    evaluation — and persisting both operational profile values verbatim
    without ever reading a clock. Ownership verification locks the exact
    evaluation and rejects missing, replaced, terminal or expired claims
    without renewal. The read, report and completion operations belong to
    the remaining Task 12 part and are intentionally absent here.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(
        self,
        system_identity_id: UUID,
        worker_id: UUID,
        evaluation_id: UUID,
        operational_profile_id: str,
        operational_profile_version: str,
        started_at: datetime,
        lease_expires_at: datetime,
    ) -> ReadinessEvaluationRecord:
        _execute_rowcount(
            _READINESS_LOCK_WRITE_FAILED,
            self._session,
            _readiness_claim_lock_insert(system_identity_id, worker_id),
        )
        lock = _fetch_row(
            _READINESS_LOCK_WRITE_FAILED,
            self._session,
            _readiness_lock_by_pair(system_identity_id, worker_id).with_for_update(),
        )
        if lock is None:
            raise OperationalPersistenceError(_READINESS_LOCK_WRITE_FAILED)
        existing = _fetch_row(
            _READINESS_EVALUATION_READ_FAILED,
            self._session,
            _active_readiness_evaluation_for_pair(
                system_identity_id,
                worker_id,
            ).with_for_update(),
        )
        if existing is not None and existing.lease_expires_at > started_at:
            raise ClaimUnavailableError(_READINESS_CLAIM_UNAVAILABLE)
        if existing is not None:
            _mark_readiness_abandoned(existing, completed_at=started_at)
        claimed = ReadinessEvaluationRecord(
            readiness_run_id=evaluation_id,
            system_identity_id=system_identity_id,
            worker_id=worker_id,
            operational_profile_id=operational_profile_id,
            operational_profile_version=operational_profile_version,
            status=ReadinessEvaluationStatus.CLAIMED,
            started_at=started_at,
            completed_at=None,
            lease_expires_at=lease_expires_at,
            report_id=None,
            failure_code=None,
            revision=1,
        )
        _add_row(
            _READINESS_EVALUATION_WRITE_FAILED,
            self._session,
            _map_to_row(
                _READINESS_EVALUATION_MAPPING_FAILED,
                ReadinessEvaluationRecordMapper.to_row,
                claimed,
            ),
        )
        return claimed

    def require_owned_live_claim_for_update(
        self,
        evaluation_id: UUID,
        now: datetime,
    ) -> ReadinessEvaluationRecord:
        row = _fetch_row(
            _READINESS_EVALUATION_READ_FAILED,
            self._session,
            _readiness_evaluation_by_id(evaluation_id).with_for_update(),
        )
        if row is None:
            raise ClaimUnavailableError(_READINESS_CLAIM_UNAVAILABLE)
        evaluation = _map_from_row(
            _READINESS_EVALUATION_MAPPING_FAILED,
            ReadinessEvaluationRecordMapper.from_row,
            row,
        )
        if (
            evaluation.status not in _ACTIVE_READINESS_STATUSES
            or now >= evaluation.lease_expires_at
        ):
            raise ClaimUnavailableError(_READINESS_CLAIM_UNAVAILABLE)
        return evaluation

    def add_report(self, report: OperationalReadinessReport) -> None:
        mapped = _map_to_row(
            _READINESS_REPORT_MAPPING_FAILED,
            OperationalReadinessReportMapper.to_row,
            report,
        )[0]
        inserted = _execute_rowcount(
            _READINESS_REPORT_WRITE_FAILED,
            self._session,
            pg_insert(OperationalReadinessReportRow)
            .values(
                **{
                    column.name: getattr(mapped, column.name)
                    for column in OperationalReadinessReportRow.__table__.columns
                },
            )
            .on_conflict_do_nothing(),
        )
        if inserted == 1:
            return
        row = _fetch_row(
            _READINESS_REPORT_READ_FAILED,
            self._session,
            _readiness_report_by_id(report.report_id),
        )
        if row is None:
            raise OperationalPersistenceError(_READINESS_REPORT_READ_FAILED) from None
        if _row_values(row) != _row_values(mapped):
            raise AppendOnlyConflictError(_READINESS_REPORT_CONTENT_CONFLICT)

    def add_checks(
        self,
        report_id: UUID,
        checks: tuple[ReadinessCheck, ...],
    ) -> None:
        for check in checks:
            self._append_check(report_id, check)

    def _append_check(self, report_id: UUID, check: ReadinessCheck) -> None:
        mapped = _map_to_row(
            _READINESS_CHECK_MAPPING_FAILED,
            lambda contract: ReadinessCheckMapper.to_row(
                contract,
                report_id=report_id,
            ),
            check,
        )
        inserted = _execute_rowcount(
            _READINESS_CHECK_WRITE_FAILED,
            self._session,
            pg_insert(ReadinessCheckRow)
            .values(
                **{
                    column.name: getattr(mapped, column.name)
                    for column in ReadinessCheckRow.__table__.columns
                },
            )
            .on_conflict_do_nothing(),
        )
        if inserted == 1:
            return
        row = _fetch_row(
            _READINESS_CHECK_READ_FAILED,
            self._session,
            _readiness_check_by_identity(report_id, check.check_id),
        )
        if row is None:
            raise OperationalPersistenceError(_READINESS_CHECK_READ_FAILED) from None
        persisted = _map_from_row(
            _READINESS_CHECK_MAPPING_FAILED,
            ReadinessCheckMapper.from_row,
            row,
        )
        if persisted != check:
            raise AppendOnlyConflictError(_READINESS_CHECK_CONTENT_CONFLICT)

    def complete(
        self,
        evaluation: ReadinessEvaluationRecord,
        report: OperationalReadinessReport,
    ) -> ReadinessEvaluationRecord:
        completed = evaluation.model_copy(
            update={
                "status": ReadinessEvaluationStatus.COMPLETED,
                "completed_at": report.evaluation_completed_at,
                "report_id": report.report_id,
                "revision": evaluation.revision + 1,
            },
        )
        affected = _execute_rowcount(
            _READINESS_EVALUATION_WRITE_FAILED,
            self._session,
            _readiness_completion_update(
                completed,
                observed_revision=evaluation.revision,
            ),
        )
        if affected != 1:
            raise OptimisticConcurrencyError(
                _READINESS_EVALUATION_REVISION_CHANGED,
            )
        return completed

    def get(self, report_id: UUID) -> OperationalReadinessReport | None:
        row = _fetch_row(
            _READINESS_REPORT_READ_FAILED,
            self._session,
            _readiness_report_by_id(report_id),
        )
        if row is None:
            return None
        checks = _fetch_all_rows(
            _READINESS_REPORT_READ_FAILED,
            self._session,
            _readiness_checks_for_report(report_id),
        )
        return _map_from_row(
            _READINESS_REPORT_MAPPING_FAILED,
            OperationalReadinessReportMapper.from_row,
            (row, checks),
        )

    def exists(self, report_id: UUID) -> bool:
        row = _fetch_row(
            _READINESS_REPORT_READ_FAILED,
            self._session,
            _readiness_report_exists(report_id),
        )
        return row is not None


_READY_GATE_DECISION_READ_FAILED = "ready gate decision read failed"
_READY_GATE_DECISION_MAPPING_FAILED = "ready gate decision mapping failed"
_READY_GATE_DECISION_WRITE_FAILED = "ready gate decision write failed"
_READY_GATE_DECISION_CONTENT_CONFLICT = "ready gate decision content conflict"
_READY_GATE_TRANSITION_READ_FAILED = "ready gate transition read failed"
_READY_GATE_TRANSITION_MAPPING_FAILED = "ready gate transition mapping failed"
_READY_GATE_TRANSITION_WRITE_FAILED = "ready gate transition write failed"
_READY_GATE_TRANSITION_NOT_FOUND = "ready gate transition record not found"
_READY_GATE_TRANSITION_REVISION_CHANGED = "ready gate transition revision changed"


def _ready_gate_decision_by_id(
    decision_id: UUID,
) -> Select[tuple[ReadyGateDecisionRow]]:
    """Select one append-only READY gate decision by its identifier."""
    return select(ReadyGateDecisionRow).where(
        ReadyGateDecisionRow.decision_id == decision_id,
    )


def _ready_gate_transition_by_id(
    transition_id: UUID,
) -> Select[tuple[ReadyTransitionRecordRow]]:
    """Select one versioned READY transition by its identifier."""
    return select(ReadyTransitionRecordRow).where(
        ReadyTransitionRecordRow.transition_id == transition_id,
    )


def _pending_ready_transitions(
    system_identity_id: UUID,
    worker_id: UUID,
) -> Select[tuple[ReadyTransitionRecordRow]]:
    """Select the pending transitions of one identity/worker pair.

    Only transitions whose authoritative decision belongs to the pair and
    whose status is still ``PENDING`` are returned, in deterministic
    ``created_at ASC, transition_id ASC`` order.
    """
    return (
        select(ReadyTransitionRecordRow)
        .join(
            ReadyGateDecisionRow,
            ReadyGateDecisionRow.decision_id
            == ReadyTransitionRecordRow.decision_id,
        )
        .where(
            ReadyGateDecisionRow.system_identity_id == system_identity_id,
            ReadyGateDecisionRow.worker_id == worker_id,
            ReadyTransitionRecordRow.status == ReadyTransitionStatus.PENDING,
        )
        .order_by(
            ReadyTransitionRecordRow.created_at,
            ReadyTransitionRecordRow.transition_id,
        )
    )


def _ready_gate_transition_order(
    record: ReadyTransitionRecord,
) -> tuple[datetime, UUID]:
    """Deterministic read order: ``created_at`` then ``transition_id``."""
    return (record.created_at, record.transition_id)


def _ready_gate_transition_update(
    record: ReadyTransitionRecord,
    *,
    expected_revision: int,
) -> Update:
    """One revision-conditioned update of the versioned transition row.

    The update lands only while the stored revision still matches
    ``expected_revision`` and advances the row exactly one step; no other
    column of the identity is touched.
    """
    mapped_row = _map_to_row(
        _READY_GATE_TRANSITION_MAPPING_FAILED,
        ReadyTransitionRecordMapper.to_row,
        record,
    )
    return (
        update(ReadyTransitionRecordRow)
        .where(
            ReadyTransitionRecordRow.transition_id == record.transition_id,
            ReadyTransitionRecordRow.revision == expected_revision,
        )
        .values(
            status=mapped_row.status,
            updated_at=mapped_row.updated_at,
            failure_code=mapped_row.failure_code,
            revision=record.revision,
        )
    )


class SqlReadyGateRepository:
    """PostgreSQL adapter for the committed ``ReadyGateRepository`` port.

    Decisions are append-only historical evidence guarded by the canonical
    three-case matrix; transitions are versioned rows advanced through one
    revision-conditioned update. Everything happens inside the caller's
    transaction: no commit, no rollback and no retries.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def add_decision(self, decision: ReadyGateDecision) -> None:
        mapped = _map_to_row(
            _READY_GATE_DECISION_MAPPING_FAILED,
            ReadyGateDecisionMapper.to_row,
            decision,
        )
        inserted = _execute_rowcount(
            _READY_GATE_DECISION_WRITE_FAILED,
            self._session,
            pg_insert(ReadyGateDecisionRow)
            .values(
                **{
                    column.name: getattr(mapped, column.name)
                    for column in ReadyGateDecisionRow.__table__.columns
                },
            )
            .on_conflict_do_nothing(),
        )
        if inserted == 1:
            return
        row = _fetch_row(
            _READY_GATE_DECISION_READ_FAILED,
            self._session,
            _ready_gate_decision_by_id(decision.decision_id),
        )
        if row is None:
            raise OperationalPersistenceError(_READY_GATE_DECISION_READ_FAILED) from None
        persisted = _map_from_row(
            _READY_GATE_DECISION_MAPPING_FAILED,
            ReadyGateDecisionMapper.from_row,
            row,
        )
        if persisted != decision:
            raise AppendOnlyConflictError(_READY_GATE_DECISION_CONTENT_CONFLICT)

    def get_decision(self, decision_id: UUID) -> ReadyGateDecision | None:
        row = _fetch_row(
            _READY_GATE_DECISION_READ_FAILED,
            self._session,
            _ready_gate_decision_by_id(decision_id),
        )
        if row is None:
            return None
        return _map_from_row(
            _READY_GATE_DECISION_MAPPING_FAILED,
            ReadyGateDecisionMapper.from_row,
            row,
        )

    def add_transition(
        self,
        record: ReadyTransitionRecord,
    ) -> ReadyTransitionRecord:
        _add_row(
            _READY_GATE_TRANSITION_WRITE_FAILED,
            self._session,
            _map_to_row(
                _READY_GATE_TRANSITION_MAPPING_FAILED,
                ReadyTransitionRecordMapper.to_row,
                record,
            ),
        )
        return record

    def get_transition(
        self,
        transition_id: UUID,
    ) -> ReadyTransitionRecord | None:
        row = _fetch_row(
            _READY_GATE_TRANSITION_READ_FAILED,
            self._session,
            _ready_gate_transition_by_id(transition_id),
        )
        if row is None:
            return None
        return _map_from_row(
            _READY_GATE_TRANSITION_MAPPING_FAILED,
            ReadyTransitionRecordMapper.from_row,
            row,
        )

    def require(self, transition_id: UUID) -> ReadyTransitionRecord:
        row = _fetch_row(
            _READY_GATE_TRANSITION_READ_FAILED,
            self._session,
            _ready_gate_transition_by_id(transition_id),
        )
        if row is None:
            raise OperationalPersistenceError(
                _READY_GATE_TRANSITION_NOT_FOUND,
            ) from None
        return _map_from_row(
            _READY_GATE_TRANSITION_MAPPING_FAILED,
            ReadyTransitionRecordMapper.from_row,
            row,
        )

    def list_pending(
        self,
        system_identity_id: UUID,
        worker_id: UUID,
    ) -> tuple[ReadyTransitionRecord, ...]:
        rows = _fetch_all_rows(
            _READY_GATE_TRANSITION_READ_FAILED,
            self._session,
            _pending_ready_transitions(system_identity_id, worker_id),
        )
        records = tuple(
            _map_from_row(
                _READY_GATE_TRANSITION_MAPPING_FAILED,
                ReadyTransitionRecordMapper.from_row,
                row,
            )
            for row in rows
        )
        return tuple(sorted(records, key=_ready_gate_transition_order))

    def put_transition(
        self,
        record: ReadyTransitionRecord,
        *,
        expected_revision: int,
    ) -> ReadyTransitionRecord:
        updated = record.model_copy(
            update={"revision": expected_revision + 1},
        )
        affected = _execute_rowcount(
            _READY_GATE_TRANSITION_WRITE_FAILED,
            self._session,
            _ready_gate_transition_update(
                updated,
                expected_revision=expected_revision,
            ),
        )
        if affected != 1:
            raise OptimisticConcurrencyError(
                _READY_GATE_TRANSITION_REVISION_CHANGED,
            ) from None
        return updated


_AUDIT_READ_FAILED = "operational audit record read failed"
_AUDIT_MAPPING_FAILED = "operational audit record mapping failed"
_AUDIT_WRITE_FAILED = "operational audit record write failed"
_AUDIT_CONTENT_CONFLICT = "operational audit record content conflict"


def _operational_audit_by_id(
    audit_id: UUID,
) -> Select[tuple[OperationalAuditRecordRow]]:
    """Select one append-only operational audit record by its identifier."""
    return select(OperationalAuditRecordRow).where(
        OperationalAuditRecordRow.audit_id == audit_id,
    )


def _operational_audit_query(
    *,
    event_type: OperationalAuditEventType | None,
    code: OperationalAuditCode | None,
    system_identity_id: UUID | None,
    worker_id: UUID | None,
    correlation_id: UUID | None,
    capability_id: str | None,
) -> Select[tuple[OperationalAuditRecordRow]]:
    """Select audit records combining only the provided filters with AND.

    ``None`` filters are omitted entirely; the surviving predicates combine
    conjunctively and the rows arrive in deterministic ``occurred_at ASC,
    audit_id ASC`` order.
    """
    statement = select(OperationalAuditRecordRow)
    filters = (
        ("event_type", event_type),
        ("code", code),
        ("system_identity_id", system_identity_id),
        ("worker_id", worker_id),
        ("correlation_id", correlation_id),
        ("capability_id", capability_id),
    )
    for name, value in filters:
        if value is not None:
            statement = statement.where(
                getattr(OperationalAuditRecordRow, name) == value,
            )
    return statement.order_by(
        OperationalAuditRecordRow.occurred_at,
        OperationalAuditRecordRow.audit_id,
    )


def _operational_audit_order(
    record: OperationalAuditRecord,
) -> tuple[datetime, UUID]:
    """Deterministic read order: ``occurred_at`` then ``audit_id``."""
    return (record.occurred_at, record.audit_id)


class SqlOperationalAuditRepository:
    """PostgreSQL adapter for the committed ``OperationalAuditRepository`` port.

    Audit records are append-only sanitized evidence guarded by the canonical
    three-case matrix, and reads are deterministic, fully materialized domain
    contracts. Everything happens inside the caller's transaction: no commit,
    no rollback and no retries.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def append(self, record: OperationalAuditRecord) -> None:
        row = _map_to_row(
            _AUDIT_MAPPING_FAILED,
            OperationalAuditMapper.to_row,
            record,
        )
        inserted = _execute_rowcount(
            _AUDIT_WRITE_FAILED,
            self._session,
            pg_insert(OperationalAuditRecordRow)
            .values(
                **{
                    column.name: getattr(row, column.name)
                    for column in OperationalAuditRecordRow.__table__.columns
                },
            )
            .on_conflict_do_nothing(),
        )
        if inserted == 1:
            return
        existing = _fetch_row(
            _AUDIT_READ_FAILED,
            self._session,
            _operational_audit_by_id(record.audit_id),
        )
        if existing is None:
            raise OperationalPersistenceError(_AUDIT_READ_FAILED) from None
        persisted = _map_from_row(
            _AUDIT_MAPPING_FAILED,
            OperationalAuditMapper.from_row,
            existing,
        )
        if persisted != record:
            raise AppendOnlyConflictError(_AUDIT_CONTENT_CONFLICT)

    def get(self, audit_id: UUID) -> OperationalAuditRecord | None:
        row = _fetch_row(
            _AUDIT_READ_FAILED,
            self._session,
            _operational_audit_by_id(audit_id),
        )
        if row is None:
            return None
        return _map_from_row(
            _AUDIT_MAPPING_FAILED,
            OperationalAuditMapper.from_row,
            row,
        )

    def query(
        self,
        *,
        event_type: OperationalAuditEventType | None = None,
        code: OperationalAuditCode | None = None,
        system_identity_id: UUID | None = None,
        worker_id: UUID | None = None,
        correlation_id: UUID | None = None,
        capability_id: str | None = None,
    ) -> tuple[OperationalAuditRecord, ...]:
        rows = _fetch_rows(
            _AUDIT_READ_FAILED,
            self._session,
            _operational_audit_query(
                event_type=event_type,
                code=code,
                system_identity_id=system_identity_id,
                worker_id=worker_id,
                correlation_id=correlation_id,
                capability_id=capability_id,
            ),
        )
        records = tuple(
            _map_from_row(
                _AUDIT_MAPPING_FAILED,
                OperationalAuditMapper.from_row,
                row,
            )
            for row in rows
        )
        return tuple(sorted(records, key=_operational_audit_order))
