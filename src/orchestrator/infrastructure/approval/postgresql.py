"""Durable local passkey identity and request schema.

Runtime code never creates tables or applies migrations. Each store operation
receives a fresh session and owns exactly one short transaction.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKey, Integer, LargeBinary,
    MetaData, String, Table, UniqueConstraint, Uuid,
)
from sqlalchemy.orm import Session


LOCAL_APPROVAL_METADATA = MetaData()

local_approval_bootstrap = Table(
    "local_approval_bootstrap", LOCAL_APPROVAL_METADATA,
    Column("bootstrap_id", Uuid(), primary_key=True),
    Column("code_digest", LargeBinary(), nullable=False),
    Column("issued_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("used_at", DateTime(timezone=True)),
    Column("failed_attempts", Integer(), nullable=False),
    UniqueConstraint("code_digest", name="uq_local_approval_bootstrap_digest"),
    CheckConstraint("expires_at > issued_at", name="ck_local_approval_bootstrap_window"),
    CheckConstraint("used_at IS NULL OR used_at >= issued_at", name="ck_local_approval_bootstrap_use"),
    CheckConstraint("failed_attempts BETWEEN 0 AND 5", name="ck_local_approval_bootstrap_attempts"),
)

local_approval_actors = Table(
    "local_approval_actors", LOCAL_APPROVAL_METADATA,
    Column("actor_id", Uuid(), primary_key=True),
    Column("recovery_verifier", LargeBinary(), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("recovery_rotated_at", DateTime(timezone=True)),
)

local_approval_credentials = Table(
    "local_approval_credentials", LOCAL_APPROVAL_METADATA,
    Column("credential_id", LargeBinary(), primary_key=True),
    Column("actor_id", Uuid(), ForeignKey("local_approval_actors.actor_id"), nullable=False),
    Column("public_key", LargeBinary(), nullable=False),
    Column("sign_count", Integer(), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True)),
    CheckConstraint("sign_count >= 0", name="ck_local_approval_credentials_count"),
    CheckConstraint("revoked_at IS NULL OR revoked_at >= created_at", name="ck_local_approval_credentials_revocation"),
)

local_approval_sessions = Table(
    "local_approval_sessions", LOCAL_APPROVAL_METADATA,
    Column("session_id", Uuid(), primary_key=True),
    Column("actor_id", Uuid(), ForeignKey("local_approval_actors.actor_id"), nullable=False),
    Column("credential_id", LargeBinary(), ForeignKey("local_approval_credentials.credential_id"), nullable=False),
    Column("token_digest", LargeBinary(), nullable=False),
    Column("csrf_digest", LargeBinary(), nullable=False),
    Column("issued_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True)),
    UniqueConstraint("token_digest", name="uq_local_approval_sessions_token"),
    UniqueConstraint("csrf_digest", name="uq_local_approval_sessions_csrf"),
    CheckConstraint("expires_at > issued_at", name="ck_local_approval_sessions_window"),
    CheckConstraint("revoked_at IS NULL OR revoked_at >= issued_at", name="ck_local_approval_sessions_revocation"),
)

local_approval_requests = Table(
    "local_approval_requests", LOCAL_APPROVAL_METADATA,
    Column("action_id", Uuid(), primary_key=True),
    Column("actor_id", Uuid(), ForeignKey("local_approval_actors.actor_id"), nullable=False),
    Column("session_id", Uuid(), ForeignKey("local_approval_sessions.session_id"), nullable=False),
    Column("operation", String(32), nullable=False),
    Column("worker_id", Uuid(), nullable=False),
    Column("state", String(16), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("resolved_at", DateTime(timezone=True)),
    Column("approval_id", Uuid()),
    UniqueConstraint("approval_id", name="uq_local_approval_requests_approval"),
    CheckConstraint("operation = 'WORKER_STATUS_READ'", name="ck_local_approval_requests_operation"),
    CheckConstraint("state IN ('PENDING', 'APPROVED', 'DENIED', 'EXPIRED')", name="ck_local_approval_requests_state"),
    CheckConstraint("expires_at > created_at", name="ck_local_approval_requests_window"),
    CheckConstraint("(state = 'PENDING' AND resolved_at IS NULL AND approval_id IS NULL) OR "
                    "(state = 'APPROVED' AND resolved_at IS NOT NULL AND approval_id IS NOT NULL) OR "
                    "(state IN ('DENIED', 'EXPIRED') AND resolved_at IS NOT NULL AND approval_id IS NULL)",
                    name="ck_local_approval_requests_resolution"),
    CheckConstraint("resolved_at IS NULL OR resolved_at >= created_at", name="ck_local_approval_requests_resolved_time"),
)

local_approval_challenges = Table(
    "local_approval_challenges", LOCAL_APPROVAL_METADATA,
    Column("challenge_id", Uuid(), primary_key=True),
    Column("challenge", LargeBinary(), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("actor_id", Uuid()),
    Column("session_id", Uuid(), ForeignKey("local_approval_sessions.session_id")),
    Column("action_id", Uuid(), ForeignKey("local_approval_requests.action_id")),
    Column("credential_id", LargeBinary(), ForeignKey("local_approval_credentials.credential_id")),
    Column("issued_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("used_at", DateTime(timezone=True)),
    UniqueConstraint("challenge", name="uq_local_approval_challenges_value"),
    CheckConstraint("kind IN ('REGISTER', 'LOGIN', 'APPROVE', 'ADD_KEY', 'REVOKE_KEY', 'RECOVERY')",
                    name="ck_local_approval_challenges_kind"),
    CheckConstraint("expires_at > issued_at", name="ck_local_approval_challenges_window"),
    CheckConstraint("used_at IS NULL OR used_at >= issued_at", name="ck_local_approval_challenges_use"),
)


class LocalApprovalPersistenceError(RuntimeError):
    """Sanitized failure at the local approval database boundary."""


_Result = TypeVar("_Result")


class PostgreSQLLocalApprovalStore:
    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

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
            raise LocalApprovalPersistenceError("local approval persistence failed") from None
        return result  # type: ignore[return-value]
