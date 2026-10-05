"""Pure proof validation and bounded one-use grant construction."""

from datetime import datetime, timedelta
from uuid import UUID

from orchestrator.authorization.contracts import (
    ActionGrant, ActionLocality, ActionOperation, ActionProposal,
    ApprovalProof, AuthorizationError, AuthorizationErrorCode,
    VerifiedActorContext,
)
from orchestrator.operational.contracts.common import require_utc_datetime


def _deny() -> None:
    raise AuthorizationError(AuthorizationErrorCode.APPROVAL_DENIED) from None


def validate_approval(
    actor: VerifiedActorContext, proposal: ActionProposal,
    proof: ApprovalProof, now: datetime,
) -> None:
    """Accept only an exact, fresh proof from the trusted approval port."""
    try:
        require_utc_datetime(now)
        valid = (
            isinstance(actor, VerifiedActorContext)
            and isinstance(proposal, ActionProposal)
            and isinstance(proof, ApprovalProof)
            and proposal.operation is ActionOperation.WORKER_STATUS_READ
            and proposal.locality is ActionLocality.LOCAL
            and proof.actor_id == actor.actor_id
            and proof.session_id == actor.session_id
            and proof.action_id == proposal.action_id
            and proof.operation is proposal.operation
            and proof.resource_id == proposal.resource_id
            and timedelta(0) <= now - proof.occurred_at <= timedelta(seconds=60)
        )
    except (TypeError, ValueError, OverflowError):
        _deny()
    if not valid:
        _deny()


def make_grant(
    grant_id: UUID, actor: VerifiedActorContext, proposal: ActionProposal,
    proof: ApprovalProof, now: datetime,
) -> ActionGrant:
    validate_approval(actor, proposal, proof, now)
    return ActionGrant(
        grant_id=grant_id, approval_id=proof.approval_id,
        actor_id=actor.actor_id, session_id=actor.session_id,
        action_id=proposal.action_id, operation=proposal.operation,
        resource_id=proposal.resource_id, locality=proposal.locality,
        issued_at=now, expires_at=now + timedelta(minutes=10),
        consumed_at=None, revoked_at=None,
    )
