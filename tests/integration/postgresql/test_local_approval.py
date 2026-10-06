"""Real PostgreSQL gate for the local identity and approval schema."""

from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, insert, inspect, select
from sqlalchemy.exc import IntegrityError

from orchestrator.infrastructure.approval.postgresql import LOCAL_APPROVAL_METADATA


pytestmark = pytest.mark.postgres_integration


def test_approval_revision_and_six_tables(isolated_v02c1b_database):
    assert isolated_v02c1b_database.current_revision() == ("0007_v02c1b_local_approval",)
    with isolated_v02c1b_database.connect() as connection:
        actual = {
            name for name in inspect(connection).get_table_names()
            if name.startswith("local_approval_")
        }
    assert actual == set(LOCAL_APPROVAL_METADATA.tables)


def test_closed_request_status_operation_and_positive_window(isolated_v02c1b_database):
    tables = LOCAL_APPROVAL_METADATA.tables
    now = datetime.now(timezone.utc)
    actor_id, session_id, worker_id = uuid4(), uuid4(), uuid4()
    with isolated_v02c1b_database.engine.begin() as connection:
        connection.execute(insert(tables["local_approval_actors"]).values(
            actor_id=actor_id, recovery_verifier=b"a" * 32, created_at=now,
        ))
        connection.execute(insert(tables["local_approval_credentials"]).values(
            credential_id=b"credential-a", actor_id=actor_id, public_key=b"public-key",
            sign_count=1, created_at=now,
        ))
        connection.execute(insert(tables["local_approval_sessions"]).values(
            session_id=session_id, actor_id=actor_id, credential_id=b"credential-a",
            token_digest=b"t" * 32, csrf_digest=b"c" * 32,
            issued_at=now, expires_at=now + timedelta(minutes=15),
        ))
    for overrides in (
        {"state": "UNREVIEWED"},
        {"operation": "SHELL"},
        {"expires_at": now},
    ):
        values = dict(
            action_id=uuid4(), actor_id=actor_id, session_id=session_id,
            worker_id=worker_id, operation="WORKER_STATUS_READ", state="PENDING",
            created_at=now, expires_at=now + timedelta(seconds=60),
        ) | overrides
        with pytest.raises(IntegrityError):
            with isolated_v02c1b_database.engine.begin() as connection:
                connection.execute(insert(tables["local_approval_requests"]).values(**values))


def test_unique_session_token_and_challenge_value(isolated_v02c1b_database):
    tables = LOCAL_APPROVAL_METADATA.tables
    now = datetime.now(timezone.utc)
    actor_id = uuid4()
    with isolated_v02c1b_database.engine.begin() as connection:
        connection.execute(insert(tables["local_approval_actors"]).values(
            actor_id=actor_id, recovery_verifier=b"r" * 32, created_at=now,
        ))
        connection.execute(insert(tables["local_approval_credentials"]).values(
            credential_id=b"unique-test-key", actor_id=actor_id,
            public_key=b"public-key", sign_count=0, created_at=now,
        ))
        connection.execute(insert(tables["local_approval_sessions"]).values(
            session_id=uuid4(), actor_id=actor_id, credential_id=b"unique-test-key",
            token_digest=b"u" * 32, csrf_digest=b"v" * 32,
            issued_at=now, expires_at=now + timedelta(minutes=15),
        ))
        connection.execute(insert(tables["local_approval_challenges"]).values(
            challenge_id=uuid4(), challenge=b"one-use-challenge", kind="REGISTER",
            actor_id=uuid4(), issued_at=now, expires_at=now + timedelta(minutes=2),
        ))
    with pytest.raises(IntegrityError):
        with isolated_v02c1b_database.engine.begin() as connection:
            connection.execute(insert(tables["local_approval_sessions"]).values(
                session_id=uuid4(), actor_id=actor_id, credential_id=b"unique-test-key",
                token_digest=b"u" * 32, csrf_digest=b"different" * 4,
                issued_at=now, expires_at=now + timedelta(minutes=15),
            ))
    with pytest.raises(IntegrityError):
        with isolated_v02c1b_database.engine.begin() as connection:
            connection.execute(insert(tables["local_approval_challenges"]).values(
                challenge_id=uuid4(), challenge=b"one-use-challenge", kind="REGISTER",
                actor_id=uuid4(), issued_at=now, expires_at=now + timedelta(minutes=2),
            ))


def _fresh_identity_service(database, clock):
    from sqlalchemy.orm import Session
    from orchestrator.approval.identity import LocalIdentityService
    from orchestrator.infrastructure.approval.postgresql import PostgreSQLLocalApprovalStore
    from orchestrator.infrastructure.approval.webauthn_verifier import LocalWebAuthnVerifier

    tables = LOCAL_APPROVAL_METADATA.tables
    with database.engine.begin() as connection:
        for name in (
            "local_approval_challenges", "local_approval_requests", "local_approval_sessions",
            "local_approval_credentials", "local_approval_actors", "local_approval_bootstrap",
        ):
            connection.execute(delete(tables[name]))
    store = PostgreSQLLocalApprovalStore(lambda: Session(database.engine))
    return LocalIdentityService(store, LocalWebAuthnVerifier(), clock, os.urandom,
                                origin="http://localhost:8123")


def test_first_enrollment_login_replay_expiry_and_logout(isolated_v02c1b_database):
    from tests.infrastructure.approval.test_webauthn_verifier import _assertion, _registration

    now = [datetime(2026, 10, 6, 12, tzinfo=timezone.utc)]
    service = _fresh_identity_service(isolated_v02c1b_database, lambda: now[0])
    code, challenge_id, options = service.start_first_enrollment()
    response, private = _registration(options.challenge)
    with pytest.raises(Exception):
        service.finish_first_enrollment("wrong", response, challenge_id)
    context, recovery_key = service.finish_first_enrollment(code, response, challenge_id)
    assert context.actor_id
    assert len(recovery_key) >= 32
    with pytest.raises(Exception):
        service.finish_first_enrollment(code, response, challenge_id)
    with pytest.raises(Exception):
        service.start_first_enrollment()
    tables = LOCAL_APPROVAL_METADATA.tables
    with isolated_v02c1b_database.connect() as connection:
        credential_id = connection.execute(select(tables["local_approval_credentials"].c.credential_id)).scalar_one()
        stored = connection.execute(select(tables["local_approval_bootstrap"].c.code_digest)).scalar_one()
    assert code.encode() != stored
    assert recovery_key.encode() != stored
    login_id, login_options = service.begin_login(credential_id)
    assertion = _assertion(login_options.challenge, private)
    actor, token, csrf = service.finish_login(login_id, assertion)
    assert actor.actor_id == context.actor_id
    assert service.resolve_session(token) == actor
    assert token != csrf
    with isolated_v02c1b_database.connect() as connection:
        session_row = connection.execute(select(
            tables["local_approval_sessions"].c.token_digest,
            tables["local_approval_sessions"].c.csrf_digest,
        )).one()
    assert bytes(session_row.token_digest) == sha256(token.encode()).digest()
    assert bytes(session_row.csrf_digest) == sha256(csrf.encode()).digest()
    assert token.encode() != bytes(session_row.token_digest)
    with pytest.raises(Exception):
        service.finish_login(login_id, assertion)
    service.logout(token)
    assert service.resolve_session(token) is None
    login_id, login_options = service.begin_login(credential_id)
    actor, token, _ = service.finish_login(login_id, _assertion(login_options.challenge, private, count=3))
    now[0] += timedelta(minutes=15)
    assert service.resolve_session(token) is None


def test_invalid_registration_does_not_create_actor(isolated_v02c1b_database):
    service = _fresh_identity_service(
        isolated_v02c1b_database, lambda: datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
    )
    code, challenge_id, _ = service.start_first_enrollment()
    with pytest.raises(Exception, match="local identity unavailable"):
        service.finish_first_enrollment(code, "{}", challenge_id)
    with isolated_v02c1b_database.connect() as connection:
        assert connection.execute(select(LOCAL_APPROVAL_METADATA.tables["local_approval_actors"])).first() is None


def test_two_simultaneous_first_enrollments_yield_one_actor(isolated_v02c1b_database):
    from tests.infrastructure.approval.test_webauthn_verifier import _registration

    service = _fresh_identity_service(
        isolated_v02c1b_database, lambda: datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
    )
    code, challenge_id, options = service.start_first_enrollment()
    response, _ = _registration(options.challenge)

    def finish():
        try:
            return service.finish_first_enrollment(code, response, challenge_id)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: finish(), range(2)))
    assert sum(result is not None for result in results) == 1
    with isolated_v02c1b_database.connect() as connection:
        assert len(connection.execute(select(LOCAL_APPROVAL_METADATA.tables["local_approval_actors"])).all()) == 1


def test_bootstrap_attempt_limit_and_expired_challenge(isolated_v02c1b_database):
    from tests.infrastructure.approval.test_webauthn_verifier import _registration

    now = [datetime(2026, 10, 6, 12, tzinfo=timezone.utc)]
    service = _fresh_identity_service(isolated_v02c1b_database, lambda: now[0])
    code, challenge_id, options = service.start_first_enrollment()
    response, _ = _registration(options.challenge)
    for _ in range(5):
        with pytest.raises(Exception):
            service.finish_first_enrollment("wrong", response, challenge_id)
    with pytest.raises(Exception):
        service.finish_first_enrollment(code, response, challenge_id)
    with isolated_v02c1b_database.connect() as connection:
        assert connection.execute(select(LOCAL_APPROVAL_METADATA.tables["local_approval_actors"])).first() is None
    now[0] += timedelta(minutes=2)
    with pytest.raises(Exception):
        service.finish_first_enrollment(code, response, challenge_id)


def test_login_rejects_missing_uv_and_expired_challenge(isolated_v02c1b_database):
    from tests.infrastructure.approval.test_webauthn_verifier import _assertion, _registration

    now = [datetime(2026, 10, 6, 12, tzinfo=timezone.utc)]
    service = _fresh_identity_service(isolated_v02c1b_database, lambda: now[0])
    code, challenge_id, options = service.start_first_enrollment()
    response, private = _registration(options.challenge)
    service.finish_first_enrollment(code, response, challenge_id)
    with isolated_v02c1b_database.connect() as connection:
        credential_id = connection.execute(select(LOCAL_APPROVAL_METADATA.tables["local_approval_credentials"].c.credential_id)).scalar_one()
    login_id, login_options = service.begin_login(credential_id)
    with pytest.raises(Exception):
        service.finish_login(login_id, _assertion(login_options.challenge, private, uv=False))
    now[0] += timedelta(minutes=2)
    with pytest.raises(Exception):
        service.finish_login(login_id, _assertion(login_options.challenge, private))


def test_two_simultaneous_bootstrap_starts_yield_one_code(isolated_v02c1b_database):
    service = _fresh_identity_service(
        isolated_v02c1b_database, lambda: datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
    )

    def start():
        try:
            return service.start_first_enrollment()
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: start(), range(2)))
    assert sum(result is not None for result in results) == 1
    with isolated_v02c1b_database.connect() as connection:
        assert len(connection.execute(select(LOCAL_APPROVAL_METADATA.tables["local_approval_bootstrap"])).all()) == 1
