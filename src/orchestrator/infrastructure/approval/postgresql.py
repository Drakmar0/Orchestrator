"""Durable local passkey identity and request schema.

Runtime code never creates tables or applies migrations. Each store operation
receives a fresh session and owns exactly one short transaction.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import hmac
from typing import TypeVar
from uuid import UUID

from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKey, Integer, LargeBinary,
    MetaData, String, Table, UniqueConstraint, Uuid, insert, select, text, update,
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

    @staticmethod
    def _enrollment_lock(session: Session) -> None:
        # Serializes the empty-table first enrollment as well as the finish.
        session.execute(text("SELECT pg_advisory_xact_lock(7245817201)"))

    def start_first_enrollment(
        self, *, challenge_id: UUID, actor_id: UUID, code_digest: bytes,
        challenge: bytes, now: datetime, expires_at: datetime,
        challenge_expires_at: datetime,
    ) -> bool:
        def write(session: Session) -> bool:
            self._enrollment_lock(session)
            if session.execute(select(local_approval_actors.c.actor_id).limit(1)).first():
                return False
            active = session.execute(
                select(local_approval_bootstrap.c.bootstrap_id)
                .where(local_approval_bootstrap.c.used_at.is_(None))
                .where(local_approval_bootstrap.c.expires_at > now)
                .limit(1)
            ).first()
            if active is not None:
                return False
            session.execute(insert(local_approval_bootstrap).values(
                bootstrap_id=challenge_id, code_digest=code_digest,
                issued_at=now, expires_at=expires_at, used_at=None,
                failed_attempts=0,
            ))
            session.execute(insert(local_approval_challenges).values(
                challenge_id=challenge_id, challenge=challenge, kind="REGISTER",
                actor_id=actor_id, issued_at=now,
                expires_at=challenge_expires_at, used_at=None,
            ))
            return True
        return self._run(write)

    def load_bootstrap(self, challenge_id: UUID, now: datetime):
        def read(session: Session):
            row = session.execute(
                select(
                    local_approval_bootstrap.c.code_digest,
                    local_approval_bootstrap.c.failed_attempts,
                    local_approval_challenges.c.challenge,
                    local_approval_challenges.c.actor_id,
                )
                .join(local_approval_challenges,
                      local_approval_bootstrap.c.bootstrap_id == local_approval_challenges.c.challenge_id)
                .where(local_approval_bootstrap.c.bootstrap_id == challenge_id)
                .where(local_approval_bootstrap.c.used_at.is_(None))
                .where(local_approval_bootstrap.c.expires_at > now)
                .where(local_approval_bootstrap.c.failed_attempts < 5)
                .where(local_approval_challenges.c.used_at.is_(None))
                .where(local_approval_challenges.c.expires_at > now)
                .where(local_approval_challenges.c.kind == "REGISTER")
            ).one_or_none()
            return tuple(row) if row is not None else None
        return self._run(read)

    def note_bootstrap_failure(self, challenge_id: UUID, now: datetime) -> None:
        def write(session: Session) -> None:
            session.execute(update(local_approval_bootstrap)
                .where(local_approval_bootstrap.c.bootstrap_id == challenge_id)
                .where(local_approval_bootstrap.c.used_at.is_(None))
                .where(local_approval_bootstrap.c.expires_at > now)
                .where(local_approval_bootstrap.c.failed_attempts < 5)
                .values(failed_attempts=local_approval_bootstrap.c.failed_attempts + 1))
        self._run(write)

    def finish_first_enrollment(
        self, *, challenge_id: UUID, actor_id: UUID, code_digest: bytes,
        credential_id: bytes, public_key: bytes, sign_count: int,
        recovery_verifier: bytes, now: datetime,
    ) -> bool:
        def write(session: Session) -> bool:
            self._enrollment_lock(session)
            if session.execute(select(local_approval_actors.c.actor_id).limit(1)).first():
                return False
            row = session.execute(
                select(local_approval_bootstrap.c.code_digest,
                       local_approval_bootstrap.c.failed_attempts,
                       local_approval_challenges.c.actor_id)
                .join(local_approval_challenges,
                      local_approval_bootstrap.c.bootstrap_id == local_approval_challenges.c.challenge_id)
                .where(local_approval_bootstrap.c.bootstrap_id == challenge_id)
                .where(local_approval_bootstrap.c.used_at.is_(None))
                .where(local_approval_bootstrap.c.expires_at > now)
                .where(local_approval_challenges.c.used_at.is_(None))
                .where(local_approval_challenges.c.expires_at > now)
                .where(local_approval_challenges.c.kind == "REGISTER")
                .with_for_update(of=local_approval_bootstrap)
            ).one_or_none()
            if row is None or row.failed_attempts >= 5 or row.actor_id != actor_id:
                return False
            if not hmac.compare_digest(bytes(row.code_digest), code_digest):
                return False
            session.execute(insert(local_approval_actors).values(
                actor_id=actor_id, recovery_verifier=recovery_verifier,
                created_at=now, recovery_rotated_at=None,
            ))
            session.execute(insert(local_approval_credentials).values(
                credential_id=credential_id, actor_id=actor_id,
                public_key=public_key, sign_count=sign_count,
                created_at=now, revoked_at=None,
            ))
            session.execute(update(local_approval_bootstrap)
                .where(local_approval_bootstrap.c.bootstrap_id == challenge_id)
                .values(used_at=now))
            session.execute(update(local_approval_challenges)
                .where(local_approval_challenges.c.challenge_id == challenge_id)
                .values(used_at=now))
            return True
        return self._run(write)

    def load_active_credential(self, credential_id: bytes):
        def read(session: Session):
            row = session.execute(select(
                local_approval_credentials.c.actor_id,
                local_approval_credentials.c.public_key,
                local_approval_credentials.c.sign_count,
            ).where(local_approval_credentials.c.credential_id == credential_id)
             .where(local_approval_credentials.c.revoked_at.is_(None))).one_or_none()
            return tuple(row) if row is not None else None
        return self._run(read)

    def start_login(
        self, *, challenge_id: UUID, challenge: bytes, actor_id: UUID,
        credential_id: bytes, now: datetime, expires_at: datetime,
    ) -> None:
        def write(session: Session) -> None:
            session.execute(insert(local_approval_challenges).values(
                challenge_id=challenge_id, challenge=challenge, kind="LOGIN",
                actor_id=actor_id, credential_id=credential_id,
                issued_at=now, expires_at=expires_at, used_at=None,
            ))
        self._run(write)

    def load_login_challenge(self, challenge_id: UUID, now: datetime):
        def read(session: Session):
            row = session.execute(select(
                local_approval_challenges.c.challenge,
                local_approval_challenges.c.actor_id,
                local_approval_challenges.c.credential_id,
                local_approval_credentials.c.public_key,
                local_approval_credentials.c.sign_count,
            ).join(local_approval_credentials,
                   local_approval_challenges.c.credential_id == local_approval_credentials.c.credential_id)
             .where(local_approval_challenges.c.challenge_id == challenge_id)
             .where(local_approval_challenges.c.kind == "LOGIN")
             .where(local_approval_challenges.c.used_at.is_(None))
             .where(local_approval_challenges.c.expires_at > now)
             .where(local_approval_credentials.c.revoked_at.is_(None))).one_or_none()
            return tuple(row) if row is not None else None
        return self._run(read)

    def finish_login(
        self, *, challenge_id: UUID, credential_id: bytes,
        expected_sign_count: int, new_sign_count: int,
        session_id: UUID, token_digest: bytes, csrf_digest: bytes,
        now: datetime, expires_at: datetime,
    ) -> UUID | None:
        def write(session: Session) -> UUID | None:
            row = session.execute(select(
                local_approval_challenges.c.actor_id,
                local_approval_challenges.c.credential_id,
            ).where(local_approval_challenges.c.challenge_id == challenge_id)
             .where(local_approval_challenges.c.kind == "LOGIN")
             .where(local_approval_challenges.c.used_at.is_(None))
             .where(local_approval_challenges.c.expires_at > now)
             .with_for_update()).one_or_none()
            if row is None or row.credential_id != credential_id:
                return None
            credential = session.execute(select(local_approval_credentials)
                .where(local_approval_credentials.c.credential_id == credential_id)
                .with_for_update()).one_or_none()
            if (credential is None or credential.revoked_at is not None
                    or credential.actor_id != row.actor_id
                    or credential.sign_count != expected_sign_count):
                return None
            session.execute(update(local_approval_credentials)
                .where(local_approval_credentials.c.credential_id == credential_id)
                .values(sign_count=new_sign_count))
            session.execute(update(local_approval_challenges)
                .where(local_approval_challenges.c.challenge_id == challenge_id)
                .values(used_at=now))
            session.execute(insert(local_approval_sessions).values(
                session_id=session_id, actor_id=row.actor_id,
                credential_id=credential_id, token_digest=token_digest,
                csrf_digest=csrf_digest, issued_at=now,
                expires_at=expires_at, revoked_at=None,
            ))
            return row.actor_id
        return self._run(write)

    def resolve_session(self, token_digest: bytes, now: datetime):
        def read(session: Session):
            row = session.execute(select(
                local_approval_sessions.c.actor_id,
                local_approval_sessions.c.session_id,
                local_approval_sessions.c.token_digest,
            ).join(local_approval_credentials,
                   local_approval_sessions.c.credential_id == local_approval_credentials.c.credential_id)
             .where(local_approval_sessions.c.token_digest == token_digest)
             .where(local_approval_sessions.c.expires_at > now)
             .where(local_approval_sessions.c.revoked_at.is_(None))
             .where(local_approval_sessions.c.actor_id == local_approval_credentials.c.actor_id)
             .where(local_approval_credentials.c.revoked_at.is_(None))).one_or_none()
            if row is None or not hmac.compare_digest(bytes(row.token_digest), token_digest):
                return None
            return row.actor_id, row.session_id
        return self._run(read)

    def logout(self, token_digest: bytes, now: datetime) -> None:
        def write(session: Session) -> None:
            session.execute(update(local_approval_sessions)
                .where(local_approval_sessions.c.token_digest == token_digest)
                .where(local_approval_sessions.c.revoked_at.is_(None))
                .where(local_approval_sessions.c.issued_at <= now)
                .values(revoked_at=now))
        self._run(write)
