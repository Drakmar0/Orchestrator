"""Composition boundary for one authorized local Worker status read."""

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from orchestrator.authorization.contracts import (
    ActionLocality, ActionOperation, ActionProposal, AuthorizationError,
    AuthorizationErrorCode, AuthorizationReason, VerifiedActorContext,
    WorkerStatusView,
)
from orchestrator.authorization.policy import make_grant
from orchestrator.authorization.ports import (
    AuthorizationStorePort, TrustedApprovalPort,
)
from orchestrator.operational.contracts.common import require_utc_datetime
from orchestrator.workers.registry import WorkerRegistry


class ActionAuthorizationService:
    def __init__(
        self, approval: TrustedApprovalPort, store: AuthorizationStorePort,
        workers: WorkerRegistry, clock: Callable[[], datetime],
        new_uuid: Callable[[], UUID],
    ) -> None:
        self._approval = approval
        self._store = store
        self._workers = workers
        self._clock = clock
        self._new_uuid = new_uuid

    def _now(self, code: AuthorizationErrorCode) -> datetime:
        try:
            return require_utc_datetime(self._clock())
        except Exception:
            raise AuthorizationError(code) from None

    def _record_denial(
        self, actor: VerifiedActorContext | None, proposal: ActionProposal,
        now: datetime, reason: AuthorizationReason,
    ) -> None:
        try:
            self._store.record_denied(proposal, actor, now, reason)
        except Exception:
            raise AuthorizationError(AuthorizationErrorCode.AUDIT_FAILURE) from None

    def request_grant(
        self, actor: VerifiedActorContext, proposal: ActionProposal,
    ) -> UUID:
        if not isinstance(proposal, ActionProposal):
            raise AuthorizationError(AuthorizationErrorCode.APPROVAL_DENIED) from None
        if (
            proposal.operation is not ActionOperation.WORKER_STATUS_READ
            or proposal.locality is not ActionLocality.LOCAL
        ):
            now = self._now(AuthorizationErrorCode.APPROVAL_DENIED)
            verified = actor if isinstance(actor, VerifiedActorContext) else None
            self._record_denial(
                verified, proposal, now, AuthorizationReason.SCOPE_MISMATCH,
            )
            raise AuthorizationError(AuthorizationErrorCode.APPROVAL_DENIED) from None
        if not isinstance(actor, VerifiedActorContext):
            now = self._now(AuthorizationErrorCode.APPROVAL_DENIED)
            self._record_denial(None, proposal, now, AuthorizationReason.PROOF_INVALID)
            raise AuthorizationError(AuthorizationErrorCode.APPROVAL_DENIED) from None

        try:
            proof = self._approval.confirm(actor, proposal)
        except Exception:
            proof = None
        now = self._now(AuthorizationErrorCode.APPROVAL_DENIED)
        if proof is None:
            self._record_denial(actor, proposal, now, AuthorizationReason.NO_APPROVAL)
            raise AuthorizationError(AuthorizationErrorCode.APPROVAL_DENIED) from None

        try:
            grant = make_grant(
                self._new_uuid(), actor, proposal, proof, now,
            )
        except Exception:
            self._record_denial(actor, proposal, now, AuthorizationReason.PROOF_INVALID)
            raise AuthorizationError(AuthorizationErrorCode.APPROVAL_DENIED) from None

        try:
            self._store.issue(grant)
        except Exception:
            raise AuthorizationError(AuthorizationErrorCode.AUDIT_FAILURE) from None
        return grant.grant_id

    def revoke_grant(
        self, actor: VerifiedActorContext, grant_id: UUID,
    ) -> bool:
        if not isinstance(actor, VerifiedActorContext) or not isinstance(grant_id, UUID):
            raise AuthorizationError(AuthorizationErrorCode.GRANT_DENIED) from None
        now = self._now(AuthorizationErrorCode.GRANT_DENIED)
        try:
            return self._store.revoke(grant_id, actor, now)
        except Exception:
            raise AuthorizationError(AuthorizationErrorCode.AUDIT_FAILURE) from None

    def read_worker_status(
        self, actor: VerifiedActorContext, proposal: ActionProposal,
        grant_id: UUID,
    ) -> WorkerStatusView:
        if (
            not isinstance(proposal, ActionProposal)
            or not isinstance(grant_id, UUID)
            or proposal.operation is not ActionOperation.WORKER_STATUS_READ
            or proposal.locality is not ActionLocality.LOCAL
        ):
            raise AuthorizationError(AuthorizationErrorCode.GRANT_DENIED) from None
        now = self._now(AuthorizationErrorCode.GRANT_DENIED)
        if not isinstance(actor, VerifiedActorContext):
            self._record_denial(None, proposal, now, AuthorizationReason.PROOF_INVALID)
            raise AuthorizationError(AuthorizationErrorCode.GRANT_DENIED) from None
        try:
            decision = self._store.consume(grant_id, actor, proposal, now)
        except Exception:
            raise AuthorizationError(AuthorizationErrorCode.AUDIT_FAILURE) from None
        if not decision.authorized:
            code = (
                AuthorizationErrorCode.RESULT_UNCERTAIN
                if decision.reason is AuthorizationReason.CONSUMED
                else AuthorizationErrorCode.GRANT_DENIED
            )
            raise AuthorizationError(code) from None

        try:
            worker = self._workers.get(proposal.resource_id)
            if worker is None or worker.worker_id != proposal.resource_id:
                raise ValueError("worker not available")
            return WorkerStatusView(
                worker_id=worker.worker_id, status=worker.status,
                health=worker.health, observed_at=worker.observed_at,
            )
        except Exception:
            try:
                self._store.record_read_failed(proposal.action_id, now)
            except Exception:
                raise AuthorizationError(
                    AuthorizationErrorCode.AUDIT_FAILURE,
                ) from None
            raise AuthorizationError(AuthorizationErrorCode.READ_FAILURE) from None
