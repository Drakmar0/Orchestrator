"""Operational unit of work and factory over one SQLAlchemy session.

``SqlAlchemyOperationalUnitOfWork`` owns the single ``Session`` and the single
transaction shared by the five operational repository adapters. The session
is created lazily on ``__enter__``, handed to every adapter exactly once and
kept private: no session, connection or engine is exposed on the public
surface. Transaction control belongs to the unit alone — ``commit`` attempts
exactly one commit, an explicit ``rollback`` happens once, and ``__exit__``
rolls back whatever was left open and always closes the session exactly one
time without ever suppressing the caller's exception. A failed commit is
rolled back and translated once into a stable sanitized
``OperationalPersistenceError`` that never carries SQL, driver text, DSNs or
credentials.

``SqlAlchemyOperationalUnitOfWorkFactory`` stores only the callable session
factory of an already built engine. It resolves no secrets, builds no
engines, connects early nowhere and runs no migrations: every call returns a
brand new unit of work.
"""

from __future__ import annotations

from collections.abc import Callable
from types import TracebackType
from typing import Self

from sqlalchemy.orm import Session

from orchestrator.infrastructure.operational.postgresql.repositories import (
    SqlCapabilityRepository,
    SqlOperationalAuditRepository,
    SqlQualificationRepository,
    SqlReadinessRepository,
    SqlReadyGateRepository,
)
from orchestrator.operational.ports.persistence import OperationalPersistenceError

_COMMIT_FAILED = "operational transaction commit failed"
_ROLLBACK_FAILED = "operational transaction rollback failed"
_CLOSE_FAILED = "operational transaction close failed"


class SqlAlchemyOperationalUnitOfWork:
    """One shared session and transaction for the five operational adapters.

    The adapters exist only between ``__enter__`` and ``__exit__``; before
    entering, none of the five repository attributes is present at all, so no
    adapter can bypass the transaction boundary.
    """

    capabilities: SqlCapabilityRepository
    qualifications: SqlQualificationRepository
    readiness: SqlReadinessRepository
    ready_gate: SqlReadyGateRepository
    audit: SqlOperationalAuditRepository

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory
        self._session: Session | None = None
        self._committed = False
        self._rolled_back = False

    def __enter__(self) -> Self:
        session = self._session_factory()
        self._session = session
        self.capabilities = SqlCapabilityRepository(session)
        self.qualifications = SqlQualificationRepository(session)
        self.readiness = SqlReadinessRepository(session)
        self.ready_gate = SqlReadyGateRepository(session)
        self.audit = SqlOperationalAuditRepository(session)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        del exc_type, exc_tb  # never suppress the caller's exception
        cleanup_error: OperationalPersistenceError | None = None
        if not self._committed and not self._rolled_back:
            try:
                self._rollback()
            except OperationalPersistenceError as error:
                cleanup_error = error
        try:
            self._close()
        except OperationalPersistenceError as error:
            if cleanup_error is None:
                cleanup_error = error
        if exc_val is None and cleanup_error is not None:
            raise cleanup_error from None

    def commit(self) -> None:
        """Attempt exactly one commit of the shared transaction.

        A failed commit is rolled back exactly once and translated into a
        stable sanitized ``OperationalPersistenceError``; the recorded
        rollback prevents ``__exit__`` from rolling back a second time.
        """
        assert self._session is not None, "unit of work was never entered"
        try:
            self._session.commit()
        except OperationalPersistenceError:
            raise
        except Exception:
            try:
                self._rollback()
            except OperationalPersistenceError:
                pass  # The failed commit remains the primary public error.
            raise OperationalPersistenceError(_COMMIT_FAILED) from None
        self._committed = True

    def rollback(self) -> None:
        """Roll the shared transaction back exactly once."""
        self._rollback()

    def _rollback(self) -> None:
        if self._session is None or self._rolled_back:
            return
        try:
            self._session.rollback()
        except Exception:
            raise OperationalPersistenceError(_ROLLBACK_FAILED) from None
        finally:
            self._rolled_back = True

    def _close(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            except Exception:
                raise OperationalPersistenceError(_CLOSE_FAILED) from None
            finally:
                self._session = None


class SqlAlchemyOperationalUnitOfWorkFactory:
    """Callable port adapter handing out one fresh unit of work per call.

    Only the session factory of an already built engine is retained. The
    factory itself never resolves secrets, builds engines, opens
    connections or manages schema.
    """

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    def __call__(self) -> SqlAlchemyOperationalUnitOfWork:
        return SqlAlchemyOperationalUnitOfWork(self._session_factory)
