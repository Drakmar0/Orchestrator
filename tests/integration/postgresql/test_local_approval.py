"""Real PostgreSQL gate for the local identity and approval schema."""

from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import time
from hashlib import sha256
from base64 import urlsafe_b64decode
import json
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

    _clear_local_approval(database)
    store = PostgreSQLLocalApprovalStore(lambda: Session(database.engine))
    return LocalIdentityService(store, LocalWebAuthnVerifier(), clock, os.urandom,
                                origin="http://localhost:8123")


def _clear_local_approval(database):
    tables = LOCAL_APPROVAL_METADATA.tables
    with database.engine.begin() as connection:
        for name in (
            "local_approval_challenges", "local_approval_requests", "local_approval_sessions",
            "local_approval_credentials", "local_approval_actors", "local_approval_bootstrap",
        ):
            connection.execute(delete(tables[name]))


def _http_challenge(options):
    encoded = options["challenge"]
    return urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))


def test_loopback_recovery_rotates_key_and_invalidates_old_session(isolated_v02c1b_database):
    from sqlalchemy.orm import Session
    from starlette.testclient import TestClient
    from tests.infrastructure.approval.test_webauthn_verifier import _assertion, _registration
    from orchestrator.infrastructure.approval.host import compose_local_approval_app

    now = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
    _clear_local_approval(isolated_v02c1b_database)
    app = compose_local_approval_app(
        lambda: Session(isolated_v02c1b_database.engine), object(), 8123,
        clock=lambda: now,
    )
    identity = app.state.identity
    code, challenge_id, options = identity.start_first_enrollment()
    original_response, original_private = _registration(options.challenge)
    _, recovery_key = identity.finish_first_enrollment(code, original_response, challenge_id)
    login_id, login_options = identity.begin_login(b"controlled-credential-id")
    _, old_token, _ = identity.finish_login(
        login_id, _assertion(login_options.challenge, original_private),
    )

    headers = {"origin": "http://localhost:8123"}
    with TestClient(app, base_url="http://localhost:8123") as client:
        started = client.post("/api/recovery/begin", json={"recovery_key": recovery_key},
                              headers=headers)
        assert started.status_code == 200
        replacement_response, replacement_private = _registration(
            _http_challenge(started.json()["options"]),
            credential_id=b"replacement-credential-id",
        )
        finished = client.post("/api/recovery/complete", json={
            "recovery_key": recovery_key,
            "challenge_id": started.json()["challenge_id"],
            "response": json.loads(replacement_response),
        }, headers=headers)
        assert finished.status_code == 200
        rotated_key = finished.json()["recovery_key"]
        assert rotated_key != recovery_key
        assert recovery_key not in finished.text
        assert client.post("/api/recovery/begin", json={"recovery_key": recovery_key},
                           headers=headers).status_code == 403

    assert identity.resolve_session(old_token) is None
    with pytest.raises(Exception):
        identity.begin_login(b"controlled-credential-id")
    new_id, new_options = identity.begin_login(b"replacement-credential-id")
    identity.finish_login(new_id, _assertion(
        new_options.challenge, replacement_private,
        credential_id=b"replacement-credential-id",
    ))


def test_loopback_add_and_revoke_key_require_fresh_verified_assertions(isolated_v02c1b_database):
    from sqlalchemy.orm import Session
    from starlette.testclient import TestClient
    from tests.infrastructure.approval.test_webauthn_verifier import _assertion, _registration
    from orchestrator.infrastructure.approval.host import compose_local_approval_app

    now = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
    _clear_local_approval(isolated_v02c1b_database)
    app = compose_local_approval_app(
        lambda: Session(isolated_v02c1b_database.engine), object(), 8123,
        clock=lambda: now,
    )
    identity = app.state.identity
    code, enrollment_id, enrollment_options = identity.start_first_enrollment()
    original_response, original_private = _registration(enrollment_options.challenge)
    identity.finish_first_enrollment(code, original_response, enrollment_id)
    login_id, login_options = identity.begin_login(b"controlled-credential-id")
    _, token, csrf = identity.finish_login(
        login_id, _assertion(login_options.challenge, original_private),
    )

    headers = {"origin": "http://localhost:8123", "x-orchestrator-csrf": csrf}
    with TestClient(app, base_url="http://localhost:8123") as client:
        client.cookies.set("orchestrator_session", token)
        assert client.post("/api/credentials/add/assertion", json={},
                           headers={"origin": headers["origin"]}).status_code == 403
        assertion = client.post("/api/credentials/add/assertion", json={}, headers=headers)
        assert assertion.status_code == 200
        started = client.post("/api/credentials/add/begin", json={
            "challenge_id": assertion.json()["challenge_id"],
            "response": json.loads(_assertion(
                _http_challenge(assertion.json()["options"]), original_private, count=3,
            )),
        }, headers=headers)
        assert started.status_code == 200
        additional_response, additional_private = _registration(
            _http_challenge(started.json()["options"]),
            credential_id=b"additional-credential-id",
        )
        assert client.post("/api/credentials/add/complete", json={
            "challenge_id": started.json()["challenge_id"],
            "response": json.loads(additional_response),
        }, headers=headers).status_code == 200
        revoke_assertion = client.post("/api/credentials/revoke/assertion", json={},
                                       headers=headers)
        assert revoke_assertion.status_code == 200
        from webauthn.helpers import bytes_to_base64url
        revoked = client.post("/api/credentials/revoke", json={
            "challenge_id": revoke_assertion.json()["challenge_id"],
            "response": json.loads(_assertion(
                _http_challenge(revoke_assertion.json()["options"]),
                original_private, count=4,
            )),
            "credential_id": bytes_to_base64url(b"controlled-credential-id"),
        }, headers=headers)
        assert revoked.status_code == 200

    assert identity.resolve_session(token) is None
    with pytest.raises(Exception):
        identity.begin_login(b"controlled-credential-id")
    new_id, new_options = identity.begin_login(b"additional-credential-id")
    identity.finish_login(new_id, _assertion(
        new_options.challenge, additional_private,
        credential_id=b"additional-credential-id",
    ))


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


def _enrolled_and_logged_in(database):
    from tests.infrastructure.approval.test_webauthn_verifier import _assertion, _registration

    now = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
    service = _fresh_identity_service(database, lambda: now)
    code, challenge_id, options = service.start_first_enrollment()
    response, private = _registration(options.challenge)
    receipt, recovery_key = service.finish_first_enrollment(code, response, challenge_id)
    credential_id = b"controlled-credential-id"
    login_id, login_options = service.begin_login(credential_id)
    actor, token, csrf = service.finish_login(
        login_id, _assertion(login_options.challenge, private)
    )
    assert actor.actor_id == receipt.actor_id
    return service, actor, token, recovery_key, private, now


def test_add_and_revoke_key_need_fresh_verified_assertions(isolated_v02c1b_database):
    from tests.infrastructure.approval.test_webauthn_verifier import _assertion, _registration

    service, actor, token, _, private, now = _enrolled_and_logged_in(isolated_v02c1b_database)
    challenge_id, options = service.begin_sensitive_operation(token, "ADD_KEY")
    with pytest.raises(Exception):
        service.begin_add_credential(
            token, challenge_id, _assertion(options.challenge, private, uv=False, count=3)
        )
    challenge_id, options = service.begin_sensitive_operation(token, "ADD_KEY")
    registration_id, registration_options = service.begin_add_credential(
        token, challenge_id, _assertion(options.challenge, private, count=3)
    )
    response, _ = _registration(registration_options.challenge, credential_id=b"second-key")
    service.finish_add_credential(token, registration_id, response)
    challenge_id, options = service.begin_sensitive_operation(token, "REVOKE_KEY")
    with pytest.raises(Exception):
        service.revoke_credential(
            token, challenge_id, _assertion(options.challenge, private, count=4),
            b"not-this-actor-key",
        )
    challenge_id, options = service.begin_sensitive_operation(token, "REVOKE_KEY")
    service.revoke_credential(
        token, challenge_id, _assertion(options.challenge, private, count=4), b"second-key"
    )
    with isolated_v02c1b_database.connect() as connection:
        second = connection.execute(select(LOCAL_APPROVAL_METADATA.tables["local_approval_credentials"])
            .where(LOCAL_APPROVAL_METADATA.tables["local_approval_credentials"].c.credential_id == b"second-key")).mappings().one()
    assert second["actor_id"] == actor.actor_id
    assert second["revoked_at"] is not None
    challenge_id, options = service.begin_sensitive_operation(token, "REVOKE_KEY")
    with pytest.raises(Exception):
        service.revoke_credential(
            token, challenge_id, _assertion(options.challenge, private, count=5),
            b"controlled-credential-id",
        )
    service.logout(token)
    with pytest.raises(Exception):
        service.begin_sensitive_operation(token, "ADD_KEY")


def test_recovery_rotates_key_and_revokes_unused_grant_atomically(isolated_v02c1b_database):
    from sqlalchemy.orm import Session
    from tests.infrastructure.approval.test_webauthn_verifier import _registration
    from orchestrator.authorization.contracts import ActionGrant, ActionOperation, ActionLocality
    from orchestrator.infrastructure.authorization.postgresql import (
        PostgreSQLAuthorizationStore, authorization_events, authorization_grants,
    )

    service, actor, token, recovery_key, _, now = _enrolled_and_logged_in(isolated_v02c1b_database)
    grant_id, action_id = uuid4(), uuid4()
    authorization = PostgreSQLAuthorizationStore(lambda: Session(isolated_v02c1b_database.engine))
    authorization.issue(ActionGrant(
        grant_id=grant_id, approval_id=uuid4(), action_id=action_id,
        actor_id=actor.actor_id, session_id=actor.session_id,
        operation=ActionOperation.WORKER_STATUS_READ, resource_id=uuid4(),
        locality=ActionLocality.LOCAL, issued_at=now,
        expires_at=now + timedelta(minutes=5), consumed_at=None,
        revoked_at=None,
    ))
    with pytest.raises(Exception):
        service.begin_recovery("wrong-recovery-key")
    challenge_id, options = service.begin_recovery(recovery_key)
    response, _ = _registration(options.challenge, credential_id=b"recovery-key")
    rotated = service.recover_local_actor(recovery_key, response, challenge_id)
    assert rotated != recovery_key
    assert service.resolve_session(token) is None
    with pytest.raises(Exception):
        service.begin_recovery(recovery_key)
    with isolated_v02c1b_database.connect() as connection:
        grant = connection.execute(select(authorization_grants)
            .where(authorization_grants.c.grant_id == grant_id)).mappings().one()
        kinds = connection.execute(select(authorization_events.c.kind)
            .where(authorization_events.c.action_id == action_id)
            .order_by(authorization_events.c.sequence)).scalars().all()
        credentials = connection.execute(select(LOCAL_APPROVAL_METADATA.tables["local_approval_credentials"])).mappings().all()
    assert grant["revoked_at"] == now
    assert kinds == ["GRANTED", "REVOKED"]
    assert {row["credential_id"] for row in credentials if row["revoked_at"] is None} == {b"recovery-key"}


def test_two_simultaneous_recoveries_yield_one_rotation(isolated_v02c1b_database):
    from tests.infrastructure.approval.test_webauthn_verifier import _registration

    service, _, token, recovery_key, _, _ = _enrolled_and_logged_in(isolated_v02c1b_database)
    first_id, first_options = service.begin_recovery(recovery_key)
    second_id, second_options = service.begin_recovery(recovery_key)
    first_response, _ = _registration(first_options.challenge, credential_id=b"replacement-a")
    second_response, _ = _registration(second_options.challenge, credential_id=b"replacement-b")

    def finish(args):
        challenge_id, response = args
        try:
            return service.recover_local_actor(recovery_key, response, challenge_id)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        rotated = list(pool.map(finish, ((first_id, first_response), (second_id, second_response))))
    assert sum(item is not None for item in rotated) == 1
    assert service.resolve_session(token) is None


def test_recovery_race_with_grant_consumption_has_one_terminal_state(isolated_v02c1b_database):
    from sqlalchemy.orm import Session
    from tests.infrastructure.approval.test_webauthn_verifier import _registration
    from orchestrator.authorization.contracts import ActionGrant, ActionProposal, ActionOperation, ActionLocality
    from orchestrator.infrastructure.authorization.postgresql import (
        PostgreSQLAuthorizationStore, authorization_grants,
    )

    service, actor, token, recovery_key, _, now = _enrolled_and_logged_in(isolated_v02c1b_database)
    authorization = PostgreSQLAuthorizationStore(lambda: Session(isolated_v02c1b_database.engine))
    grant_id, action_id, worker_id = uuid4(), uuid4(), uuid4()
    authorization.issue(ActionGrant(
        grant_id=grant_id, approval_id=uuid4(), action_id=action_id,
        actor_id=actor.actor_id, session_id=actor.session_id,
        operation=ActionOperation.WORKER_STATUS_READ, resource_id=worker_id,
        locality=ActionLocality.LOCAL, issued_at=now,
        expires_at=now + timedelta(minutes=5), consumed_at=None, revoked_at=None,
    ))
    proposal = ActionProposal(
        action_id=action_id, operation=ActionOperation.WORKER_STATUS_READ,
        resource_id=worker_id, locality=ActionLocality.LOCAL,
    )
    challenge_id, options = service.begin_recovery(recovery_key)
    response, _ = _registration(options.challenge, credential_id=b"racing-replacement")
    barrier = Barrier(2)

    def recover():
        barrier.wait()
        return service.recover_local_actor(recovery_key, response, challenge_id)

    def consume():
        barrier.wait()
        return authorization.consume(grant_id, actor, proposal, now)

    with ThreadPoolExecutor(max_workers=2) as pool:
        recovery_future = pool.submit(recover)
        consume_future = pool.submit(consume)
        assert recovery_future.result() != recovery_key
        decision = consume_future.result()
    with isolated_v02c1b_database.connect() as connection:
        grant = connection.execute(select(authorization_grants)
            .where(authorization_grants.c.grant_id == grant_id)).mappings().one()
    assert (grant["consumed_at"] is not None) != (grant["revoked_at"] is not None)
    assert decision.authorized == (grant["consumed_at"] is not None)
    assert service.resolve_session(token) is None


def _approval_parts(database):
    from sqlalchemy.orm import Session
    from orchestrator.approval.requests import LocalApprovalService
    from orchestrator.infrastructure.approval.port import LocalPasskeyApprovalPort
    from orchestrator.infrastructure.approval.postgresql import PostgreSQLLocalApprovalStore
    from orchestrator.infrastructure.approval.webauthn_verifier import LocalWebAuthnVerifier

    identity, actor, token, _, private, now = _enrolled_and_logged_in(database)
    clock = [now]
    store = PostgreSQLLocalApprovalStore(lambda: Session(database.engine))
    port = LocalPasskeyApprovalPort(store, lambda: clock[0])
    approval = LocalApprovalService(store, LocalWebAuthnVerifier(), lambda: clock[0],
                                    port.notify, origin="http://localhost:8123")
    return approval, port, actor, token, private, clock


def _wait_for_request(approval, token, action_id):
    for _ in range(200):
        try:
            return approval.read_request(token, action_id)
        except Exception:
            time.sleep(0.01)
    pytest.fail("pending approval request did not become visible")


def test_exact_pending_request_yields_one_verified_proof(isolated_v02c1b_database):
    from tests.infrastructure.approval.test_webauthn_verifier import _assertion
    from sqlalchemy.orm import Session
    from orchestrator.approval.identity import LocalIdentityService
    from orchestrator.infrastructure.approval.postgresql import PostgreSQLLocalApprovalStore
    from orchestrator.infrastructure.approval.webauthn_verifier import LocalWebAuthnVerifier
    from orchestrator.authorization.contracts import ActionProposal, ActionOperation, ActionLocality

    approval, port, actor, token, private, clock = _approval_parts(isolated_v02c1b_database)
    action_id, worker_id = uuid4(), uuid4()
    proposal = ActionProposal(action_id=action_id, operation=ActionOperation.WORKER_STATUS_READ,
                              resource_id=worker_id, locality=ActionLocality.LOCAL)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(port.confirm, actor, proposal)
        pending = _wait_for_request(approval, token, action_id)
        assert (pending.state, pending.action_id, pending.operation, pending.worker_id) == (
            "PENDING", action_id, "WORKER_STATUS_READ", worker_id,
        )
        second_identity = LocalIdentityService(
            PostgreSQLLocalApprovalStore(lambda: Session(isolated_v02c1b_database.engine)),
            LocalWebAuthnVerifier(), lambda: clock[0], os.urandom,
            origin="http://localhost:8123",
        )
        second_login_id, second_options = second_identity.begin_login(b"controlled-credential-id")
        _, other_token, _ = second_identity.finish_login(
            second_login_id, _assertion(second_options.challenge, private, count=3),
        )
        with pytest.raises(Exception):
            approval.begin_assertion(other_token, action_id)
        other_session_id = uuid4()
        from orchestrator.authorization.contracts import VerifiedActorContext
        assert port.confirm(VerifiedActorContext(actor_id=actor.actor_id,
                                                  session_id=other_session_id), proposal) is None
        challenge_id, options = approval.begin_assertion(token, action_id)
        with pytest.raises(Exception):
            approval.approve(token, action_id, challenge_id,
                             _assertion(options.challenge, private, uv=False, count=4))
        approval.approve(token, action_id, challenge_id,
                         _assertion(options.challenge, private, count=4))
        proof = future.result(timeout=3)
    assert proof is not None
    assert (proof.actor_id, proof.session_id, proof.action_id, proof.resource_id) == (
        actor.actor_id, actor.session_id, action_id, worker_id,
    )
    assert proof.occurred_at == clock[0]
    with pytest.raises(Exception):
        approval.approve(token, action_id, challenge_id,
                         _assertion(options.challenge, private, count=4))
    assert port.confirm(actor, proposal) is None


def test_denial_and_deadline_never_return_a_proof(isolated_v02c1b_database):
    from orchestrator.authorization.contracts import ActionProposal, ActionOperation, ActionLocality

    approval, port, actor, token, _, clock = _approval_parts(isolated_v02c1b_database)
    proposal = ActionProposal(action_id=uuid4(), operation=ActionOperation.WORKER_STATUS_READ,
                              resource_id=uuid4(), locality=ActionLocality.LOCAL)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(port.confirm, actor, proposal)
        _wait_for_request(approval, token, proposal.action_id)
        approval.deny(token, proposal.action_id)
        assert future.result(timeout=3) is None
    second = proposal.model_copy(update={"action_id": uuid4()})
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(port.confirm, actor, second)
        _wait_for_request(approval, token, second.action_id)
        clock[0] += timedelta(seconds=60)
        port.notify(second.action_id)
        assert future.result(timeout=3) is None
    with pytest.raises(Exception):
        approval.begin_assertion(token, second.action_id)


def test_concurrent_assertions_approve_exactly_once(isolated_v02c1b_database):
    from tests.infrastructure.approval.test_webauthn_verifier import _assertion
    from orchestrator.authorization.contracts import ActionProposal, ActionOperation, ActionLocality
    from orchestrator.infrastructure.authorization.postgresql import authorization_grants

    approval, port, actor, token, private, _ = _approval_parts(isolated_v02c1b_database)
    proposal = ActionProposal(action_id=uuid4(), operation=ActionOperation.WORKER_STATUS_READ,
                              resource_id=uuid4(), locality=ActionLocality.LOCAL)
    with ThreadPoolExecutor(max_workers=3) as pool:
        confirmation = pool.submit(port.confirm, actor, proposal)
        _wait_for_request(approval, token, proposal.action_id)
        challenge_a, options_a = approval.begin_assertion(token, proposal.action_id)
        challenge_b, options_b = approval.begin_assertion(token, proposal.action_id)
        barrier = Barrier(2)

        def approve(challenge_id, options):
            barrier.wait()
            try:
                approval.approve(token, proposal.action_id, challenge_id,
                                 _assertion(options.challenge, private, count=3))
                return True
            except Exception:
                return False

        attempts = (pool.submit(approve, challenge_a, options_a),
                    pool.submit(approve, challenge_b, options_b))
        assert sum(attempt.result(timeout=5) for attempt in attempts) == 1
        assert confirmation.result(timeout=3) is not None
    with isolated_v02c1b_database.connect() as connection:
        assert connection.execute(select(authorization_grants).where(
            authorization_grants.c.action_id == proposal.action_id,
        )).all() == []


def test_grant_issue_failure_leaves_approved_request_without_replay(isolated_v02c1b_database):
    from tests.infrastructure.approval.test_webauthn_verifier import _assertion
    from orchestrator.authorization.contracts import (
        ActionProposal, ActionOperation, ActionLocality, AuthorizationError,
        AuthorizationErrorCode,
    )
    from orchestrator.authorization.service import ActionAuthorizationService

    approval, port, actor, token, private, clock = _approval_parts(isolated_v02c1b_database)
    proposal = ActionProposal(action_id=uuid4(), operation=ActionOperation.WORKER_STATUS_READ,
                              resource_id=uuid4(), locality=ActionLocality.LOCAL)

    class FailedIssue:
        def __init__(self):
            self.issues = 0

        def issue(self, grant):
            self.issues += 1
            raise RuntimeError("private database failure")

        def record_denied(self, *args):
            pass

    class NoWorkerRead:
        def get(self, worker_id):
            pytest.fail("worker must not be read before grant consumption")

    store = FailedIssue()
    service = ActionAuthorizationService(port, store, NoWorkerRead(), lambda: clock[0], uuid4)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.request_grant, actor, proposal)
        _wait_for_request(approval, token, proposal.action_id)
        challenge_id, options = approval.begin_assertion(token, proposal.action_id)
        approval.approve(token, proposal.action_id, challenge_id,
                         _assertion(options.challenge, private, count=3))
        with pytest.raises(AuthorizationError) as error:
            future.result(timeout=3)
    assert error.value.code is AuthorizationErrorCode.AUDIT_FAILURE
    assert approval.read_request(token, proposal.action_id).state == "APPROVED"
    with pytest.raises(AuthorizationError):
        service.request_grant(actor, proposal)
    assert store.issues == 1


def test_session_guard_denies_grant_after_recovery(isolated_v02c1b_database):
    from sqlalchemy.orm import Session
    from tests.infrastructure.approval.test_webauthn_verifier import _registration
    from orchestrator.authorization.contracts import (
        ActionGrant, ActionOperation, ActionLocality, AuthorizationError,
    )
    from orchestrator.infrastructure.authorization.postgresql import (
        PostgreSQLAuthorizationStore, authorization_grants,
    )

    identity, actor, _, recovery_key, _, now = _enrolled_and_logged_in(isolated_v02c1b_database)
    action_id, approval_id, worker_id = uuid4(), uuid4(), uuid4()
    tables = LOCAL_APPROVAL_METADATA.tables
    with isolated_v02c1b_database.engine.begin() as connection:
        connection.execute(insert(tables["local_approval_requests"]).values(
            action_id=action_id, actor_id=actor.actor_id, session_id=actor.session_id,
            operation="WORKER_STATUS_READ", worker_id=worker_id, state="APPROVED",
            created_at=now, expires_at=now + timedelta(seconds=60),
            resolved_at=now, approval_id=approval_id,
        ))
    challenge_id, options = identity.begin_recovery(recovery_key)
    response, _ = _registration(options.challenge, credential_id=b"guarded-replacement")
    identity.recover_local_actor(recovery_key, response, challenge_id)
    store = PostgreSQLAuthorizationStore(
        lambda: Session(isolated_v02c1b_database.engine), require_local_session=True,
    )
    grant = ActionGrant(
        grant_id=uuid4(), approval_id=approval_id, action_id=action_id,
        actor_id=actor.actor_id, session_id=actor.session_id,
        operation=ActionOperation.WORKER_STATUS_READ, resource_id=worker_id,
        locality=ActionLocality.LOCAL, issued_at=now,
        expires_at=now + timedelta(minutes=5), consumed_at=None, revoked_at=None,
    )
    with pytest.raises(AuthorizationError):
        store.issue(grant)
    with isolated_v02c1b_database.connect() as connection:
        assert connection.execute(select(authorization_grants).where(
            authorization_grants.c.action_id == action_id,
        )).all() == []


def test_concurrent_approval_and_denial_have_one_terminal_result(isolated_v02c1b_database):
    from tests.infrastructure.approval.test_webauthn_verifier import _assertion
    from orchestrator.authorization.contracts import ActionProposal, ActionOperation, ActionLocality

    approval, port, actor, token, private, _ = _approval_parts(isolated_v02c1b_database)
    proposal = ActionProposal(action_id=uuid4(), operation=ActionOperation.WORKER_STATUS_READ,
                              resource_id=uuid4(), locality=ActionLocality.LOCAL)
    with ThreadPoolExecutor(max_workers=3) as pool:
        proof_future = pool.submit(port.confirm, actor, proposal)
        _wait_for_request(approval, token, proposal.action_id)
        challenge_id, options = approval.begin_assertion(token, proposal.action_id)
        barrier = Barrier(2)

        def approve():
            barrier.wait()
            try:
                approval.approve(token, proposal.action_id, challenge_id,
                                 _assertion(options.challenge, private, count=3))
                return True
            except Exception:
                return False

        def deny():
            barrier.wait()
            try:
                approval.deny(token, proposal.action_id)
                return True
            except Exception:
                return False

        approvals = pool.submit(approve)
        denials = pool.submit(deny)
        assert int(approvals.result(timeout=5)) + int(denials.result(timeout=5)) == 1
        proof = proof_future.result(timeout=3)
    state = approval.read_request(token, proposal.action_id).state
    assert state in {"APPROVED", "DENIED"}
    assert (proof is not None) == (state == "APPROVED")


def test_recovery_race_with_guarded_issue_never_leaves_a_live_grant(isolated_v02c1b_database):
    from sqlalchemy.orm import Session
    from tests.infrastructure.approval.test_webauthn_verifier import _registration
    from orchestrator.authorization.contracts import ActionGrant, ActionOperation, ActionLocality
    from orchestrator.infrastructure.authorization.postgresql import (
        PostgreSQLAuthorizationStore, authorization_grants,
    )

    identity, actor, _, recovery_key, _, now = _enrolled_and_logged_in(isolated_v02c1b_database)
    action_id, approval_id, worker_id = uuid4(), uuid4(), uuid4()
    with isolated_v02c1b_database.engine.begin() as connection:
        connection.execute(insert(LOCAL_APPROVAL_METADATA.tables["local_approval_requests"]).values(
            action_id=action_id, actor_id=actor.actor_id, session_id=actor.session_id,
            operation="WORKER_STATUS_READ", worker_id=worker_id, state="APPROVED",
            created_at=now, expires_at=now + timedelta(seconds=60),
            resolved_at=now, approval_id=approval_id,
        ))
    challenge_id, options = identity.begin_recovery(recovery_key)
    response, _ = _registration(options.challenge, credential_id=b"guarded-race-replacement")
    store = PostgreSQLAuthorizationStore(
        lambda: Session(isolated_v02c1b_database.engine), require_local_session=True,
    )
    grant = ActionGrant(
        grant_id=uuid4(), approval_id=approval_id, action_id=action_id,
        actor_id=actor.actor_id, session_id=actor.session_id,
        operation=ActionOperation.WORKER_STATUS_READ, resource_id=worker_id,
        locality=ActionLocality.LOCAL, issued_at=now,
        expires_at=now + timedelta(minutes=5), consumed_at=None, revoked_at=None,
    )
    barrier = Barrier(2)

    def issue():
        barrier.wait()
        try:
            store.issue(grant)
            return True
        except Exception:
            return False

    def recover():
        barrier.wait()
        identity.recover_local_actor(recovery_key, response, challenge_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        issuance = pool.submit(issue)
        recovery = pool.submit(recover)
        recovery.result(timeout=5)
        issued = issuance.result(timeout=5)
    with isolated_v02c1b_database.connect() as connection:
        row = connection.execute(select(authorization_grants).where(
            authorization_grants.c.action_id == action_id,
        )).mappings().one_or_none()
    assert (row is not None) == issued
    assert row is None or row["revoked_at"] is not None


def test_logged_out_session_cannot_consume_unrevoked_grant(isolated_v02c1b_database):
    from sqlalchemy.orm import Session
    from orchestrator.authorization.contracts import (
        ActionGrant, ActionProposal, ActionOperation, ActionLocality,
        AuthorizationReason,
    )
    from orchestrator.infrastructure.authorization.postgresql import PostgreSQLAuthorizationStore

    identity, actor, token, _, _, now = _enrolled_and_logged_in(isolated_v02c1b_database)
    action_id, approval_id, worker_id = uuid4(), uuid4(), uuid4()
    with isolated_v02c1b_database.engine.begin() as connection:
        connection.execute(insert(LOCAL_APPROVAL_METADATA.tables["local_approval_requests"]).values(
            action_id=action_id, actor_id=actor.actor_id, session_id=actor.session_id,
            operation="WORKER_STATUS_READ", worker_id=worker_id, state="APPROVED",
            created_at=now, expires_at=now + timedelta(seconds=60),
            resolved_at=now, approval_id=approval_id,
        ))
    store = PostgreSQLAuthorizationStore(
        lambda: Session(isolated_v02c1b_database.engine), require_local_session=True,
    )
    grant = ActionGrant(
        grant_id=uuid4(), approval_id=approval_id, action_id=action_id,
        actor_id=actor.actor_id, session_id=actor.session_id,
        operation=ActionOperation.WORKER_STATUS_READ, resource_id=worker_id,
        locality=ActionLocality.LOCAL, issued_at=now,
        expires_at=now + timedelta(minutes=5), consumed_at=None, revoked_at=None,
    )
    store.issue(grant)
    identity.logout(token)
    decision = store.consume(grant.grant_id, actor, ActionProposal(
        action_id=action_id, operation=ActionOperation.WORKER_STATUS_READ,
        resource_id=worker_id, locality=ActionLocality.LOCAL,
    ), now)
    assert not decision.authorized
    assert decision.reason is AuthorizationReason.REVOKED
