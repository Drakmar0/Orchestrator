"""Immutable, provider-neutral contracts for text inference."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from orchestrator.contracts.base import ContractModel


class ModelRole(StrEnum):
    SYSTEM = "SYSTEM"
    USER = "USER"
    ASSISTANT = "ASSISTANT"


class DataClassification(StrEnum):
    PUBLIC = "PUBLIC"
    INTERNAL = "INTERNAL"
    PRIVATE = "PRIVATE"
    SECRET = "SECRET"


class ModelLocality(StrEnum):
    LOCAL = "LOCAL"
    REMOTE = "REMOTE"


class BillingMode(StrEnum):
    LOCAL = "LOCAL"
    FREE = "FREE"
    PAID = "PAID"
    UNKNOWN = "UNKNOWN"


class CostSource(StrEnum):
    PROVIDER_REPORTED = "PROVIDER_REPORTED"
    CONFIGURED_PRICE = "CONFIGURED_PRICE"
    NOT_AVAILABLE = "NOT_AVAILABLE"


class FinishReason(StrEnum):
    STOP = "STOP"
    LENGTH = "LENGTH"
    CONTENT_FILTER = "CONTENT_FILTER"
    OTHER = "OTHER"


class ModelInvocationStatus(StrEnum):
    DENIED = "DENIED"
    STARTED = "STARTED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class ModelErrorCode(StrEnum):
    DESTINATION_NOT_CONFIGURED = "DESTINATION_NOT_CONFIGURED"
    UNAVAILABLE = "UNAVAILABLE"
    TIMEOUT = "TIMEOUT"
    AUTHENTICATION = "AUTHENTICATION"
    QUOTA = "QUOTA"
    REQUEST_REJECTED = "REQUEST_REJECTED"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    PROVIDER_FAILURE = "PROVIDER_FAILURE"
    PRIVACY_DENIED = "PRIVACY_DENIED"
    BILLING_DENIED = "BILLING_DENIED"
    AUDIT_FAILURE = "AUDIT_FAILURE"


class ModelInvocationError(RuntimeError):
    """Closed public error; external exception text never enters the message."""

    def __init__(self, code: ModelErrorCode) -> None:
        self.code = code
        super().__init__(f"model invocation {code.value.lower().replace('_', ' ')}")


class ModelMessage(ContractModel):
    role: ModelRole
    content: str = Field(min_length=1)


class ModelRequest(ContractModel):
    request_id: UUID
    messages: tuple[ModelMessage, ...] = Field(min_length=1)
    data_classification: DataClassification
    temperature: float | None = None
    max_output_tokens: int | None = Field(default=None, gt=0)


class ModelSelection(ContractModel):
    provider_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)


class ModelDescriptor(ContractModel):
    provider_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    locality: ModelLocality
    billing_mode: BillingMode
    version: str | None = None


class ModelUsage(ContractModel):
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class CostEstimate(ContractModel):
    source: CostSource
    amount: Decimal | None = Field(default=None, ge=0)
    currency: str | None = None

    @model_validator(mode="after")
    def validate_source(self) -> CostEstimate:
        if self.source is CostSource.NOT_AVAILABLE:
            valid = self.amount is None and self.currency is None
        else:
            valid = self.amount is not None and self.currency is not None
        if not valid:
            raise ValueError("cost source and amount/currency disagree")
        return self


class ModelResponse(ContractModel):
    request_id: UUID
    selection: ModelSelection
    output_text: str = Field(min_length=1)
    finish_reason: FinishReason
    reported_version: str | None = None
    usage: ModelUsage = Field(default_factory=ModelUsage)
    cost: CostEstimate = Field(
        default_factory=lambda: CostEstimate(source=CostSource.NOT_AVAILABLE)
    )


class ModelInvocationRecord(ContractModel):
    request_id: UUID
    sequence: int
    status: ModelInvocationStatus
    occurred_at: datetime
    selection: ModelSelection
    locality: ModelLocality | None
    data_classification: DataClassification
    reported_version: str | None = None
    error_code: ModelErrorCode | None = None
    usage: ModelUsage = Field(default_factory=ModelUsage)
    cost: CostEstimate = Field(
        default_factory=lambda: CostEstimate(source=CostSource.NOT_AVAILABLE)
    )

    @field_validator("occurred_at")
    @classmethod
    def require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("occurred_at must be UTC")
        return value

    @model_validator(mode="after")
    def validate_sequence_and_status(self) -> ModelInvocationRecord:
        valid = (
            (self.sequence == 0 and self.status in {ModelInvocationStatus.DENIED, ModelInvocationStatus.STARTED})
            or (self.sequence == 1 and self.status in {ModelInvocationStatus.SUCCEEDED, ModelInvocationStatus.FAILED})
        )
        if not valid:
            raise ValueError("invocation status does not match sequence")
        failed = self.status in {ModelInvocationStatus.DENIED, ModelInvocationStatus.FAILED}
        if failed != (self.error_code is not None):
            raise ValueError("invocation error code does not match status")
        return self
