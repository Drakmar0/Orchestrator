from datetime import datetime
from typing import Any, Self
from uuid import UUID, uuid4

from pydantic import Field, field_validator, model_validator

from orchestrator.contracts.base import ContractModel


class Event(ContractModel):
    event_id: UUID = Field(default_factory=uuid4)
    event_type: str
    timestamp: datetime
    source: str
    payload: dict[str, Any]
    correlation_id: UUID
    causation_id: UUID
    provenance: dict[str, Any]
    priority: int

    @field_validator("timestamp")
    @classmethod
    def timestamp_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp debe incluir zona horaria")
        return value


class EventDeliveryReport(ContractModel):
    """Deeply immutable report of one tracked event delivery attempt."""

    event_id: UUID
    subscriber_count: int = Field(ge=0)
    attempted_count: int = Field(ge=0)
    delivered_count: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_count_ordering(self) -> Self:
        if self.delivered_count > self.attempted_count:
            raise ValueError("delivered_count must not exceed attempted_count")
        if self.attempted_count > self.subscriber_count:
            raise ValueError(
                "attempted_count must not exceed subscriber_count",
            )
        return self
