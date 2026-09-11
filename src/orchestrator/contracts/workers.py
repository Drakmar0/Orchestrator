"""Local Worker contracts with separate system and Worker identities."""

from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import field_validator, model_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.capabilities import CapabilityObservation
from orchestrator.contracts.discovery import require_aware_datetime
from orchestrator.contracts.identity import IdentityType
from orchestrator.contracts.security import (
    IdentitySnapshot,
    ProvenanceEntry,
    TrustState,
)
from orchestrator.contracts.system import HealthState


class WorkerType(StrEnum):
    LOCAL_MACHINE = "LOCAL_MACHINE"


class WorkerStatus(StrEnum):
    ACTIVE = "ACTIVE"
    DEGRADED = "DEGRADED"
    LOCKED = "LOCKED"


class Worker(ContractModel):
    worker_id: UUID
    system_identity_id: UUID
    identity: IdentitySnapshot
    worker_type: WorkerType
    status: WorkerStatus
    trust_state: TrustState
    health: HealthState
    fingerprint: str
    inventory_reference: str | None
    resources_reference: str | None
    capability_observations: tuple[CapabilityObservation, ...]
    observed_at: datetime
    provenance: tuple[ProvenanceEntry, ...]

    _validate_observed_at = field_validator("observed_at")(
        require_aware_datetime,
    )

    @model_validator(mode="after")
    def validate_identity_boundary(self) -> Self:
        if self.identity.identity_type is not IdentityType.WORKER:
            raise ValueError("Worker identity must have WORKER type")
        if self.identity.identity_id == self.system_identity_id:
            raise ValueError("Worker and system identities must be distinct")
        return self
