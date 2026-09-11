"""Consolidated immutable local runtime snapshot contract."""

from datetime import datetime
from typing import Self

from pydantic import field_validator, model_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.capabilities import CapabilityObservation
from orchestrator.contracts.discovery import (
    DiscoveryEvidence,
    EnvironmentSnapshot,
    HardwareSnapshot,
    ResourceSnapshot,
    RuntimeSnapshot,
    SoftwareSnapshot,
    require_aware_datetime,
)
from orchestrator.contracts.identity import IdentityType
from orchestrator.contracts.security import IdentitySnapshot, SecurityContext
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import Worker


class LocalRuntimeSnapshot(ContractModel):
    system_identity: IdentitySnapshot
    worker: Worker
    environment: EnvironmentSnapshot
    hardware: HardwareSnapshot
    software: SoftwareSnapshot
    runtimes: RuntimeSnapshot
    resources: ResourceSnapshot
    security_context: SecurityContext
    health: HealthState
    capabilities: tuple[CapabilityObservation, ...]
    evidence: tuple[DiscoveryEvidence, ...]
    created_at: datetime

    _validate_created_at = field_validator("created_at")(
        require_aware_datetime,
    )

    @model_validator(mode="after")
    def validate_identity_boundary(self) -> Self:
        if self.system_identity.identity_type is not IdentityType.SYSTEM:
            raise ValueError("System identity must have SYSTEM type")
        if self.worker.system_identity_id != self.system_identity.identity_id:
            raise ValueError("Worker must reference the snapshot system identity")
        return self
