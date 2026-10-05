"""Local registry integration without a production approval adapter."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from orchestrator.authorization.contracts import (
    ActionLocality, ActionOperation, ActionProposal, ApprovalProof,
    AuthorizationDecision, AuthorizationError, AuthorizationErrorCode,
    VerifiedActorContext,
)
from orchestrator.authorization.service import ActionAuthorizationService
from orchestrator.contracts.identity import Identity, IdentityType
from orchestrator.infrastructure.persistence.workers import LocalWorkerRegistry

NOW = datetime(2026, 10, 2, 12, tzinfo=timezone.utc)


class FakeApproval:
    def __init__(self, approved=True):
        self.approved = approved

    def confirm(self, actor, proposal):
        if not self.approved:
            return None
        return ApprovalProof(
            approval_id=uuid4(), actor_id=actor.actor_id,
            session_id=actor.session_id, action_id=proposal.action_id,
            operation=proposal.operation, resource_id=proposal.resource_id,
            occurred_at=NOW,
        )


class FakeStore:
    def __init__(self):
        self.grant = None
        self.used = False
        self.denials = []

    def issue(self, grant):
        self.grant = grant

    def consume(self, grant_id, actor, proposal, now):
        if self.used:
            from orchestrator.authorization.contracts import AuthorizationReason
            return AuthorizationDecision(
                authorized=False, reason=AuthorizationReason.CONSUMED,
            )
        assert self.grant is not None
        assert grant_id == self.grant.grant_id
        assert actor.actor_id == self.grant.actor_id
        assert proposal.resource_id == self.grant.resource_id
        assert now < self.grant.expires_at
        self.used = True
        return AuthorizationDecision(authorized=True, reason=None)

    def revoke(self, grant_id, actor, now):
        return False

    def record_denied(self, proposal, actor, now, reason):
        self.denials.append(reason)

    def record_read_failed(self, action_id, now):
        raise AssertionError("Worker must be readable")


def setup(tmp_path, approved=True):
    path = tmp_path / "workers.json"
    registry = LocalWorkerRegistry(path)
    system = Identity(
        identity_type=IdentityType.SYSTEM, name="System", owner="local",
        origin="local", trust_level=100, status="ACTIVE",
        provenance={"source": "bootstrap"},
    )
    worker = registry.register(
        system_identity=system, display_name="Worker", fingerprint="private",
        observed_at=NOW - timedelta(hours=1),
    )
    actor = VerifiedActorContext(actor_id=uuid4(), session_id=uuid4())
    proposal = ActionProposal(
        action_id=uuid4(), operation=ActionOperation.WORKER_STATUS_READ,
        resource_id=worker.worker_id, locality=ActionLocality.LOCAL,
    )
    store = FakeStore()
    service = ActionAuthorizationService(
        FakeApproval(approved), store, registry, lambda: NOW, uuid4,
    )
    return path, actor, proposal, store, service, worker


def test_authorized_read_is_minimal_and_does_not_write_worker_file(tmp_path):
    path, actor, proposal, store, service, worker = setup(tmp_path)
    before = path.read_bytes()
    grant_id = service.request_grant(actor, proposal)
    view = service.read_worker_status(actor, proposal, grant_id)
    assert view.worker_id == worker.worker_id
    assert view.status == worker.status
    assert view.health == worker.health
    assert view.observed_at == worker.observed_at
    assert set(view.model_dump()) == {
        "worker_id", "status", "health", "observed_at",
    }
    assert b"private" not in repr(view).encode()
    assert path.read_bytes() == before
    with pytest.raises(AuthorizationError) as caught:
        service.read_worker_status(actor, proposal, grant_id)
    assert caught.value.code is AuthorizationErrorCode.RESULT_UNCERTAIN
    assert path.read_bytes() == before


def test_without_approval_registry_is_untouched(tmp_path):
    path, actor, proposal, store, service, _ = setup(tmp_path, approved=False)
    before = path.read_bytes()
    with pytest.raises(AuthorizationError) as caught:
        service.request_grant(actor, proposal)
    assert caught.value.code is AuthorizationErrorCode.APPROVAL_DENIED
    assert store.grant is None
    assert path.read_bytes() == before
