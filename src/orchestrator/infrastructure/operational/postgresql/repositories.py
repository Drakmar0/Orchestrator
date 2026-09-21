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
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TypeVar
from uuid import UUID

from sqlalchemy import Select, Update, select, update
from sqlalchemy.orm import Session

from orchestrator.infrastructure.operational.postgresql.mappers import (
    CapabilityAssessmentMapper,
    CapabilityRecordMapper,
    ProbeResultMapper,
    QualificationRunMapper,
)
from orchestrator.infrastructure.operational.postgresql.models import (
    CapabilityAssessmentRow,
    CapabilityRecordRow,
    ProbeResultRow,
    QualificationRunRow,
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
_QUALIFICATION_REVISION_CHANGED = "qualification revision changed"
_PROBE_RESULT_READ_FAILED = "probe result read failed"
_PROBE_RESULT_MAPPING_FAILED = "probe result mapping failed"
_PROBE_RESULT_WRITE_FAILED = "probe result write failed"
_PROBE_RESULT_CONTENT_CONFLICT = "probe result content conflict"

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


def _execute_rowcount(message: str, session: Session, statement: Update) -> int:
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
        row = _fetch_row(
            _ASSESSMENT_READ_FAILED,
            self._session,
            _assessment_by_id(assessment.assessment_id),
        )
        if row is not None:
            persisted = _map_from_row(
                _ASSESSMENT_MAPPING_FAILED,
                CapabilityAssessmentMapper.from_row,
                row,
            )
            if persisted != assessment:
                raise AppendOnlyConflictError(_ASSESSMENT_CONTENT_CONFLICT)
            return
        _add_row(
            _ASSESSMENT_WRITE_FAILED,
            self._session,
            _map_to_row(
                _ASSESSMENT_MAPPING_FAILED,
                CapabilityAssessmentMapper.to_row,
                assessment,
            ),
        )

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

    def add_results(self, results: tuple[ProbeResult, ...]) -> None:
        for result in results:
            self._append_probe_result(result)

    def add_assessment(self, assessment: CapabilityAssessment) -> None:
        row = _fetch_row(
            _ASSESSMENT_READ_FAILED,
            self._session,
            _assessment_by_id(assessment.assessment_id),
        )
        if row is not None:
            persisted = _map_from_row(
                _ASSESSMENT_MAPPING_FAILED,
                CapabilityAssessmentMapper.from_row,
                row,
            )
            if persisted != assessment:
                raise AppendOnlyConflictError(_ASSESSMENT_CONTENT_CONFLICT)
            return
        _add_row(
            _ASSESSMENT_WRITE_FAILED,
            self._session,
            _map_to_row(
                _ASSESSMENT_MAPPING_FAILED,
                CapabilityAssessmentMapper.to_row,
                assessment,
            ),
        )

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
        row = _fetch_row(
            _PROBE_RESULT_READ_FAILED,
            self._session,
            _probe_result_by_id(result.probe_result_id),
        )
        if row is not None:
            persisted = _map_from_row(
                _PROBE_RESULT_MAPPING_FAILED,
                ProbeResultMapper.from_row,
                row,
            )
            if persisted != result:
                raise AppendOnlyConflictError(_PROBE_RESULT_CONTENT_CONFLICT)
            return
        _add_row(
            _PROBE_RESULT_WRITE_FAILED,
            self._session,
            _map_to_row(
                _PROBE_RESULT_MAPPING_FAILED,
                ProbeResultMapper.to_row,
                result,
            ),
        )
