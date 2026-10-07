"""Real PostgreSQL, controlled passkey, HTTP, C1 grant and one Worker read."""

import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from tests.integration.postgresql.conftest import isolated_v02c1b_database, postgres_dsn
from tests.infrastructure.approval.test_webauthn_verifier import _assertion, _registration
from orchestrator.authorization.contracts import (
    ActionLocality, ActionOperation, ActionProposal, AuthorizationError,
    AuthorizationErrorCode,
)
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import WorkerStatus
from orchestrator.infrastructure.approval.host import compose_local_approval_app
from orchestrator.infrastructure.authorization.postgresql import authorization_grants


pytestmark = pytest.mark.postgres_integration


def test_local_http_passkey_approval_consumes_one_exact_worker_read(isolated_v02c1b_database):
    now = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
    worker_id = uuid4()

    class Workers:
        def __init__(self):
            self.calls = []

        def get(self, requested_id):
            self.calls.append(requested_id)
            return SimpleNamespace(worker_id=worker_id, status=WorkerStatus.ACTIVE,
                                   health=HealthState.HEALTHY, observed_at=now,
                                   fingerprint="private fingerprint")

    workers = Workers()
    app = compose_local_approval_app(
        lambda: Session(isolated_v02c1b_database.engine), workers, 8123,
        clock=lambda: now,
    )
    identity = app.state.identity
    code, enrollment_id, enrollment_options = identity.start_first_enrollment()
    enrollment_response, private = _registration(enrollment_options.challenge)
    identity.finish_first_enrollment(code, enrollment_response, enrollment_id)
    login_id, login_options = identity.begin_login(b"controlled-credential-id")
    actor, token, csrf = identity.finish_login(
        login_id, _assertion(login_options.challenge, private),
    )

    with TestClient(app, base_url="http://localhost:8123") as client:
        client.cookies.set("orchestrator_session", token)
        headers = {"origin": "http://localhost:8123", "x-orchestrator-csrf": csrf}
        started = client.post("/api/actions", json={"worker_id": str(worker_id)}, headers=headers)
        assert started.status_code == 202
        action_id = started.json()["action_id"]
        assert workers.calls == []
        for _ in range(100):
            status = client.get(f"/api/actions/{action_id}")
            if status.status_code == 200 and status.json()["state"] == "PENDING":
                break
            time.sleep(0.01)
        assert status.status_code == 200
        assert status.json()["worker_id"] == str(worker_id)
        assert workers.calls == []

        challenge = client.post(f"/api/actions/{action_id}/assertion", json={}, headers=headers)
        assert challenge.status_code == 200
        challenge_id = challenge.json()["challenge_id"]
        from base64 import urlsafe_b64decode
        encoded = challenge.json()["options"]["challenge"]
        challenge_bytes = urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        response = json.loads(_assertion(challenge_bytes, private, count=3))
        approved = client.post(f"/api/actions/{action_id}/approve",
                               json={"challenge_id": challenge_id, "response": response},
                               headers=headers)
        assert approved.status_code == 200
        for _ in range(100):
            finished = client.get(f"/api/actions/{action_id}")
            if finished.status_code == 200 and finished.json()["state"] == "COMPLETED":
                break
            time.sleep(0.01)
        assert finished.status_code == 200
        assert set(finished.json()["result"]) == {
            "worker_id", "status", "health", "observed_at",
        }
        assert "private fingerprint" not in finished.text
        assert workers.calls == [worker_id]
        assert client.get(f"/api/actions/{action_id}").json()["state"] == "RESULT_UNCERTAIN"

    # A new server has no in-memory result and must not replay the approved action.
    restarted = compose_local_approval_app(
        lambda: Session(isolated_v02c1b_database.engine), workers, 8123,
        clock=lambda: now,
    )
    with TestClient(restarted, base_url="http://localhost:8123") as client:
        client.cookies.set("orchestrator_session", token)
        assert client.get(f"/api/actions/{action_id}").json()["state"] == "RESULT_UNCERTAIN"
        assert workers.calls == [worker_id]

    with isolated_v02c1b_database.connect() as connection:
        grant = connection.execute(select(authorization_grants).where(
            authorization_grants.c.action_id == action_id,
        )).mappings().one()
    assert grant["consumed_at"] is not None
    proposal = ActionProposal(action_id=grant["action_id"],
                              operation=ActionOperation.WORKER_STATUS_READ,
                              resource_id=worker_id, locality=ActionLocality.LOCAL)
    with pytest.raises(AuthorizationError) as error:
        app.state.actions.read_worker_status(actor, proposal, grant["grant_id"])
    assert error.value.code is AuthorizationErrorCode.RESULT_UNCERTAIN
    assert workers.calls == [worker_id]
