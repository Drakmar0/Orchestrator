"""Real PostgreSQL gate for the local identity and approval schema."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import insert, inspect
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
