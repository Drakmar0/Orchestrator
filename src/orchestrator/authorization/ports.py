"""Host approval and durable authorization boundaries."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from orchestrator.authorization.contracts import (
    ActionGrant, ActionProposal, ApprovalProof, AuthorizationDecision,
    AuthorizationReason, VerifiedActorContext,
)


class TrustedApprovalPort(Protocol):
    def confirm(
        self, actor: VerifiedActorContext, proposal: ActionProposal,
    ) -> ApprovalProof | None: ...


class AuthorizationStorePort(Protocol):
    def issue(self, grant: ActionGrant) -> None: ...

    def consume(
        self, grant_id: UUID, actor: VerifiedActorContext,
        proposal: ActionProposal, now: datetime,
    ) -> AuthorizationDecision: ...

    def revoke(
        self, grant_id: UUID, actor: VerifiedActorContext, now: datetime,
    ) -> bool: ...

    def record_denied(
        self, proposal: ActionProposal, actor: VerifiedActorContext | None,
        now: datetime, reason: AuthorizationReason,
    ) -> None: ...

    def record_read_failed(self, action_id: UUID, now: datetime) -> None: ...
