from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError


NOW = datetime(2026, 10, 2, 12, tzinfo=timezone.utc)


def contracts():
    from orchestrator.authorization import contracts as module
    return module


def test_closed_enums():
    c = contracts()
    assert list(c.ActionOperation) == [c.ActionOperation.WORKER_STATUS_READ]
    assert list(c.ActionLocality) == [c.ActionLocality.LOCAL]
    assert {x.value for x in c.AuthorizationEventKind} == {
        "GRANTED", "DENIED", "AUTHORIZED", "REVOKED", "READ_FAILED",
    }
    assert {x.value for x in c.AuthorizationErrorCode} == {
        "APPROVAL_DENIED", "GRANT_DENIED", "AUDIT_FAILURE", "READ_FAILURE",
        "RESULT_UNCERTAIN",
    }
    assert {x.value for x in c.AuthorizationReason} == {
        "NO_APPROVAL", "PROOF_INVALID", "GRANT_NOT_FOUND", "SCOPE_MISMATCH",
        "EXPIRED", "REVOKED", "CONSUMED", "WORKER_NOT_FOUND",
        "WORKER_READ_FAILED",
    }


def test_proposal_and_actor_are_frozen_and_closed():
    c = contracts()
    actor = c.VerifiedActorContext(actor_id=uuid4(), session_id=uuid4())
    proposal = c.ActionProposal(
        action_id=uuid4(), operation=c.ActionOperation.WORKER_STATUS_READ,
        resource_id=uuid4(), locality=c.ActionLocality.LOCAL,
    )
    with pytest.raises(ValidationError):
        actor.actor_id = uuid4()
    with pytest.raises(ValidationError):
        c.ActionProposal(**proposal.model_dump(), wildcard=True)
    with pytest.raises(ValidationError):
        c.ActionProposal(**{**proposal.model_dump(), "operation": "SHELL"})


@pytest.mark.parametrize("field", ["occurred_at", "issued_at"])
def test_times_require_utc(field):
    c = contracts()
    actor = c.VerifiedActorContext(actor_id=uuid4(), session_id=uuid4())
    proposal = c.ActionProposal(
        action_id=uuid4(), operation=c.ActionOperation.WORKER_STATUS_READ,
        resource_id=uuid4(), locality=c.ActionLocality.LOCAL,
    )
    proof = dict(
        approval_id=uuid4(), actor_id=actor.actor_id,
        session_id=actor.session_id, action_id=proposal.action_id,
        operation=proposal.operation, resource_id=proposal.resource_id,
        occurred_at=NOW,
    )
    if field == "occurred_at":
        proof[field] = NOW.replace(tzinfo=None)
        with pytest.raises(ValidationError):
            c.ApprovalProof(**proof)
    else:
        grant = dict(
            grant_id=uuid4(), approval_id=proof["approval_id"],
            actor_id=actor.actor_id, session_id=actor.session_id,
            action_id=proposal.action_id, operation=proposal.operation,
            resource_id=proposal.resource_id, locality=proposal.locality,
            issued_at=NOW.replace(tzinfo=None),
            expires_at=NOW + timedelta(minutes=10),
            consumed_at=None, revoked_at=None,
        )
        with pytest.raises(ValidationError):
            c.ActionGrant(**grant)


def test_grant_time_and_terminal_state_invariants():
    c = contracts()
    grant = dict(
        grant_id=uuid4(), approval_id=uuid4(), actor_id=uuid4(),
        session_id=uuid4(), action_id=uuid4(),
        operation=c.ActionOperation.WORKER_STATUS_READ, resource_id=uuid4(),
        locality=c.ActionLocality.LOCAL, issued_at=NOW,
        expires_at=NOW + timedelta(minutes=10),
        consumed_at=None, revoked_at=None,
    )
    c.ActionGrant(**grant)
    with pytest.raises(ValidationError):
        c.ActionGrant(**{**grant, "expires_at": NOW})
    with pytest.raises(ValidationError):
        c.ActionGrant(**{**grant, "expires_at": NOW + timedelta(minutes=10, seconds=1)})
    with pytest.raises(ValidationError):
        c.ActionGrant(**{
            **grant, "consumed_at": NOW + timedelta(seconds=1),
            "revoked_at": NOW + timedelta(seconds=1),
        })


def test_decision_and_event_invariants():
    c = contracts()
    assert c.AuthorizationDecision(authorized=True, reason=None).authorized
    assert c.AuthorizationDecision(
        authorized=False, reason=c.AuthorizationReason.EXPIRED,
    ).reason is c.AuthorizationReason.EXPIRED
    with pytest.raises(ValidationError):
        c.AuthorizationDecision(authorized=False, reason=None)
    with pytest.raises(ValidationError):
        c.AuthorizationDecision(
            authorized=True, reason=c.AuthorizationReason.EXPIRED,
        )
    with pytest.raises(ValidationError):
        c.AuthorizationEvent(
            action_id=uuid4(), sequence=-1, kind=c.AuthorizationEventKind.DENIED,
            occurred_at=NOW, grant_id=None, reason=c.AuthorizationReason.EXPIRED,
        )


def test_worker_view_has_only_four_fields():
    c = contracts()
    from orchestrator.contracts.system import HealthState
    from orchestrator.contracts.workers import WorkerStatus
    view = c.WorkerStatusView(
        worker_id=uuid4(), status=WorkerStatus.ACTIVE,
        health=HealthState.HEALTHY, observed_at=NOW,
    )
    assert set(view.model_dump()) == {
        "worker_id", "status", "health", "observed_at",
    }
    with pytest.raises(ValidationError):
        c.WorkerStatusView(**view.model_dump(), fingerprint="secret")


def test_port_surface_and_sanitized_error():
    c = contracts()
    from orchestrator.authorization.ports import (
        AuthorizationStorePort, TrustedApprovalPort,
    )
    assert set(TrustedApprovalPort.__dict__) >= {"confirm"}
    assert set(AuthorizationStorePort.__dict__) >= {
        "issue", "consume", "revoke", "record_denied", "record_read_failed",
    }
    err = c.AuthorizationError(c.AuthorizationErrorCode.GRANT_DENIED)
    assert err.code is c.AuthorizationErrorCode.GRANT_DENIED
    assert "GRANT_DENIED" in str(err)


def test_grant_terminal_times_stay_inside_its_lifetime():
    c = contracts()
    base = dict(
        grant_id=uuid4(), approval_id=uuid4(), actor_id=uuid4(),
        session_id=uuid4(), action_id=uuid4(),
        operation=c.ActionOperation.WORKER_STATUS_READ, resource_id=uuid4(),
        locality=c.ActionLocality.LOCAL, issued_at=NOW,
        expires_at=NOW + timedelta(minutes=10),
        consumed_at=None, revoked_at=None,
    )
    with pytest.raises(ValidationError):
        c.ActionGrant(**{**base, "consumed_at": base["expires_at"]})
    with pytest.raises(ValidationError):
        c.ActionGrant(**{**base, "revoked_at": base["expires_at"]})
