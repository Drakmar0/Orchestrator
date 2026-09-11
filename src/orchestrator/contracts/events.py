from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import Field, field_validator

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
