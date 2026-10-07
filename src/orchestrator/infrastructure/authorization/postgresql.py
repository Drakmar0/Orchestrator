"""Transactional PostgreSQL authority for one-use local action grants."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TypeVar
from uuid import UUID

from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKey, Integer, MetaData,
    PrimaryKeyConstraint, String, Table, UniqueConstraint, Uuid,
    insert, select, update,
)
from sqlalchemy.orm import Session

from orchestrator.authorization.contracts import (
    ActionGrant, ActionProposal, AuthorizationDecision, AuthorizationError,
    AuthorizationErrorCode, AuthorizationEventKind, AuthorizationReason,
    VerifiedActorContext,
)
from orchestrator.operational.contracts.common import require_utc_datetime


AUTHORIZATION_METADATA = MetaData()
authorization_grants = Table(
    "authorization_grants",
    AUTHORIZATION_METADATA,
    Column("grant_id", Uuid(), nullable=False),
    Column("approval_id", Uuid(), nullable=False),
    Column("action_id", Uuid(), nullable=False),
    Column("actor_id", Uuid(), nullable=False),
    Column("session_id", Uuid(), nullable=False),
    Column("operation", String(32), nullable=False),
    Column("resource_id", Uuid(), nullable=False),
    Column("locality", String(16), nullable=False),
    Column("issued_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("consumed_at", DateTime(timezone=True)),
    Column("revoked_at", DateTime(timezone=True)),
    Column("revoked_by", Uuid()),
    PrimaryKeyConstraint("grant_id"),
    UniqueConstraint("approval_id", name="uq_authorization_grants_approval"),
    UniqueConstraint("action_id", name="uq_authorization_grants_action"),
    CheckConstraint(
        "operation = 'WORKER_STATUS_READ'",
        name="ck_authorization_grants_operation",
    ),
    CheckConstraint("locality = 'LOCAL'", name="ck_authorization_grants_locality"),
    CheckConstraint(
        "expires_at > issued_at AND expires_at <= issued_at + INTERVAL '10 minutes'",
        name="ck_authorization_grants_lifetime",
    ),
    CheckConstraint(
        "consumed_at IS NULL OR revoked_at IS NULL",
        name="ck_authorization_grants_single_terminal",
    ),
    CheckConstraint(
        "consumed_at IS NULL OR (consumed_at >= issued_at AND consumed_at < expires_at)",
        name="ck_authorization_grants_consumed_window",
    ),
    CheckConstraint(
        "revoked_at IS NULL OR (revoked_at >= issued_at AND revoked_at < expires_at)",
        name="ck_authorization_grants_revoked_window",
    ),
    CheckConstraint(
        "(revoked_at IS NULL AND revoked_by IS NULL) OR "
        "(revoked_at IS NOT NULL AND revoked_by IS NOT NULL)",
        name="ck_authorization_grants_revoker",
    ),
)
authorization_events = Table(
    "authorization_events",
    AUTHORIZATION_METADATA,
    Column("action_id", Uuid(), nullable=False),
    Column("sequence", Integer(), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("grant_id", Uuid(), ForeignKey("authorization_grants.grant_id")),
    Column("reason", String(32)),
    PrimaryKeyConstraint("action_id", "sequence"),
    CheckConstraint("sequence >= 0", name="ck_authorization_events_sequence"),
    CheckConstraint(
        "kind IN ('GRANTED', 'DENIED', 'AUTHORIZED', 'REVOKED', 'READ_FAILED')",
        name="ck_authorization_events_kind",
    ),
    CheckConstraint(
        "(kind = 'DENIED' AND reason IS NOT NULL) OR "
        "(kind <> 'DENIED' AND reason IS NULL)",
        name="ck_authorization_events_reason_presence",
    ),
    CheckConstraint(
        "reason IS NULL OR reason IN ("
        "'NO_APPROVAL', 'PROOF_INVALID', 'GRANT_NOT_FOUND', 'SCOPE_MISMATCH', "
        "'EXPIRED', 'REVOKED', 'CONSUMED', 'WORKER_NOT_FOUND', "
        "'WORKER_READ_FAILED')",
        name="ck_authorization_events_reason_value",
    ),
)


_Result = TypeVar("_Result")


class PostgreSQLAuthorizationStore:
    """Each public operation owns one short, durable transaction."""

    def __init__(
        self, session_factory: Callable[[], Session], *,
        require_local_session: bool = False,
    ) -> None:
        self._session_factory = session_factory
        self._require_local_session = require_local_session

    @staticmethod
    def _active_local_session(
        session: Session, actor_id: UUID, session_id: UUID, now: datetime,
    ) -> bool:
        # Import here: the local approval schema depends on the C1 grant tables.
        from orchestrator.infrastructure.approval.postgresql import (
            local_approval_actors, local_approval_credentials,
            local_approval_sessions,
        )

        actor = session.execute(select(local_approval_actors.c.actor_id)
            .where(local_approval_actors.c.actor_id == actor_id)
            .with_for_update()).one_or_none()
        if actor is None:
            return False
        active = session.execute(select(local_approval_sessions.c.credential_id)
            .where(local_approval_sessions.c.session_id == session_id)
            .where(local_approval_sessions.c.actor_id == actor_id)
            .where(local_approval_sessions.c.issued_at <= now)
            .where(local_approval_sessions.c.expires_at > now)
            .where(local_approval_sessions.c.revoked_at.is_(None))
            .with_for_update()).one_or_none()
        if active is None:
            return False
        credential = session.execute(select(local_approval_credentials.c.revoked_at)
            .where(local_approval_credentials.c.credential_id == active.credential_id)
            .where(local_approval_credentials.c.actor_id == actor_id)).one_or_none()
        return credential is not None and credential.revoked_at is None

    def _run(self, operation: Callable[[Session], _Result]) -> _Result:
        session: Session | None = None
        failed = False
        result: _Result | None = None
        try:
            session = self._session_factory()
            result = operation(session)
            session.commit()
        except Exception:
            failed = True
            if session is not None:
                try:
                    session.rollback()
                except Exception:
                    pass
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    failed = True
        if failed:
            raise AuthorizationError(AuthorizationErrorCode.AUDIT_FAILURE) from None
        return result  # type: ignore[return-value]

    @staticmethod
    def _next_sequence(session: Session, action_id: UUID) -> int:
        latest = session.execute(
            select(authorization_events.c.sequence)
            .where(authorization_events.c.action_id == action_id)
            .order_by(authorization_events.c.sequence.desc())
            .limit(1)
        ).scalar_one_or_none()
        return 0 if latest is None else latest + 1

    @staticmethod
    def _event(
        session: Session, action_id: UUID, sequence: int,
        kind: AuthorizationEventKind, now: datetime,
        grant_id: UUID | None = None,
        reason: AuthorizationReason | None = None,
    ) -> None:
        session.execute(insert(authorization_events).values(
            action_id=action_id, sequence=sequence, kind=kind.value,
            occurred_at=now, grant_id=grant_id,
            reason=reason.value if reason is not None else None,
        ))

    def issue(self, grant: ActionGrant) -> None:
        if grant.consumed_at is not None or grant.revoked_at is not None:
            raise AuthorizationError(AuthorizationErrorCode.GRANT_DENIED) from None
        def write(session: Session) -> None:
            if self._require_local_session:
                from orchestrator.infrastructure.approval.postgresql import local_approval_requests

                request = session.execute(select(local_approval_requests)
                    .where(local_approval_requests.c.action_id == grant.action_id)
                    .with_for_update()).mappings().one_or_none()
                if (request is None or request["state"] != "APPROVED"
                    or request["approval_id"] != grant.approval_id
                    or request["actor_id"] != grant.actor_id
                    or request["session_id"] != grant.session_id
                    or request["worker_id"] != grant.resource_id
                    or request["operation"] != grant.operation.value
                    or request["resolved_at"] is None
                    or request["resolved_at"] > grant.issued_at
                    or not self._active_local_session(
                        session, grant.actor_id, grant.session_id, grant.issued_at,
                    )):
                    raise ValueError("local grant scope unavailable")
            session.execute(insert(authorization_grants).values(
                grant_id=grant.grant_id, approval_id=grant.approval_id,
                action_id=grant.action_id, actor_id=grant.actor_id,
                session_id=grant.session_id, operation=grant.operation.value,
                resource_id=grant.resource_id, locality=grant.locality.value,
                issued_at=grant.issued_at, expires_at=grant.expires_at,
                consumed_at=None, revoked_at=None, revoked_by=None,
            ))
            self._event(
                session, grant.action_id, 0, AuthorizationEventKind.GRANTED,
                grant.issued_at, grant.grant_id,
            )
        self._run(write)

    def consume(
        self, grant_id: UUID, actor: VerifiedActorContext,
        proposal: ActionProposal, now: datetime,
    ) -> AuthorizationDecision:
        require_utc_datetime(now)

        def write(session: Session) -> AuthorizationDecision:
            local_session_active = (
                not self._require_local_session or self._active_local_session(
                    session, actor.actor_id, actor.session_id, now,
                )
            )
            row = session.execute(
                select(authorization_grants)
                .where(authorization_grants.c.grant_id == grant_id)
                .with_for_update()
            ).mappings().first()
            if row is None:
                reason = AuthorizationReason.GRANT_NOT_FOUND
                action_id = proposal.action_id
                event_grant_id = None
            else:
                action_id = proposal.action_id
                event_grant_id = grant_id
                if (
                    row["actor_id"] != actor.actor_id
                    or row["session_id"] != actor.session_id
                    or row["action_id"] != proposal.action_id
                    or row["operation"] != proposal.operation.value
                    or row["resource_id"] != proposal.resource_id
                    or row["locality"] != proposal.locality.value
                ):
                    reason = AuthorizationReason.SCOPE_MISMATCH
                elif row["revoked_at"] is not None:
                    reason = AuthorizationReason.REVOKED
                elif not local_session_active:
                    reason = AuthorizationReason.REVOKED
                elif row["consumed_at"] is not None:
                    reason = AuthorizationReason.CONSUMED
                elif now < row["issued_at"] or now >= row["expires_at"]:
                    reason = AuthorizationReason.EXPIRED
                else:
                    reason = None

            sequence = self._next_sequence(session, action_id)
            if reason is not None:
                self._event(
                    session, action_id, sequence, AuthorizationEventKind.DENIED,
                    now, event_grant_id, reason,
                )
                return AuthorizationDecision(authorized=False, reason=reason)

            session.execute(
                update(authorization_grants)
                .where(authorization_grants.c.grant_id == grant_id)
                .values(consumed_at=now)
            )
            self._event(
                session, action_id, sequence, AuthorizationEventKind.AUTHORIZED,
                now, grant_id,
            )
            return AuthorizationDecision(authorized=True, reason=None)

        return self._run(write)

    def revoke(
        self, grant_id: UUID, actor: VerifiedActorContext, now: datetime,
    ) -> bool:
        require_utc_datetime(now)

        def write(session: Session) -> bool:
            row = session.execute(
                select(authorization_grants)
                .where(authorization_grants.c.grant_id == grant_id)
                .with_for_update()
            ).mappings().first()
            if row is None:
                return False
            if row["actor_id"] != actor.actor_id:
                return False
            if row["revoked_at"] is not None or row["consumed_at"] is not None:
                return False
            if now < row["issued_at"] or now >= row["expires_at"]:
                return False
            session.execute(
                update(authorization_grants)
                .where(authorization_grants.c.grant_id == grant_id)
                .values(revoked_at=now, revoked_by=actor.actor_id)
            )
            sequence = self._next_sequence(session, row["action_id"])
            self._event(
                session, row["action_id"], sequence,
                AuthorizationEventKind.REVOKED, now, grant_id,
            )
            return True

        return self._run(write)

    def record_denied(
        self, proposal: ActionProposal, actor: VerifiedActorContext | None,
        now: datetime, reason: AuthorizationReason,
    ) -> None:
        require_utc_datetime(now)

        def write(session: Session) -> None:
            sequence = self._next_sequence(session, proposal.action_id)
            self._event(
                session, proposal.action_id, sequence,
                AuthorizationEventKind.DENIED, now, reason=reason,
            )
        self._run(write)

    def record_read_failed(self, action_id: UUID, now: datetime) -> None:
        require_utc_datetime(now)

        def write(session: Session) -> None:
            row = session.execute(
                select(authorization_grants)
                .where(authorization_grants.c.action_id == action_id)
                .with_for_update()
            ).mappings().first()
            if row is None or row["consumed_at"] is None:
                raise ValueError("read failure requires a consumed grant")
            sequence = self._next_sequence(session, action_id)
            self._event(
                session, action_id, sequence,
                AuthorizationEventKind.READ_FAILED, now, row["grant_id"],
            )
        self._run(write)
