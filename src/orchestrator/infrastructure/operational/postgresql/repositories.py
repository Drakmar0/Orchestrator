"""Shared SQLAlchemy adapter boundary and the capability repository.

Every operational repository adapter receives the single ``Session`` owned by
the operational unit of work, reads and writes only through the explicit
contract-to-row mappers, and returns fully materialized domain contracts.
Repositories never commit or roll back on their own, never resolve secrets,
never build database engines and never touch schema management: unexpected
persistence and mapping failures are translated once at this boundary into
stable sanitized ``OperationalPersistenceError`` messages that never carry
statements, connection material, credentials or text from the driver.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar
from uuid import UUID

from sqlalchemy import Select, Update, select, update
from sqlalchemy.orm import Session

from orchestrator.infrastructure.operational.postgresql.mappers import (
    CapabilityAssessmentMapper,
    CapabilityRecordMapper,
)
from orchestrator.infrastructure.operational.postgresql.models import (
    CapabilityAssessmentRow,
    CapabilityRecordRow,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityRecord,
)
from orchestrator.operational.ports.persistence import (
    AppendOnlyConflictError,
    CapabilityKey,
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
