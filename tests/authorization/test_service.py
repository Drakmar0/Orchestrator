from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from orchestrator.authorization.contracts import (
    ActionLocality, ActionOperation, ActionProposal, ApprovalProof,
    AuthorizationDecision, AuthorizationError, AuthorizationErrorCode,
    AuthorizationReason, VerifiedActorContext,
)
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import WorkerStatus

NOW = datetime(2026, 10, 2, 12, tzinfo=timezone.utc)


def service_module():
    from orchestrator.authorization import service as module
    return module


def case():
    actor = VerifiedActorContext(actor_id=uuid4(), session_id=uuid4())
    proposal = ActionProposal(
        action_id=uuid4(), operation=ActionOperation.WORKER_STATUS_READ,
        resource_id=uuid4(), locality=ActionLocality.LOCAL,
    )
    proof = ApprovalProof(
        approval_id=uuid4(), actor_id=actor.actor_id,
        session_id=actor.session_id, action_id=proposal.action_id,
        operation=proposal.operation, resource_id=proposal.resource_id,
        occurred_at=NOW,
    )
    return actor, proposal, proof


class Approval:
    def __init__(self, proof):
        self.proof = proof
        self.calls = []

    def confirm(self, actor, proposal):
        self.calls.append((actor, proposal))
        return self.proof


class Store:
    def __init__(self):
        self.grants = []
        self.denials = []
        self.read_failures = []
        self.decision = AuthorizationDecision(authorized=True, reason=None)
        self.failure = None
        self.consumed = []

    def issue(self, grant):
        self.grants.append(grant)

    def consume(self, grant_id, actor, proposal, now):
        self.consumed.append((grant_id, actor, proposal, now))
        if self.failure:
            raise self.failure
        return self.decision

    def revoke(self, grant_id, actor, now):
        return True

    def record_denied(self, proposal, actor, now, reason):
        self.denials.append((proposal, actor, now, reason))

    def record_read_failed(self, action_id, now):
        self.read_failures.append((action_id, now))


class Workers:
    def __init__(self, worker):
        self.worker = worker
        self.calls = []

    def get(self, worker_id):
        self.calls.append(worker_id)
        if isinstance(self.worker, Exception):
            raise self.worker
        return self.worker


def make_service(proof, store, workers, clock=lambda: NOW):
    return service_module().ActionAuthorizationService(
        Approval(proof), store, workers, clock, uuid4,
    )


def test_request_grant_requires_trusted_proof_and_persists_before_return():
    actor, proposal, proof = case()
    store = Store()
    svc = make_service(proof, store, Workers(None))
    grant_id = svc.request_grant(actor, proposal)
    assert grant_id == store.grants[0].grant_id
    assert store.grants[0].expires_at == NOW + timedelta(minutes=10)
    assert len(store.grants) == 1


def test_missing_or_mismatched_approval_never_issues_grant():
    actor, proposal, proof = case()
    for invalid, reason in (
        (None, AuthorizationReason.NO_APPROVAL),
        (proof.model_copy(update={"resource_id": uuid4()}),
         AuthorizationReason.PROOF_INVALID),
    ):
        store = Store()
        workers = Workers(None)
        svc = make_service(invalid, store, workers)
        with pytest.raises(AuthorizationError) as caught:
            svc.request_grant(actor, proposal)
        assert caught.value.code is AuthorizationErrorCode.APPROVAL_DENIED
        assert store.grants == []
        assert store.denials[0][-1] is reason
        assert workers.calls == []


def test_missing_actor_and_clock_failure_never_read():
    actor, proposal, proof = case()
    store = Store()
    workers = Workers(None)
    svc = make_service(proof, store, workers)
    with pytest.raises(AuthorizationError):
        svc.read_worker_status(None, proposal, uuid4())
    failing_clock = make_service(
        proof, store, workers, lambda: (_ for _ in ()).throw(RuntimeError("secret")),
    )
    with pytest.raises(AuthorizationError) as caught:
        failing_clock.read_worker_status(actor, proposal, uuid4())
    assert "secret" not in str(caught.value)
    assert store.consumed == []
    assert workers.calls == []


def test_success_consumes_before_one_read_and_returns_minimal_view():
    actor, proposal, proof = case()
    store = Store()
    worker = SimpleNamespace(
        worker_id=proposal.resource_id, status=WorkerStatus.ACTIVE,
        health=HealthState.HEALTHY, observed_at=NOW,
        fingerprint="private", inventory_reference="private",
    )
    workers = Workers(worker)
    svc = make_service(proof, store, workers)
    grant_id = svc.request_grant(actor, proposal)
    view = svc.read_worker_status(actor, proposal, grant_id)
    assert len(store.consumed) == 1
    assert workers.calls == [proposal.resource_id]
    assert set(view.model_dump()) == {
        "worker_id", "status", "health", "observed_at",
    }
    assert "private" not in repr(view)


@pytest.mark.parametrize("reason,code", [
    (AuthorizationReason.EXPIRED, AuthorizationErrorCode.GRANT_DENIED),
    (AuthorizationReason.REVOKED, AuthorizationErrorCode.GRANT_DENIED),
    (AuthorizationReason.SCOPE_MISMATCH, AuthorizationErrorCode.GRANT_DENIED),
    (AuthorizationReason.CONSUMED, AuthorizationErrorCode.RESULT_UNCERTAIN),
])
def test_denial_never_reads_worker(reason, code):
    actor, proposal, proof = case()
    store = Store()
    store.decision = AuthorizationDecision(authorized=False, reason=reason)
    workers = Workers(None)
    svc = make_service(proof, store, workers)
    with pytest.raises(AuthorizationError) as caught:
        svc.read_worker_status(actor, proposal, uuid4())
    assert caught.value.code is code
    assert workers.calls == []


def test_storage_failure_never_reads_worker():
    actor, proposal, proof = case()
    store = Store()
    store.failure = RuntimeError("password=secret")
    workers = Workers(None)
    with pytest.raises(AuthorizationError) as caught:
        make_service(proof, store, workers).read_worker_status(
            actor, proposal, uuid4(),
        )
    assert caught.value.code is AuthorizationErrorCode.AUDIT_FAILURE
    assert "secret" not in str(caught.value)
    assert workers.calls == []


@pytest.mark.parametrize("worker", [None, RuntimeError("fingerprint=secret")])
def test_missing_or_failed_worker_records_sanitized_terminal_event(worker):
    actor, proposal, proof = case()
    store = Store()
    workers = Workers(worker)
    svc = make_service(proof, store, workers)
    with pytest.raises(AuthorizationError) as caught:
        svc.read_worker_status(actor, proposal, uuid4())
    assert caught.value.code is AuthorizationErrorCode.READ_FAILURE
    assert workers.calls == [proposal.resource_id]
    assert store.read_failures == [(proposal.action_id, NOW)]
    assert "secret" not in str(caught.value)


def test_revoke_uses_verified_actor_and_clock():
    actor, proposal, proof = case()
    store = Store()
    svc = make_service(proof, store, Workers(None))
    grant_id = uuid4()
    assert svc.revoke_grant(actor, grant_id)
    with pytest.raises(AuthorizationError):
        svc.revoke_grant(None, grant_id)


def test_approval_is_timestamped_after_confirmation_not_before():
    actor, proposal, old_proof = case()
    approved = {"done": False}
    later = NOW + timedelta(seconds=5)

    class DelayedApproval:
        def confirm(self, actor_arg, proposal_arg):
            approved["done"] = True
            return old_proof.model_copy(update={"occurred_at": later})

    def clock():
        assert approved["done"], "approval must happen before the issue clock"
        return later

    store = Store()
    svc = service_module().ActionAuthorizationService(
        DelayedApproval(), store, Workers(None), clock, uuid4,
    )
    svc.request_grant(actor, proposal)
    assert store.grants[0].issued_at == later


def test_missing_actor_read_is_audited_without_touching_worker():
    actor, proposal, proof = case()
    store = Store()
    workers = Workers(None)
    svc = make_service(proof, store, workers)
    with pytest.raises(AuthorizationError) as caught:
        svc.read_worker_status(None, proposal, uuid4())
    assert caught.value.code is AuthorizationErrorCode.GRANT_DENIED
    assert store.denials == [
        (proposal, None, NOW, AuthorizationReason.PROOF_INVALID),
    ]
    assert workers.calls == []


def test_out_of_scope_proposal_never_reaches_approval_port():
    actor, proposal, proof = case()
    invalid = proposal.model_copy(update={"locality": "REMOTE"})
    store = Store()
    approval = Approval(proof)
    svc = service_module().ActionAuthorizationService(
        approval, store, Workers(None), lambda: NOW, uuid4,
    )
    with pytest.raises(AuthorizationError):
        svc.request_grant(actor, invalid)
    assert approval.calls == []
    assert store.grants == []
