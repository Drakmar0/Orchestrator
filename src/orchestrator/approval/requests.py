"""Exact one-action approval requests; the browser never makes a proof."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import wraps
from hashlib import sha256
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from orchestrator.infrastructure.approval.postgresql import PostgreSQLLocalApprovalStore
from orchestrator.infrastructure.approval.webauthn_verifier import (
    CeremonyOptions, LocalWebAuthnVerifier, VerifiedCredential,
)


class LocalApprovalError(RuntimeError):
    """A request could not be verified, changed, or read safely."""


@dataclass(frozen=True, slots=True)
class RequestView:
    state: str
    action_id: UUID
    operation: str
    worker_id: UUID
    expires_at: datetime


def _sanitized(method):
    @wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Exception:
            raise LocalApprovalError("local approval unavailable") from None
    return call


def _digest(token: str) -> bytes:
    return sha256(token.encode("ascii")).digest()


class LocalApprovalService:
    def __init__(
        self, store: PostgreSQLLocalApprovalStore,
        verifier: LocalWebAuthnVerifier,
        clock: Callable[[], datetime],
        notifier: Callable[[UUID], None],
        *, origin: str,
    ) -> None:
        try:
            parsed = urlsplit(origin)
            valid = (
                parsed.scheme == "http" and parsed.hostname == "localhost"
                and parsed.username is None and parsed.password is None
                and parsed.port is not None and 1 <= parsed.port <= 65535
                and origin == f"http://localhost:{parsed.port}"
            )
        except (TypeError, ValueError):
            valid = False
        if not valid:
            raise LocalApprovalError("local approval unavailable") from None
        self._store = store
        self._verifier = verifier
        self._clock = clock
        self._notifier = notifier
        self._origin = origin

    @property
    def origin(self) -> str:
        return self._origin

    def _now(self) -> datetime:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise LocalApprovalError("local approval unavailable")
        return value.astimezone(timezone.utc)

    def _notify(self, action_id: UUID) -> None:
        try:
            self._notifier(action_id)
        except Exception:
            # Durable state was already committed; polling still observes it.
            pass

    @_sanitized
    def read_request(self, session_token: str, action_id: UUID) -> RequestView:
        now = self._now()
        row = self._store.request_for_token(_digest(session_token), action_id, now)
        if row is None:
            raise LocalApprovalError("local approval unavailable")
        return RequestView(
            state=row["state"], action_id=row["action_id"],
            operation=row["operation"], worker_id=row["worker_id"],
            expires_at=row["expires_at"],
        )

    @_sanitized
    def begin_assertion(
        self, session_token: str, action_id: UUID
    ) -> tuple[UUID, CeremonyOptions]:
        now = self._now()
        digest = _digest(session_token)
        request = self._store.request_for_token(digest, action_id, now)
        active = self._store.load_session_for_assertion(digest, now)
        if request is None or request["state"] != "PENDING" or active is None:
            raise LocalApprovalError("local approval unavailable")
        credential_id = active[2]
        options = self._verifier.begin_authentication((credential_id,), "localhost")
        challenge_id = uuid4()
        created = self._store.start_approval_assertion(
            token_digest=digest, action_id=action_id,
            challenge_id=challenge_id, challenge=options.challenge,
            now=now, expires_at=now + timedelta(minutes=2),
        )
        if not created:
            raise LocalApprovalError("local approval unavailable")
        return challenge_id, options

    @_sanitized
    def approve(
        self, session_token: str, action_id: UUID,
        challenge_id: UUID, response_json: str,
    ) -> None:
        now = self._now()
        digest = _digest(session_token)
        loaded = self._store.load_approval_assertion(digest, action_id, challenge_id, now)
        if loaded is None:
            raise LocalApprovalError("local approval unavailable")
        challenge, credential_id, public_key, count = loaded
        verified = self._verifier.verify_authentication(
            response_json, challenge,
            VerifiedCredential(credential_id, public_key, count),
            self._origin, "localhost",
        )
        committed = self._store.approve_request(
            token_digest=digest, action_id=action_id, challenge_id=challenge_id,
            credential_id=verified.credential_id,
            expected_sign_count=count, new_sign_count=verified.sign_count,
            approval_id=uuid4(), now=now,
        )
        if not committed:
            raise LocalApprovalError("local approval unavailable")
        self._notify(action_id)

    @_sanitized
    def deny(self, session_token: str, action_id: UUID) -> None:
        now = self._now()
        if not self._store.deny_request(_digest(session_token), action_id, now):
            raise LocalApprovalError("local approval unavailable")
        self._notify(action_id)
