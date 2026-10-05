from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from orchestrator.authorization.contracts import (
    ActionLocality, ActionOperation, ActionProposal, ApprovalProof,
    AuthorizationError, AuthorizationErrorCode, VerifiedActorContext,
)

NOW = datetime(2026, 10, 2, 12, tzinfo=timezone.utc)


def policy():
    from orchestrator.authorization import policy as module
    return module


def valid():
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


def test_exact_proof_is_accepted_and_grant_uses_host_clock():
    actor, proposal, proof = valid()
    policy().validate_approval(actor, proposal, proof, NOW)
    grant = policy().make_grant(uuid4(), actor, proposal, proof, NOW)
    assert grant.actor_id == actor.actor_id
    assert grant.session_id == actor.session_id
    assert grant.action_id == proposal.action_id
    assert grant.resource_id == proposal.resource_id
    assert grant.approval_id == proof.approval_id
    assert grant.locality is ActionLocality.LOCAL
    assert grant.issued_at == NOW
    assert grant.expires_at == NOW + timedelta(minutes=10)
    assert grant.consumed_at is None and grant.revoked_at is None


@pytest.mark.parametrize("field", [
    "actor_id", "session_id", "action_id", "operation", "resource_id",
])
def test_mismatch_denied(field):
    actor, proposal, proof = valid()
    replacement = "OTHER" if field == "operation" else uuid4()
    mismatched = proof.model_copy(update={field: replacement})
    with pytest.raises(AuthorizationError) as caught:
        policy().validate_approval(actor, proposal, mismatched, NOW)
    assert caught.value.code is AuthorizationErrorCode.APPROVAL_DENIED


@pytest.mark.parametrize("delta, accepted", [
    (timedelta(seconds=60), True),
    (timedelta(seconds=60, microseconds=1), False),
    (timedelta(seconds=-1), False),
])
def test_proof_age_boundaries(delta, accepted):
    actor, proposal, proof = valid()
    proof = proof.model_copy(update={"occurred_at": NOW - delta})
    if accepted:
        policy().validate_approval(actor, proposal, proof, NOW)
    else:
        with pytest.raises(AuthorizationError):
            policy().validate_approval(actor, proposal, proof, NOW)


def test_clock_must_be_utc():
    actor, proposal, proof = valid()
    with pytest.raises(AuthorizationError):
        policy().validate_approval(
            actor, proposal, proof, NOW.replace(tzinfo=None),
        )
