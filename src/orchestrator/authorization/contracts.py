"""Closed contracts for one authorized local Worker status read."""

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import ConfigDict, field_validator, model_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import WorkerStatus
from orchestrator.operational.contracts.common import require_utc_datetime


class ActionOperation(StrEnum):
    WORKER_STATUS_READ = "WORKER_STATUS_READ"


class ActionLocality(StrEnum):
    LOCAL = "LOCAL"


class AuthorizationEventKind(StrEnum):
    GRANTED = "GRANTED"
    DENIED = "DENIED"
    AUTHORIZED = "AUTHORIZED"
    REVOKED = "REVOKED"
    READ_FAILED = "READ_FAILED"


class AuthorizationErrorCode(StrEnum):
    APPROVAL_DENIED = "APPROVAL_DENIED"
    GRANT_DENIED = "GRANT_DENIED"
    AUDIT_FAILURE = "AUDIT_FAILURE"
    READ_FAILURE = "READ_FAILURE"
    RESULT_UNCERTAIN = "RESULT_UNCERTAIN"


class AuthorizationReason(StrEnum):
    NO_APPROVAL = "NO_APPROVAL"
    PROOF_INVALID = "PROOF_INVALID"
    GRANT_NOT_FOUND = "GRANT_NOT_FOUND"
    SCOPE_MISMATCH = "SCOPE_MISMATCH"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"
    CONSUMED = "CONSUMED"
    WORKER_NOT_FOUND = "WORKER_NOT_FOUND"
    WORKER_READ_FAILED = "WORKER_READ_FAILED"


class AuthorizationError(Exception):
    """Stable public error without infrastructure or approval proof text."""

    def __init__(self, code: AuthorizationErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


class _AuthorizationModel(ContractModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class VerifiedActorContext(_AuthorizationModel):
    actor_id: UUID
    session_id: UUID


class ActionProposal(_AuthorizationModel):
    action_id: UUID
    operation: ActionOperation
    resource_id: UUID
    locality: ActionLocality


class ApprovalProof(_AuthorizationModel):
    approval_id: UUID
    actor_id: UUID
    session_id: UUID
    action_id: UUID
    operation: ActionOperation
    resource_id: UUID
    occurred_at: datetime

    _utc = field_validator("occurred_at")(require_utc_datetime)


class ActionGrant(_AuthorizationModel):
    grant_id: UUID
    approval_id: UUID
    actor_id: UUID
    session_id: UUID
    action_id: UUID
    operation: ActionOperation
    resource_id: UUID
    locality: ActionLocality
    issued_at: datetime
    expires_at: datetime
    consumed_at: datetime | None
    revoked_at: datetime | None

    _utc = field_validator(
        "issued_at", "expires_at", "consumed_at", "revoked_at",
    )(lambda value: None if value is None else require_utc_datetime(value))

    @model_validator(mode="after")
    def validate_lifetime(self) -> Self:
        if not self.issued_at < self.expires_at <= self.issued_at + timedelta(minutes=10):
            raise ValueError("invalid grant lifetime")
        if self.consumed_at is not None and self.revoked_at is not None:
            raise ValueError("grant cannot be consumed and revoked")
        for value in (self.consumed_at, self.revoked_at):
            if value is not None and not self.issued_at <= value < self.expires_at:
                raise ValueError("terminal time outside grant lifetime")
        return self


class WorkerStatusView(_AuthorizationModel):
    worker_id: UUID
    status: WorkerStatus
    health: HealthState
    observed_at: datetime

    _utc = field_validator("observed_at")(require_utc_datetime)


class AuthorizationEvent(_AuthorizationModel):
    action_id: UUID
    sequence: int
    kind: AuthorizationEventKind
    occurred_at: datetime
    grant_id: UUID | None = None
    reason: AuthorizationReason | None = None

    _utc = field_validator("occurred_at")(require_utc_datetime)

    @model_validator(mode="after")
    def validate_event(self) -> Self:
        if self.sequence < 0:
            raise ValueError("event sequence must be nonnegative")
        if (self.kind is AuthorizationEventKind.DENIED) != (self.reason is not None):
            raise ValueError("denial event requires exactly one reason")
        return self


class AuthorizationDecision(_AuthorizationModel):
    authorized: bool
    reason: AuthorizationReason | None

    @model_validator(mode="after")
    def validate_decision(self) -> Self:
        if self.authorized == (self.reason is not None):
            raise ValueError("authorized decision has no reason; denial requires reason")
        return self
