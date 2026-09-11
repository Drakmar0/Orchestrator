"""Capability observation contracts without authorization semantics."""

from datetime import datetime
from enum import StrEnum

from pydantic import field_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.discovery import (
    DiscoveryEvidence,
    require_aware_datetime,
)


class CapabilityState(StrEnum):
    OBSERVED = "OBSERVED"
    UNAVAILABLE = "UNAVAILABLE"
    DEGRADED = "DEGRADED"
    UNSUPPORTED = "UNSUPPORTED"


class CapabilityObservation(ContractModel):
    capability: str
    state: CapabilityState
    observed_at: datetime
    evidence: tuple[DiscoveryEvidence, ...]

    _validate_observed_at = field_validator("observed_at")(
        require_aware_datetime,
    )
