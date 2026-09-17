"""Immutable READY gate decision and transition contracts.

`ReadyGateDecision` is authoritative for `GRANTED`/`DENIED`, its denial codes, and
the report it consumed. `ReadyTransitionRecord` is authoritative for `PENDING`,
`APPLIED`, `FAILED`, and `ABANDONED`. Both are immutable snapshots: the
`PENDING -> APPLIED | FAILED | ABANDONED` transition table, terminal immutability,
revision increments, and optimistic concurrency are enforced by the versioned
repository and the gate itself, not by rewriting an existing contract instance.
"""

import json
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.contracts.system import SystemState
from orchestrator.operational.contracts.common import (
    Sha256Digest,
    require_utc_datetime,
)


class ReadyGateOutcome(StrEnum):
    GRANTED = "GRANTED"
    DENIED = "DENIED"


class GateDenialCode(StrEnum):
    """Declared canonical order for gate denial reasons."""

    REPORT_EXPIRED = "REPORT_EXPIRED"
    REPORT_IDENTITY_MISMATCH = "REPORT_IDENTITY_MISMATCH"
    REPORT_WORKER_MISMATCH = "REPORT_WORKER_MISMATCH"
    POLICY_VERSION_MISMATCH = "POLICY_VERSION_MISMATCH"
    REPORT_NOT_READY = "REPORT_NOT_READY"
    INVALID_RUNTIME_STATE = "INVALID_RUNTIME_STATE"


class ReadyTransitionStatus(StrEnum):
    PENDING = "PENDING"
    APPLIED = "APPLIED"
    FAILED = "FAILED"
    ABANDONED = "ABANDONED"


class ReadyTransitionFailureCode(StrEnum):
    GRANTED_EVENT_PUBLICATION_FAILED = "GRANTED_EVENT_PUBLICATION_FAILED"
    STATE_TRANSITION_FAILED = "STATE_TRANSITION_FAILED"
    PENDING_FROM_PREVIOUS_BOOT = "PENDING_FROM_PREVIOUS_BOOT"


_DENIAL_ORDER = {code: position for position, code in enumerate(GateDenialCode)}
_FAILED_STATUS_CODES = frozenset(
    {
        ReadyTransitionFailureCode.GRANTED_EVENT_PUBLICATION_FAILED,
        ReadyTransitionFailureCode.STATE_TRANSITION_FAILED,
    },
)
_READY_TRANSITION = (SystemState.INITIALIZING, SystemState.READY)


def _canonical_provenance_key(entry: ProvenanceEntry) -> str:
    return json.dumps(
        entry.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _canonical_provenance(
    entries: tuple[ProvenanceEntry, ...],
) -> tuple[ProvenanceEntry, ...]:
    return tuple(sorted(entries, key=_canonical_provenance_key))


def _canonical_reason_codes(
    values: tuple[GateDenialCode, ...],
) -> tuple[GateDenialCode, ...]:
    if len(values) != len(set(values)):
        raise ValueError("duplicate gate denial reason code")
    return tuple(sorted(values, key=_DENIAL_ORDER.__getitem__))


class ReadyGateDecision(ContractModel):
    decision_id: UUID
    report_id: UUID
    system_identity_id: UUID
    worker_id: UUID
    outcome: ReadyGateOutcome
    decided_at: datetime
    policy_version: str
    operational_profile_id: str
    operational_profile_version: str
    reason_codes: tuple[GateDenialCode, ...]
    evidence_reference: Sha256Digest
    provenance: tuple[ProvenanceEntry, ...]

    _validate_decided_at = field_validator("decided_at")(require_utc_datetime)
    _canonicalize_reason_codes = field_validator("reason_codes")(
        _canonical_reason_codes,
    )
    _canonicalize_provenance = field_validator("provenance")(
        _canonical_provenance,
    )

    @model_validator(mode="after")
    def validate_outcome_shape(self) -> Self:
        if self.outcome is ReadyGateOutcome.GRANTED:
            if self.reason_codes:
                raise ValueError("GRANTED decision cannot contain reason_codes")
        elif not self.reason_codes:
            raise ValueError("DENIED decision requires non-empty reason_codes")
        return self


class ReadyTransitionRecord(ContractModel):
    transition_id: UUID
    decision_id: UUID
    report_id: UUID
    from_state: SystemState
    to_state: SystemState
    status: ReadyTransitionStatus
    created_at: datetime
    updated_at: datetime
    failure_code: ReadyTransitionFailureCode | None
    revision: int = Field(ge=1)
    provenance: tuple[ProvenanceEntry, ...]

    _validate_created_at = field_validator("created_at")(require_utc_datetime)
    _validate_updated_at = field_validator("updated_at")(require_utc_datetime)
    _canonicalize_provenance = field_validator("provenance")(
        _canonical_provenance,
    )

    @model_validator(mode="after")
    def validate_transition_shape(self) -> Self:
        if (self.from_state, self.to_state) != _READY_TRANSITION:
            raise ValueError(
                "transition record only represents INITIALIZING -> READY",
            )
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must not precede created_at")
        if self.status is ReadyTransitionStatus.FAILED:
            if self.failure_code not in _FAILED_STATUS_CODES:
                raise ValueError(
                    "FAILED requires GRANTED_EVENT_PUBLICATION_FAILED or "
                    "STATE_TRANSITION_FAILED failure_code",
                )
        elif self.status is ReadyTransitionStatus.ABANDONED:
            if (
                self.failure_code
                is not ReadyTransitionFailureCode.PENDING_FROM_PREVIOUS_BOOT
            ):
                raise ValueError(
                    "ABANDONED requires PENDING_FROM_PREVIOUS_BOOT failure_code",
                )
        elif self.failure_code is not None:
            raise ValueError("PENDING and APPLIED cannot contain failure_code")
        return self