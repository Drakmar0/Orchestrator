"""Immutable qualification lifecycle, profile, probe, and result contracts."""

import math
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.security import ScalarValue
from orchestrator.operational.contracts.capabilities import CapabilityFailureCode
from orchestrator.operational.contracts.common import (
    EvidenceEntry,
    ProviderConstraint,
    ThresholdEntry,
    canonical_evidence,
    require_utc_datetime,
)


class QualificationRunStatus(StrEnum):
    CLAIMED = "CLAIMED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    ABANDONED = "ABANDONED"


class ProbeType(StrEnum):
    PRESENCE = "PRESENCE"
    VERSION = "VERSION"
    READ_ONLY_OPERATION = "READ_ONLY_OPERATION"
    RESOURCE_CHECK = "RESOURCE_CHECK"
    DEPENDENCY_CHECK = "DEPENDENCY_CHECK"
    EPHEMERAL_SELF_CLEANING_PROBE = "EPHEMERAL_SELF_CLEANING_PROBE"
    TRANSACTION_ROLLBACK_PROBE = "TRANSACTION_ROLLBACK_PROBE"


class ProbeSafetyClass(StrEnum):
    SAFE_READ_ONLY = "SAFE_READ_ONLY"
    LOCAL_OBSERVATION = "LOCAL_OBSERVATION"
    EXTERNAL_READ_ONLY = "EXTERNAL_READ_ONLY"
    SANDBOXED_LOCAL_MUTATION = "SANDBOXED_LOCAL_MUTATION"
    TRANSACTION_ROLLBACK_PROBE = "TRANSACTION_ROLLBACK_PROBE"


class OptionalFailureEffect(StrEnum):
    IGNORE = "IGNORE"
    DEGRADE = "DEGRADE"


class ProbeOutcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNSUPPORTED = "UNSUPPORTED"
    TIMEOUT = "TIMEOUT"
    ERROR = "ERROR"


class ProbeFailureCode(StrEnum):
    EXECUTABLE_NOT_FOUND = "EXECUTABLE_NOT_FOUND"
    VERSION_UNAVAILABLE = "VERSION_UNAVAILABLE"
    DEPENDENCY_MISSING = "DEPENDENCY_MISSING"
    TIMEOUT = "TIMEOUT"
    OUTPUT_LIMIT_EXCEEDED = "OUTPUT_LIMIT_EXCEEDED"
    UNSUPPORTED_PLATFORM = "UNSUPPORTED_PLATFORM"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    INVALID_OUTPUT = "INVALID_OUTPUT"
    PROBE_EXECUTION_FAILED = "PROBE_EXECUTION_FAILED"
    RESOURCE_INSUFFICIENT = "RESOURCE_INSUFFICIENT"


_ACTIVE_RUN_STATUSES = frozenset(
    {QualificationRunStatus.CLAIMED, QualificationRunStatus.RUNNING},
)
_FAILED_RUN_STATUSES = frozenset(
    {QualificationRunStatus.FAILED, QualificationRunStatus.ABANDONED},
)
_TERMINAL_RUN_STATUSES = frozenset(
    {
        QualificationRunStatus.COMPLETED,
        QualificationRunStatus.FAILED,
        QualificationRunStatus.ABANDONED,
    },
)
_CONTROLLED_MUTATION_PAIRS = {
    ProbeType.EPHEMERAL_SELF_CLEANING_PROBE:
        ProbeSafetyClass.SANDBOXED_LOCAL_MUTATION,
    ProbeType.TRANSACTION_ROLLBACK_PROBE:
        ProbeSafetyClass.TRANSACTION_ROLLBACK_PROBE,
}
_CONTROLLED_MUTATION_SAFETY_CLASSES = frozenset(
    _CONTROLLED_MUTATION_PAIRS.values(),
)


def _optional_utc_datetime(value: datetime | None) -> datetime | None:
    return None if value is None else require_utc_datetime(value)


def _canonical_unique_strings(
    values: tuple[str, ...],
    *,
    label: str,
) -> tuple[str, ...]:
    if len(values) != len(set(values)):
        raise ValueError(f"duplicate {label}")
    return tuple(sorted(values))


def _canonical_probe_result_ids(values: tuple[UUID, ...]) -> tuple[UUID, ...]:
    return tuple(sorted(set(values), key=str))


def _finite_scalar(value: ScalarValue) -> ScalarValue:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("normalized_value float must be finite")
    return value


def _canonical_thresholds(
    entries: tuple[ThresholdEntry, ...],
) -> tuple[ThresholdEntry, ...]:
    keys = tuple(entry.key for entry in entries)
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate operational threshold key")
    return tuple(sorted(entries, key=lambda entry: entry.key))


def _canonical_provider_constraints(
    entries: tuple[ProviderConstraint, ...],
) -> tuple[ProviderConstraint, ...]:
    keys = tuple(entry.key for entry in entries)
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate provider constraint key")
    return tuple(sorted(entries, key=lambda entry: entry.key))


class QualificationRun(ContractModel):
    qualification_run_id: UUID
    capability_id: str
    worker_id: UUID
    provider_reference: str
    profile_version: str
    status: QualificationRunStatus
    started_at: datetime
    completed_at: datetime | None
    lease_expires_at: datetime
    probe_result_ids: tuple[UUID, ...]
    failure_code: CapabilityFailureCode | None
    revision: int = Field(ge=1)

    _validate_started_at = field_validator("started_at")(require_utc_datetime)
    _validate_completed_at = field_validator("completed_at")(
        _optional_utc_datetime,
    )
    _validate_lease_expires_at = field_validator("lease_expires_at")(
        require_utc_datetime,
    )
    _canonicalize_probe_result_ids = field_validator("probe_result_ids")(
        _canonical_probe_result_ids,
    )

    @model_validator(mode="after")
    def validate_lifecycle_shape(self) -> Self:
        if self.status in _ACTIVE_RUN_STATUSES and self.completed_at is not None:
            raise ValueError("active run cannot contain completed_at")
        if self.status in _TERMINAL_RUN_STATUSES and self.completed_at is None:
            raise ValueError("terminal run requires completed_at")
        if self.completed_at is not None and self.completed_at < self.started_at:
            raise ValueError("completed_at must not precede started_at")
        if self.lease_expires_at <= self.started_at:
            raise ValueError("lease_expires_at must be after started_at")

        if self.status in _FAILED_RUN_STATUSES and self.failure_code is None:
            raise ValueError("failed run requires failure_code")
        if (
            self.status in _FAILED_RUN_STATUSES
            and self.failure_code is not CapabilityFailureCode.QUALIFICATION_FAILED
        ):
            raise ValueError("failed run requires QUALIFICATION_FAILED failure_code")
        if self.status not in _FAILED_RUN_STATUSES and self.failure_code is not None:
            raise ValueError("non-failed run cannot contain failure_code")
        return self


class QualificationProfile(ContractModel):
    capability_id: str
    profile_version: str
    required_probe_ids: tuple[str, ...]
    optional_probe_ids: tuple[str, ...]
    ttl_seconds: int = Field(gt=0)
    dependency_requirements: tuple[str, ...]
    operational_thresholds: tuple[ThresholdEntry, ...]
    provider_constraints: tuple[ProviderConstraint, ...]
    optional_failure_effect: OptionalFailureEffect

    _canonicalize_thresholds = field_validator("operational_thresholds")(
        _canonical_thresholds,
    )
    _canonicalize_provider_constraints = field_validator("provider_constraints")(
        _canonical_provider_constraints,
    )

    @field_validator("required_probe_ids")
    @classmethod
    def canonicalize_required_probe_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _canonical_unique_strings(values, label="required probe ID")

    @field_validator("optional_probe_ids")
    @classmethod
    def canonicalize_optional_probe_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _canonical_unique_strings(values, label="optional probe ID")

    @field_validator("dependency_requirements")
    @classmethod
    def canonicalize_dependencies(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _canonical_unique_strings(values, label="dependency requirement")

    @model_validator(mode="after")
    def validate_disjoint_probe_ids(self) -> Self:
        if set(self.required_probe_ids) & set(self.optional_probe_ids):
            raise ValueError("required and optional probe IDs overlap")
        return self


class ProbeDefinition(ContractModel):
    probe_id: str
    capability_id: str
    probe_type: ProbeType
    safety_class: ProbeSafetyClass
    command_id: str | None = Field(
        pattern=r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$",
    )
    timeout_seconds: int = Field(gt=0)
    max_output_bytes: int = Field(gt=0)
    working_directory_policy: str
    environment_policy: str

    @model_validator(mode="after")
    def validate_controlled_mutation_pair(self) -> Self:
        expected_safety = _CONTROLLED_MUTATION_PAIRS.get(self.probe_type)
        if expected_safety is not None and self.safety_class is not expected_safety:
            raise ValueError("controlled mutation probe requires matching safety class")
        if (
            expected_safety is None
            and self.safety_class in _CONTROLLED_MUTATION_SAFETY_CLASSES
        ):
            raise ValueError("controlled mutation safety class requires matching probe type")
        return self


class ProbeResult(ContractModel):
    probe_result_id: UUID
    probe_id: str
    capability_id: str
    worker_id: UUID
    provider_reference: str
    started_at: datetime
    completed_at: datetime
    outcome: ProbeOutcome
    normalized_value: ScalarValue
    failure_code: ProbeFailureCode | None
    evidence: tuple[EvidenceEntry, ...]

    _validate_started_at = field_validator("started_at")(require_utc_datetime)
    _validate_completed_at = field_validator("completed_at")(require_utc_datetime)
    _validate_normalized_value = field_validator("normalized_value")(_finite_scalar)
    _canonicalize_evidence = field_validator("evidence")(canonical_evidence)

    @model_validator(mode="after")
    def validate_result_shape(self) -> Self:
        if self.completed_at < self.started_at:
            raise ValueError("completed_at must not precede started_at")
        if self.outcome is ProbeOutcome.PASS and self.failure_code is not None:
            raise ValueError("PASS cannot contain failure_code")
        if self.outcome is not ProbeOutcome.PASS and self.failure_code is None:
            raise ValueError("non-PASS outcome requires failure_code")
        return self
