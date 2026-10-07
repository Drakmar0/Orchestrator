"""Passkey-backed initial enrollment and local authenticated sessions."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from functools import wraps
from hashlib import sha256
import hmac
from base64 import urlsafe_b64encode
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from orchestrator.approval.contracts import LocalIdentityError
from orchestrator.authorization.contracts import VerifiedActorContext
from orchestrator.infrastructure.approval.postgresql import PostgreSQLLocalApprovalStore
from orchestrator.infrastructure.approval.webauthn_verifier import (
    CeremonyOptions, LocalWebAuthnVerifier, VerifiedCredential,
)


BOOTSTRAP_LIFETIME = timedelta(minutes=10)
CEREMONY_LIFETIME = timedelta(minutes=2)
SESSION_LIFETIME = timedelta(minutes=15)
RP_ID = "localhost"

def _sanitized(method):
    @wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Exception:
            raise LocalIdentityError("local identity unavailable") from None
    return call


def _token(data: bytes) -> str:
    return urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _digest(token: str) -> bytes:
    return sha256(token.encode("ascii")).digest()


class LocalIdentityService:
    def __init__(
        self,
        store: PostgreSQLLocalApprovalStore,
        verifier: LocalWebAuthnVerifier,
        clock: Callable[[], datetime],
        random_bytes: Callable[[int], bytes],
        *,
        origin: str,
    ) -> None:
        try:
            parsed = urlsplit(origin)
            valid_origin = (
                parsed.scheme == "http"
                and parsed.hostname == "localhost"
                and parsed.username is None
                and parsed.password is None
                and parsed.port is not None
                and 1 <= parsed.port <= 65535
                and origin == f"http://localhost:{parsed.port}"
            )
        except (TypeError, ValueError):
            valid_origin = False
        if not valid_origin:
            raise LocalIdentityError("local identity unavailable") from None
        self._store = store
        self._verifier = verifier
        self._clock = clock
        self._random_bytes = random_bytes
        self._origin = origin

    def _now(self) -> datetime:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise LocalIdentityError("local identity unavailable") from None
        return value.astimezone(timezone.utc)

    def _random(self, size: int) -> bytes:
        value = self._random_bytes(size)
        if not isinstance(value, bytes) or len(value) != size:
            raise LocalIdentityError("local identity unavailable") from None
        return value

    @_sanitized
    def start_first_enrollment(self) -> tuple[str, UUID, CeremonyOptions]:
        now = self._now()
        actor_id = uuid4()
        challenge_id = uuid4()
        code = _token(self._random(24))
        options = self._verifier.begin_registration(actor_id, (), RP_ID)
        created = self._store.start_first_enrollment(
            challenge_id=challenge_id, actor_id=actor_id,
            code_digest=_digest(code), challenge=options.challenge,
            now=now, expires_at=now + BOOTSTRAP_LIFETIME,
            challenge_expires_at=now + CEREMONY_LIFETIME,
        )
        if not created:
            raise LocalIdentityError("local identity unavailable")
        return code, challenge_id, options

    @_sanitized
    def finish_first_enrollment(
        self, code: str, response_json: str, challenge_id: UUID
    ) -> tuple[VerifiedActorContext, str]:
        now = self._now()
        row = self._store.load_bootstrap(challenge_id, now)
        if row is None:
            raise LocalIdentityError("local identity unavailable")
        code_digest, _, challenge, actor_id = row
        if not isinstance(code, str) or not hmac.compare_digest(bytes(code_digest), _digest(code)):
            self._store.note_bootstrap_failure(challenge_id, now)
            raise LocalIdentityError("local identity unavailable")
        try:
            credential = self._verifier.verify_registration(
                response_json, challenge, self._origin, RP_ID,
            )
        except Exception:
            self._store.note_bootstrap_failure(challenge_id, now)
            raise
        recovery_key = _token(self._random(32))
        created = self._store.finish_first_enrollment(
            challenge_id=challenge_id, actor_id=actor_id,
            code_digest=_digest(code), credential_id=credential.credential_id,
            public_key=credential.public_key, sign_count=credential.sign_count,
            recovery_verifier=_digest(recovery_key), now=now,
        )
        if not created:
            raise LocalIdentityError("local identity unavailable")
        # Enrollment is a receipt; only finish_login persists a usable session.
        return VerifiedActorContext(actor_id=actor_id, session_id=uuid4()), recovery_key

    @_sanitized
    def begin_login(self, credential_id: bytes) -> tuple[UUID, CeremonyOptions]:
        now = self._now()
        loaded = self._store.load_active_credential(credential_id)
        if loaded is None:
            raise LocalIdentityError("local identity unavailable")
        actor_id, _, _ = loaded
        challenge_id = uuid4()
        options = self._verifier.begin_authentication((credential_id,), RP_ID)
        self._store.start_login(
            challenge_id=challenge_id, challenge=options.challenge,
            actor_id=actor_id, credential_id=credential_id,
            now=now, expires_at=now + CEREMONY_LIFETIME,
        )
        return challenge_id, options

    @_sanitized
    def finish_login(
        self, challenge_id: UUID, response_json: str
    ) -> tuple[VerifiedActorContext, str, str]:
        now = self._now()
        loaded = self._store.load_login_challenge(challenge_id, now)
        if loaded is None:
            raise LocalIdentityError("local identity unavailable")
        challenge, _, credential_id, public_key, sign_count = loaded
        verified = self._verifier.verify_authentication(
            response_json, challenge,
            VerifiedCredential(credential_id, public_key, sign_count),
            self._origin, RP_ID,
        )
        token, csrf = _token(self._random(32)), _token(self._random(32))
        session_id = uuid4()
        actor_id = self._store.finish_login(
            challenge_id=challenge_id, credential_id=verified.credential_id,
            expected_sign_count=sign_count, new_sign_count=verified.sign_count,
            session_id=session_id, token_digest=_digest(token),
            csrf_digest=_digest(csrf), now=now,
            expires_at=now + SESSION_LIFETIME,
        )
        if actor_id is None:
            raise LocalIdentityError("local identity unavailable")
        return VerifiedActorContext(actor_id=actor_id, session_id=session_id), token, csrf

    @_sanitized
    def resolve_session(self, token: str) -> VerifiedActorContext | None:
        now = self._now()
        if not isinstance(token, str) or not token:
            return None
        row = self._store.resolve_session(_digest(token), now)
        return VerifiedActorContext(actor_id=row[0], session_id=row[1]) if row else None

    @_sanitized
    def verify_csrf(self, token: str, csrf: str) -> bool:
        if not isinstance(token, str) or not token or not isinstance(csrf, str) or not csrf:
            return False
        return self._store.verify_session_csrf(_digest(token), _digest(csrf), self._now())

    @property
    def origin(self) -> str:
        return self._origin

    @_sanitized
    def logout(self, token: str) -> None:
        now = self._now()
        if isinstance(token, str) and token:
            self._store.logout(_digest(token), now)

    @_sanitized
    def begin_sensitive_operation(
        self, session_token: str, purpose: str
    ) -> tuple[UUID, CeremonyOptions]:
        if purpose not in ("ADD_KEY", "REVOKE_KEY"):
            raise LocalIdentityError("local identity unavailable")
        now = self._now()
        active = self._store.load_session_for_assertion(_digest(session_token), now)
        if active is None:
            raise LocalIdentityError("local identity unavailable")
        actor_id, session_id, credential_id, _, _ = active
        options = self._verifier.begin_authentication((credential_id,), RP_ID)
        challenge_id = uuid4()
        self._store.start_sensitive_challenge(
            challenge_id=challenge_id, challenge=options.challenge,
            purpose=purpose, actor_id=actor_id, session_id=session_id,
            credential_id=credential_id, now=now,
            expires_at=now + CEREMONY_LIFETIME,
        )
        return challenge_id, options

    def _verify_sensitive(
        self, session_token: str, challenge_id: UUID,
        response_json: str, purpose: str, now: datetime,
    ) -> tuple[UUID, UUID, bytes, int, int]:
        loaded = self._store.load_sensitive_challenge(
            challenge_id, _digest(session_token), purpose, now,
        )
        if loaded is None:
            raise LocalIdentityError("local identity unavailable")
        challenge, actor_id, session_id, credential_id, public_key, count = loaded
        verified = self._verifier.verify_authentication(
            response_json, challenge,
            VerifiedCredential(credential_id, public_key, count),
            self._origin, RP_ID,
        )
        return actor_id, session_id, verified.credential_id, count, verified.sign_count

    @_sanitized
    def begin_add_credential(
        self, session_token: str, fresh_challenge_id: UUID,
        fresh_assertion_json: str,
    ) -> tuple[UUID, CeremonyOptions]:
        now = self._now()
        actor_id, session_id, _, old_count, new_count = self._verify_sensitive(
            session_token, fresh_challenge_id, fresh_assertion_json, "ADD_KEY", now,
        )
        consumed_actor = self._store.consume_sensitive_challenge(
            challenge_id=fresh_challenge_id, token_digest=_digest(session_token),
            purpose="ADD_KEY", expected_sign_count=old_count,
            new_sign_count=new_count, now=now,
        )
        if consumed_actor != actor_id:
            raise LocalIdentityError("local identity unavailable")
        challenge_id = uuid4()
        options = self._verifier.begin_registration(actor_id, (), RP_ID)
        self._store.start_add_registration(
            challenge_id=challenge_id, challenge=options.challenge,
            actor_id=actor_id, session_id=session_id, now=now,
            expires_at=now + CEREMONY_LIFETIME,
        )
        return challenge_id, options

    @_sanitized
    def finish_add_credential(
        self, session_token: str, challenge_id: UUID, response_json: str
    ) -> None:
        now = self._now()
        loaded = self._store.load_add_registration(
            challenge_id, _digest(session_token), now,
        )
        if loaded is None:
            raise LocalIdentityError("local identity unavailable")
        challenge, actor_id, _ = loaded
        verified = self._verifier.verify_registration(
            response_json, challenge, self._origin, RP_ID,
        )
        added = self._store.finish_add_registration(
            challenge_id=challenge_id, token_digest=_digest(session_token),
            credential_id=verified.credential_id,
            public_key=verified.public_key, sign_count=verified.sign_count,
            now=now,
        )
        if not added:
            raise LocalIdentityError("local identity unavailable")

    @_sanitized
    def revoke_credential(
        self, session_token: str, fresh_challenge_id: UUID,
        fresh_assertion_json: str, credential_id: bytes,
    ) -> None:
        now = self._now()
        _, _, _, old_count, new_count = self._verify_sensitive(
            session_token, fresh_challenge_id, fresh_assertion_json,
            "REVOKE_KEY", now,
        )
        revoked = self._store.revoke_credential(
            challenge_id=fresh_challenge_id, token_digest=_digest(session_token),
            expected_sign_count=old_count, new_sign_count=new_count,
            target_credential_id=credential_id, now=now,
        )
        if not revoked:
            raise LocalIdentityError("local identity unavailable")

    @_sanitized
    def begin_recovery(self, recovery_key: str) -> tuple[UUID, CeremonyOptions]:
        now = self._now()
        actor = self._store.load_recovery_actor(_digest(recovery_key))
        if actor is None:
            raise LocalIdentityError("local identity unavailable")
        actor_id, excluded_ids = actor
        challenge_id = uuid4()
        options = self._verifier.begin_registration(actor_id, excluded_ids, RP_ID)
        self._store.start_recovery_challenge(
            challenge_id=challenge_id, challenge=options.challenge,
            actor_id=actor_id, now=now,
            expires_at=now + CEREMONY_LIFETIME,
        )
        return challenge_id, options

    @_sanitized
    def recover_local_actor(
        self, recovery_key: str, replacement_response_json: str,
        challenge_id: UUID,
    ) -> str:
        now = self._now()
        loaded = self._store.load_recovery_challenge(challenge_id, now)
        if loaded is None:
            raise LocalIdentityError("local identity unavailable")
        challenge, actor_id, verifier_digest = loaded
        old_digest = _digest(recovery_key)
        if not hmac.compare_digest(bytes(verifier_digest), old_digest):
            raise LocalIdentityError("local identity unavailable")
        credential = self._verifier.verify_registration(
            replacement_response_json, challenge, self._origin, RP_ID,
        )
        new_key = _token(self._random(32))
        recovered = self._store.recover_actor(
            challenge_id=challenge_id, actor_id=actor_id,
            old_recovery_verifier=old_digest,
            new_recovery_verifier=_digest(new_key),
            credential_id=credential.credential_id,
            public_key=credential.public_key,
            sign_count=credential.sign_count, now=now,
        )
        if not recovered:
            raise LocalIdentityError("local identity unavailable")
        return new_key
