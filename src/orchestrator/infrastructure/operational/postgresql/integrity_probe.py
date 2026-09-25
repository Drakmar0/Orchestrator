"""PostgreSQL transaction-rollback integrity probe (Task 19 Phase B).

The probe writes one durable sentinel row inside an explicit transaction on a
primary connection, rolls that transaction back, closes the connection and then
confirms through a second, independent connection that no row survived. Only
``orchestrator_healthcheck.integrity_sentinels`` is touched, the local statement
timeout is 10000 ms in both transactions, nothing is ever finalized by the
driver, and no SQL, credential, raw database response, exception text or sentinel
value ever reaches a result, its evidence or a raised error.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, insert, literal_column, select, text

from orchestrator.contracts.security import (
    ProvenanceEntry,
    ScalarValue,
)
from orchestrator.infrastructure.operational.postgresql.models import (
    integrity_sentinels,
)
from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.contracts.qualification import (
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
)


_PROBE_ID = "postgresql.integrity"
_CAPABILITY_ID = "postgresql"
_EVIDENCE_SOURCE = "postgresql_integrity_probe"
_PROVENANCE_VALUE = "orchestrator.postgresql_integrity_probe"
_PASS_VALUE = "postgresql-integrity-ok"
_TIMEOUT_SQL = "SET LOCAL statement_timeout = 10000"
_TIMEOUT_CLAUSE = text(_TIMEOUT_SQL)
_TIMEOUT_SQLSTATE = "57014"
_PERMISSION_SQLSTATE = "42501"
_DIAGNOSTIC_TRANSACTION = "postgresql integrity transaction could not start"
_DIAGNOSTIC_WRITE = "postgresql integrity sentinel write failed"
_DIAGNOSTIC_READ = "postgresql integrity sentinel read failed"
_DIAGNOSTIC_VERIFICATION = "postgresql integrity sentinel verification failed"
_DIAGNOSTIC_ROLLBACK = "postgresql integrity rollback failed"
_DIAGNOSTIC_CONFIRMATION = "postgresql integrity rollback confirmation failed"
_DIAGNOSTIC_CLOSE = "postgresql integrity connection close failed"
_DIAGNOSTIC_TIMEOUT = "postgresql integrity probe timed out"
_DIAGNOSTIC_PERMISSION = "postgresql integrity permission denied"
_DIAGNOSTIC_UNEXPECTED = "postgresql integrity probe failed"
_CLOCK_ERROR = "postgresql integrity probe clock moved backwards"
_CONNECTION_SURFACE = ("begin", "execute", "rollback", "close")


class PostgreSQLIntegrityProbeError(RuntimeError):
    """Raised when the integrity probe contract itself cannot be honoured."""


@dataclass(frozen=True, slots=True)
class _Verdict:
    outcome: ProbeOutcome
    failure_code: ProbeFailureCode | None
    normalized_value: ScalarValue
    diagnostic: str | None


def _pass() -> _Verdict:
    return _Verdict(ProbeOutcome.PASS, None, _PASS_VALUE, None)


def _failed(failure_code: ProbeFailureCode, diagnostic: str) -> _Verdict:
    return _Verdict(ProbeOutcome.ERROR, failure_code, None, diagnostic)


def _timed_out() -> _Verdict:
    return _Verdict(
        ProbeOutcome.TIMEOUT,
        ProbeFailureCode.TIMEOUT,
        None,
        _DIAGNOSTIC_TIMEOUT,
    )


def _permission_denied() -> _Verdict:
    return _Verdict(
        ProbeOutcome.ERROR,
        ProbeFailureCode.PERMISSION_DENIED,
        None,
        _DIAGNOSTIC_PERMISSION,
    )


def _mismatch() -> _Verdict:
    return _Verdict(
        ProbeOutcome.FAIL,
        ProbeFailureCode.INVALID_OUTPUT,
        None,
        _DIAGNOSTIC_VERIFICATION,
    )


def _survivor() -> _Verdict:
    return _Verdict(
        ProbeOutcome.FAIL,
        ProbeFailureCode.INVALID_OUTPUT,
        None,
        _DIAGNOSTIC_CONFIRMATION,
    )


def _sqlstate(error: BaseException) -> str | None:
    seen: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in seen:
        seen.append(current)
        state = getattr(current, "sqlstate", None)
        if isinstance(state, str) and state:
            return state
        state = getattr(current, "sql_state", None)
        if isinstance(state, str) and state:
            return state
        nested = getattr(current, "orig", None)
        current = nested if isinstance(nested, BaseException) else None
    return None


def _classified(error: BaseException, diagnostic: str) -> _Verdict:
    state = _sqlstate(error)
    if state == _TIMEOUT_SQLSTATE:
        return _timed_out()
    if state == _PERMISSION_SQLSTATE:
        return _permission_denied()
    return _failed(ProbeFailureCode.PROBE_EXECUTION_FAILED, diagnostic)


def _is_connection(candidate: Any) -> bool:
    return all(callable(getattr(candidate, name, None)) for name in _CONNECTION_SURFACE)


def _first_row_value(result: Any) -> Any:
    row = result.first()
    if row is None:
        return None
    try:
        return row[0]
    except (IndexError, KeyError, TypeError):
        return row


class PostgreSQLIntegrityProbe:
    """Confirms PostgreSQL transaction rollback through two fresh connections."""

    def __init__(
        self,
        connection_factory: Callable[[], Connection],
        clock: Callable[[], datetime],
        uuid_factory: Callable[[], UUID],
    ) -> None:
        self._connection_factory = connection_factory
        self._clock = clock
        self._uuid_factory = uuid_factory

    def run(
        self,
        *,
        worker_id: UUID,
        provider_reference: str,
    ) -> ProbeResult:
        """Return one sanitized result for a full rollback confirmation."""
        started_at = self._clock()
        probe_result_id = self._uuid_factory()
        sentinel_value = self._uuid_factory()

        verdict = self._probe(
            sentinel_id=probe_result_id,
            sentinel_value=sentinel_value,
        )

        completed_at = self._clock()
        if completed_at < started_at:
            raise PostgreSQLIntegrityProbeError(_CLOCK_ERROR)

        evidence = EvidenceEntry(
            source=_EVIDENCE_SOURCE,
            key=_PROBE_ID,
            normalized_value=verdict.normalized_value,
            output_digest=None,
            diagnostic_excerpt=verdict.diagnostic,
            observed_at=completed_at,
            provenance=(
                ProvenanceEntry(
                    key="source",
                    value=_PROVENANCE_VALUE,
                ),
            ),
        )
        return ProbeResult(
            probe_result_id=probe_result_id,
            probe_id=_PROBE_ID,
            capability_id=_CAPABILITY_ID,
            worker_id=worker_id,
            provider_reference=provider_reference,
            started_at=started_at,
            completed_at=completed_at,
            outcome=verdict.outcome,
            normalized_value=verdict.normalized_value,
            failure_code=verdict.failure_code,
            evidence=(evidence,),
        )

    def _probe(self, *, sentinel_id: UUID, sentinel_value: UUID) -> _Verdict:
        try:
            connection = self._connection_factory()
        except Exception as error:
            return _classified(error, _DIAGNOSTIC_TRANSACTION)
        if not _is_connection(connection):
            return _failed(
                ProbeFailureCode.PROBE_EXECUTION_FAILED,
                _DIAGNOSTIC_UNEXPECTED,
            )

        phase_failure: _Verdict | None = None
        mismatch: _Verdict | None = None
        transaction_started = False
        try:
            try:
                connection.begin()
                transaction_started = True
            except Exception as error:
                phase_failure = _classified(error, _DIAGNOSTIC_TRANSACTION)

            if phase_failure is None:
                try:
                    connection.execute(_TIMEOUT_CLAUSE)
                except Exception as error:
                    phase_failure = _classified(error, _DIAGNOSTIC_TRANSACTION)

            if phase_failure is None:
                try:
                    connection.execute(
                        insert(integrity_sentinels).values(
                            sentinel_id=sentinel_id,
                            sentinel_value=sentinel_value,
                        ),
                    )
                except Exception as error:
                    phase_failure = _classified(error, _DIAGNOSTIC_WRITE)

            if phase_failure is None:
                try:
                    observed = _first_row_value(
                        connection.execute(
                            select(integrity_sentinels.c.sentinel_value).where(
                                integrity_sentinels.c.sentinel_id == sentinel_id,
                            ),
                        ),
                    )
                except Exception as error:
                    phase_failure = _classified(error, _DIAGNOSTIC_READ)
                else:
                    if observed != sentinel_value:
                        mismatch = _mismatch()

            rollback_failure: _Verdict | None = None
            if transaction_started:
                try:
                    connection.rollback()
                except Exception as error:
                    rollback_failure = _classified(error, _DIAGNOSTIC_ROLLBACK)
        finally:
            close_failure: _Verdict | None = None
            try:
                connection.close()
            except Exception as error:
                close_failure = _classified(error, _DIAGNOSTIC_CLOSE)

        established = phase_failure or mismatch or rollback_failure or close_failure
        if phase_failure is not None:
            return established
        if mismatch is not None:
            return mismatch

        confirmation = self._confirm(sentinel_id=sentinel_id)
        return established or confirmation or _pass()

    def _confirm(self, *, sentinel_id: UUID) -> _Verdict | None:
        confirmation_failure: _Verdict | None = None
        confirmation_close_failure: _Verdict | None = None
        try:
            connection = self._connection_factory()
        except Exception as error:
            return _classified(error, _DIAGNOSTIC_CONFIRMATION)
        if not _is_connection(connection):
            return _failed(
                ProbeFailureCode.PROBE_EXECUTION_FAILED,
                _DIAGNOSTIC_UNEXPECTED,
            )

        transaction_started = False
        try:
            try:
                connection.begin()
                transaction_started = True
            except Exception as error:
                confirmation_failure = _classified(error, _DIAGNOSTIC_CONFIRMATION)

            if confirmation_failure is None:
                try:
                    connection.execute(_TIMEOUT_CLAUSE)
                except Exception as error:
                    confirmation_failure = _classified(error, _DIAGNOSTIC_CONFIRMATION)

            if confirmation_failure is None:
                try:
                    surviving = _first_row_value(
                        connection.execute(
                            select(literal_column("1")).where(
                                integrity_sentinels.c.sentinel_id == sentinel_id,
                            ),
                        ),
                    )
                except Exception as error:
                    confirmation_failure = _classified(error, _DIAGNOSTIC_CONFIRMATION)
                else:
                    if surviving is not None:
                        confirmation_failure = _survivor()

            if transaction_started:
                try:
                    connection.rollback()
                except Exception as error:
                    confirmation_failure = confirmation_failure or _classified(
                        error,
                        _DIAGNOSTIC_CONFIRMATION,
                    )
        finally:
            try:
                connection.close()
            except Exception as error:
                confirmation_close_failure = _classified(error, _DIAGNOSTIC_CLOSE)

        return confirmation_failure or confirmation_close_failure
