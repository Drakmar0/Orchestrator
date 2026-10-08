"""Loopback HTTP is a narrow, session-bound human approval surface."""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from orchestrator.authorization.contracts import VerifiedActorContext


ORIGIN = "http://localhost:8123"


class Identity:
    origin = ORIGIN

    def __init__(self):
        self.actor = VerifiedActorContext(actor_id=uuid4(), session_id=uuid4())
        self.other = VerifiedActorContext(actor_id=self.actor.actor_id, session_id=uuid4())

    def resolve_session(self, token):
        return ({"opaque-session": self.actor, "other-session": self.other}).get(token)

    def verify_csrf(self, token, value):
        return token == "opaque-session" and value == "csrf-secret"


class Approval:
    origin = ORIGIN

    def read_request(self, token, action_id):
        from orchestrator.approval.requests import RequestView
        return RequestView("PENDING", action_id, "WORKER_STATUS_READ", uuid4(),
                           datetime(2026, 10, 6, tzinfo=timezone.utc))


class Actions:
    def request_grant(self, actor, proposal):
        return uuid4()

    def read_worker_status(self, actor, proposal, grant_id):
        raise AssertionError("not called without completed approval")


def _app():
    from orchestrator.infrastructure.approval.local_http import create_local_approval_app
    return create_local_approval_app(Identity(), Approval(), Actions())


def test_foreign_and_missing_host_or_origin_rejected_before_state_change():
    app = _app()
    with TestClient(app, base_url=ORIGIN) as client:
        for headers in (
            {"host": "attacker.test:8123", "origin": ORIGIN},
            {"host": "localhost:8124", "origin": ORIGIN},
            {"host": "localhost:8123", "origin": "http://attacker.test"},
            {"host": "localhost:8123"},
        ):
            response = client.post("/api/actions", json={"worker_id": str(uuid4())},
                                   headers=headers, cookies={"orchestrator_session": "opaque-session"})
            assert response.status_code == 403
        assert client.get("/", headers={"host": "attacker.test:8123"}).status_code == 403


def test_mutation_needs_session_csrf_and_bounded_exact_json():
    with TestClient(_app(), base_url=ORIGIN) as client:
        request = {"worker_id": str(uuid4())}
        headers = {"origin": ORIGIN}
        assert client.post("/api/actions", json=request, headers=headers).status_code == 401
        cookies = {"orchestrator_session": "opaque-session"}
        assert client.post("/api/actions", json=request, headers=headers, cookies=cookies).status_code == 403
        headers["x-orchestrator-csrf"] = "csrf-secret"
        assert client.post("/api/actions", json={**request, "actor_id": str(uuid4())},
                           headers=headers, cookies=cookies).status_code == 400
        assert client.post("/api/actions", content=b"x" * 16385,
                           headers=headers, cookies=cookies).status_code == 413


def test_static_page_is_same_origin_and_shows_exact_scope_before_passkey():
    with TestClient(_app(), base_url=ORIGIN) as client:
        page = client.get("/")
        script = client.get("/app.js")
    assert page.status_code == script.status_code == 200
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert "<script src=\"/app.js\"" in page.text
    assert "https://" not in page.text + script.text
    assert "navigator.credentials.get" in script.text
    assert "worker_id" in script.text and "action_id" in script.text


def test_host_binds_only_loopback(monkeypatch):
    from orchestrator.infrastructure.approval import host
    called = []
    monkeypatch.setattr(host.uvicorn, "run", lambda *args, **kwargs: called.append(kwargs))
    host.run_local_approval_host(_app(), 8123)
    assert called and called[0]["host"] == "127.0.0.1"


def test_other_session_cannot_poll_exact_action():
    with TestClient(_app(), base_url=ORIGIN) as client:
        client.cookies.set("orchestrator_session", "opaque-session")
        started = client.post("/api/actions", json={"worker_id": str(uuid4())}, headers={
            "origin": ORIGIN, "x-orchestrator-csrf": "csrf-secret",
        })
        assert started.status_code == 202
        client.cookies.set("orchestrator_session", "other-session")
        assert client.get(f"/api/actions/{started.json()['action_id']}").status_code == 404


def test_approved_but_unissued_grant_is_reported_uncertain():
    from orchestrator.approval.requests import RequestView
    from orchestrator.authorization.contracts import AuthorizationError, AuthorizationErrorCode
    from orchestrator.infrastructure.approval.local_http import create_local_approval_app

    class Approved(Approval):
        def read_request(self, token, action_id):
            return RequestView("APPROVED", action_id, "WORKER_STATUS_READ", uuid4(),
                               datetime(2026, 10, 6, tzinfo=timezone.utc))

    class Failed(Actions):
        def request_grant(self, actor, proposal):
            raise AuthorizationError(AuthorizationErrorCode.AUDIT_FAILURE)

    with TestClient(create_local_approval_app(Identity(), Approved(), Failed()),
                    base_url=ORIGIN) as client:
        client.cookies.set("orchestrator_session", "opaque-session")
        response = client.post("/api/actions", json={"worker_id": str(uuid4())}, headers={
            "origin": ORIGIN, "x-orchestrator-csrf": "csrf-secret",
        })
        assert response.status_code == 202
        action_id = response.json()["action_id"]
        for _ in range(100):
            status = client.get(f"/api/actions/{action_id}")
            if status.json()["state"] == "RESULT_UNCERTAIN":
                break
        assert status.json()["state"] == "RESULT_UNCERTAIN"


def test_session_store_outage_fails_closed_without_worker_read():
    from orchestrator.infrastructure.approval.local_http import create_local_approval_app

    class Offline(Identity):
        def resolve_session(self, token):
            raise RuntimeError("database address and secret")

    with TestClient(create_local_approval_app(Offline(), Approval(), Actions()),
                    base_url=ORIGIN) as client:
        client.cookies.set("orchestrator_session", "opaque-session")
        response = client.post("/api/actions", json={"worker_id": str(uuid4())}, headers={
            "origin": ORIGIN, "x-orchestrator-csrf": "csrf-secret",
        })
    assert response.status_code == 403
    assert "secret" not in response.text


def test_live_c1_service_cannot_be_composed_with_unguarded_grants():
    from orchestrator.authorization.service import ActionAuthorizationService
    from orchestrator.infrastructure.authorization.postgresql import PostgreSQLAuthorizationStore
    from orchestrator.infrastructure.approval.local_http import create_local_approval_app

    actions = ActionAuthorizationService(
        object(), PostgreSQLAuthorizationStore(lambda: None), object(),
        lambda: datetime(2026, 10, 6, tzinfo=timezone.utc), uuid4,
    )
    with pytest.raises(ValueError, match="local session guard required"):
        create_local_approval_app(Identity(), Approval(), actions)


class InteractiveIdentity(Identity):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.options = SimpleNamespace(public_options_json='{"challenge":"AA"}')

    def begin_recovery(self, key):
        self.calls.append(("begin_recovery", key))
        return uuid4(), self.options

    def recover_local_actor(self, key, response, challenge_id):
        self.calls.append(("recover_local_actor", key, response, challenge_id))
        return "rotated-recovery-key"

    def begin_sensitive_operation(self, token, purpose):
        self.calls.append(("begin_sensitive_operation", token, purpose))
        return uuid4(), self.options

    def begin_add_credential(self, token, challenge_id, response):
        self.calls.append(("begin_add_credential", token, challenge_id, response))
        return uuid4(), self.options

    def finish_add_credential(self, token, challenge_id, response):
        self.calls.append(("finish_add_credential", token, challenge_id, response))

    def revoke_credential(self, token, challenge_id, response, credential_id):
        self.calls.append(("revoke_credential", token, challenge_id, response, credential_id))


def test_local_recovery_requires_origin_and_exact_body_and_returns_rotated_key():
    from orchestrator.infrastructure.approval.local_http import create_local_approval_app

    identity = InteractiveIdentity()
    with TestClient(create_local_approval_app(identity, Approval(), Actions()),
                    base_url=ORIGIN) as client:
        assert client.post("/api/recovery/begin", json={"recovery_key": "private"}).status_code == 403
        assert client.post("/api/recovery/begin", json={
            "recovery_key": "private", "actor_id": str(uuid4()),
        }, headers={"origin": ORIGIN}).status_code == 400
        assert identity.calls == []
        started = client.post("/api/recovery/begin", json={"recovery_key": "private"},
                              headers={"origin": ORIGIN})
        assert started.status_code == 200
        assert "private" not in started.text
        challenge_id = started.json()["challenge_id"]
        finished = client.post("/api/recovery/complete", json={
            "recovery_key": "private", "challenge_id": challenge_id,
            "response": {"id": "replacement"},
        }, headers={"origin": ORIGIN})
        assert finished.status_code == 200
        assert finished.json() == {"recovery_key": "rotated-recovery-key"}
    assert identity.calls[0] == ("begin_recovery", "private")
    assert identity.calls[1][:2] == ("recover_local_actor", "private")


def test_local_key_management_requires_session_csrf_and_fresh_assertions():
    from orchestrator.infrastructure.approval.local_http import create_local_approval_app

    identity = InteractiveIdentity()
    headers = {"origin": ORIGIN, "x-orchestrator-csrf": "csrf-secret"}
    with TestClient(create_local_approval_app(identity, Approval(), Actions()),
                    base_url=ORIGIN) as client:
        assert client.post("/api/credentials/add/assertion", json={},
                           headers=headers).status_code == 401
        client.cookies.set("orchestrator_session", "opaque-session")
        assert client.post("/api/credentials/add/assertion", json={},
                           headers={"origin": ORIGIN}).status_code == 403
        added_assertion = client.post("/api/credentials/add/assertion", json={},
                                      headers=headers)
        assert added_assertion.status_code == 200
        assert identity.calls[-1] == ("begin_sensitive_operation", "opaque-session", "ADD_KEY")
        registration = client.post("/api/credentials/add/begin", json={
            "challenge_id": added_assertion.json()["challenge_id"],
            "response": {"id": "fresh-assertion"},
        }, headers=headers)
        assert registration.status_code == 200
        completed = client.post("/api/credentials/add/complete", json={
            "challenge_id": registration.json()["challenge_id"],
            "response": {"id": "new-passkey"},
        }, headers=headers)
        assert completed.status_code == 200
        assert completed.json() == {"state": "ADDED"}
        revoke_assertion = client.post("/api/credentials/revoke/assertion", json={},
                                       headers=headers)
        assert revoke_assertion.status_code == 200
        assert identity.calls[-1] == ("begin_sensitive_operation", "opaque-session", "REVOKE_KEY")
        revoked = client.post("/api/credentials/revoke", json={
            "challenge_id": revoke_assertion.json()["challenge_id"],
            "response": {"id": "fresh-assertion"}, "credential_id": "YQ",
        }, headers=headers)
        assert revoked.status_code == 200
        assert revoked.json() == {"state": "REVOKED"}
    assert identity.calls[-1][-1] == b"a"


def test_local_page_exposes_recovery_key_management_and_operation_scope():
    with TestClient(_app(), base_url=ORIGIN) as client:
        page = client.get("/").text
        script = client.get("/app.js").text
        client.cookies.set("orchestrator_session", "opaque-session")
        started = client.post("/api/actions", json={"worker_id": str(uuid4())},
                              headers={"origin": ORIGIN, "x-orchestrator-csrf": "csrf-secret"})
    assert "id=\"recovery-key-input\"" in page
    assert "id=\"add-key\"" in page and "id=\"revoke-key\"" in page
    assert "id=\"scope-operation\"" in page
    assert "navigator.credentials.create" in script
    assert "navigator.credentials.get" in script
    assert started.status_code == 202
    assert started.json()["operation"] == "WORKER_STATUS_READ"
