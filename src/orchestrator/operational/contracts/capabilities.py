"""Immutable current-state and history contracts for capabilities."""

import json
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.common import (
    EvidenceEntry,
    RequirementLevel,
    canonical_evidence,
    require_utc_datetime,
)


class CapabilityRecordStatus(StrEnum):
    OBSERVED = "OBSERVED"
    QUALIFICATION_PENDING = "QUALIFICATION_PENDING"
    QUALIFIED = "QUALIFIED"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    REVOKED = "REVOKED"


class CapabilityFailureCode(StrEnum):
    OBSERVATION_INCOMPLETE = "OBSERVATION_INCOMPLETE"
    OBSERVATION_UNAVAILABLE = "OBSERVATION_UNAVAILABLE"
    QUALIFICATION_FAILED = "QUALIFICATION_FAILED"
    QUALIFICATION_DEGRADED = "QUALIFICATION_DEGRADED"
    ELIGIBILITY_REVOKED = "ELIGIBILITY_REVOKED"


_FAILURE_STATUSES = frozenset(
    {
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE,
        CapabilityRecordStatus.REVOKED,
    },
)

_ASSESSMENT_RESULT_STATUSES = frozenset(
    {
        CapabilityRecordStatus.QUALIFIED,
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE,
        CapabilityRecordStatus.REVOKED,
    },
)


def _validate_failure_code_for_status(
    status: CapabilityRecordStatus,
    failure_code: CapabilityFailureCode | None,
) -> None:
    if (
        status is CapabilityRecordStatus.REVOKED
        and failure_code is not CapabilityFailureCode.ELIGIBILITY_REVOKED
    ):
        raise ValueError("REVOKED requires ELIGIBILITY_REVOKED failure_code")
    if (
        status is not CapabilityRecordStatus.REVOKED
        and failure_code is CapabilityFailureCode.ELIGIBILITY_REVOKED
    ):
        raise ValueError("ELIGIBILITY_REVOKED requires REVOKED status")


def _optional_utc_datetime(value: datetime | None) -> datetime | None:
    return None if value is None else require_utc_datetime(value)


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


def _canonical_probe_result_ids(values: tuple[UUID, ...]) -> tuple[UUID, ...]:
    return tuple(sorted(set(values), key=str))


class CapabilityRecord(ContractModel):
    capability_id: str
    worker_id: UUID
    status: CapabilityRecordStatus
    provider_reference: str
    provider_fingerprint: str | None
    observed_at: datetime
    qualified_at: datetime | None
    valid_until: datetime | None
    qualification_profile_version: str | None
    dependency_fingerprint: str | None
    worker_fingerprint: str
    evidence: tuple[EvidenceEntry, ...]
    failure_code: CapabilityFailureCode | None
    revision: int = Field(ge=1)
    provenance: tuple[ProvenanceEntry, ...]

    _validate_observed_at = field_validator("observed_at")(require_utc_datetime)
    _validate_qualified_at = field_validator("qualified_at")(
        _optional_utc_datetime,
    )
    _validate_valid_until = field_validator("valid_until")(
        _optional_utc_datetime,
    )
    _canonicalize_evidence = field_validator("evidence")(canonical_evidence)
    _canonicalize_provenance = field_validator("provenance")(
        _canonical_provenance,
    )

    @model_validator(mode="after")
    def validate_state_shape(self) -> Self:
        is_qualified = self.status is CapabilityRecordStatus.QUALIFIED
        qualification_metadata = (
            self.qualified_at,
            self.valid_until,
            self.qualification_profile_version,
        )
        if is_qualified:
            if self.provider_fingerprint is None or any(
                value is None for value in qualification_metadata
            ):
                raise ValueError(
                    "QUALIFIED requires provider fingerprint and qualification metadata",
                )
            if self.valid_until <= self.qualified_at:
                raise ValueError("valid_until must be after qualified_at")
        elif any(value is not None for value in qualification_metadata):
            raise ValueError(
                "non-QUALIFIED records cannot contain qualification metadata",
            )

        if self.status in _FAILURE_STATUSES and self.failure_code is None:
            raise ValueError("failure status requires failure_code")
        if self.status not in _FAILURE_STATUSES and self.failure_code is not None:
            raise ValueError("non-failure status cannot contain failure_code")
        _validate_failure_code_for_status(self.status, self.failure_code)
        if (
            self.provider_fingerprint is None
            and self.status is not CapabilityRecordStatus.UNAVAILABLE
        ):
            raise ValueError(
                "missing provider_fingerprint requires UNAVAILABLE status",
            )
        return self


class CapabilityAssessment(ContractModel):
    assessment_id: UUID
    qualification_run_id: UUID
    capability_id: str
    worker_id: UUID
    provider_reference: str
    profile_version: str
    previous_status: CapabilityRecordStatus
    resulting_status: CapabilityRecordStatus
    assessed_at: datetime
    valid_until: datetime | None
    probe_result_ids: tuple[UUID, ...]
    failure_code: CapabilityFailureCode | None
    evidence: tuple[EvidenceEntry, ...]
    provenance: tuple[ProvenanceEntry, ...]

    _validate_assessed_at = field_validator("assessed_at")(require_utc_datetime)
    _validate_valid_until = field_validator("valid_until")(
        _optional_utc_datetime,
    )
    _canonicalize_probe_result_ids = field_validator("probe_result_ids")(
        _canonical_probe_result_ids,
    )
    _canonicalize_evidence = field_validator("evidence")(canonical_evidence)
    _canonicalize_provenance = field_validator("provenance")(
        _canonical_provenance,
    )

    @model_validator(mode="after")
    def validate_result_shape(self) -> Self:
        if self.resulting_status not in _ASSESSMENT_RESULT_STATUSES:
            raise ValueError(
                "resulting_status must be a terminal qualification outcome",
            )
        if (
            self.previous_status is CapabilityRecordStatus.REVOKED
            and self.resulting_status is not CapabilityRecordStatus.REVOKED
        ):
            raise ValueError("REVOKED assessment can only remain REVOKED")

        is_qualified = self.resulting_status is CapabilityRecordStatus.QUALIFIED
        if is_qualified:
            if self.valid_until is None:
                raise ValueError("QUALIFIED assessment requires valid_until")
            if self.valid_until <= self.assessed_at:
                raise ValueError("valid_until must be after assessed_at")
        elif self.valid_until is not None:
            raise ValueError(
                "non-QUALIFIED assessment cannot contain valid_until",
            )

        if self.resulting_status in _FAILURE_STATUSES and self.failure_code is None:
            raise ValueError("failure status requires failure_code")
        if (
            self.resulting_status not in _FAILURE_STATUSES
            and self.failure_code is not None
        ):
            raise ValueError("non-failure status cannot contain failure_code")
        _validate_failure_code_for_status(
            self.resulting_status,
            self.failure_code,
        )
        return self


class OperationalCapabilityRequirement(ContractModel):
    capability_id: str
    requirement: RequirementLevel
    qualification_profile_version: str


def _canonical_requirements(
    requirements: tuple[OperationalCapabilityRequirement, ...],
) -> tuple[OperationalCapabilityRequirement, ...]:
    capability_ids = tuple(item.capability_id for item in requirements)
    if len(capability_ids) != len(set(capability_ids)):
        raise ValueError("duplicate capability requirement")
    return tuple(sorted(requirements, key=lambda item: item.capability_id))


class OperationalProfile(ContractModel):
    profile_id: str
    profile_version: str
    requirements: tuple[OperationalCapabilityRequirement, ...]

    _canonicalize_requirements = field_validator("requirements")(
        _canonical_requirements,
    )
