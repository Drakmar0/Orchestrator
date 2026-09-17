"""Immutable operational-readiness policy, evaluation, check, and report contracts."""

import re
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.system import HealthState
from orchestrator.operational.contracts.common import (
    EvidenceEntry, ProfileReference, RequirementLevel,
    SchemaCompatibilityPolicy, ThresholdEntry, canonical_evidence,
    require_utc_datetime,
)


FIXED_READINESS_CHECK_IDS = (
    "identity", "security", "worker_continuity", "database_connectivity",
    "database_schema", "persistence_integrity", "required_capabilities",
    "qualification_freshness", "worker_health", "event_pipeline",
    "configuration_integrity",
)
_FIXED_CHECK_ID_SET = frozenset(FIXED_READINESS_CHECK_IDS)
_OPTIONAL_PREFIX = "optional_capability."
_CAPABILITY_ID = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")


class OperationalReadinessStatus(StrEnum):
    READY_ELIGIBLE = "READY_ELIGIBLE"
    READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
    NOT_READY = "NOT_READY"


class ReadinessCheckStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    WARNING = "WARNING"


class ReadinessFailureCode(StrEnum):
    IDENTITY_INVALID = "IDENTITY_INVALID"
    SECURITY_INTEGRITY_FAILED = "SECURITY_INTEGRITY_FAILED"
    WORKER_CONTINUITY_FAILED = "WORKER_CONTINUITY_FAILED"
    DATABASE_UNREACHABLE = "DATABASE_UNREACHABLE"
    SCHEMA_INCOMPATIBLE = "SCHEMA_INCOMPATIBLE"
    PERSISTENCE_INTEGRITY_FAILED = "PERSISTENCE_INTEGRITY_FAILED"
    REQUIRED_CAPABILITY_NOT_QUALIFIED = "REQUIRED_CAPABILITY_NOT_QUALIFIED"
    QUALIFICATION_EXPIRED = "QUALIFICATION_EXPIRED"
    WORKER_HEALTH_DEGRADED = "WORKER_HEALTH_DEGRADED"
    EVENT_PIPELINE_FAILED = "EVENT_PIPELINE_FAILED"
    CONFIGURATION_INVALID = "CONFIGURATION_INVALID"
    CHECK_EXECUTION_FAILED = "CHECK_EXECUTION_FAILED"


class ReadinessEvaluationStatus(StrEnum):
    CLAIMED = "CLAIMED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    ABANDONED = "ABANDONED"


class ReadinessEvaluationFailureCode(StrEnum):
    LEASE_EXPIRED = "LEASE_EXPIRED"
    PERSISTENCE_FAILED = "PERSISTENCE_FAILED"
    EVALUATION_FAILED = "EVALUATION_FAILED"


def _optional_utc(value: datetime | None) -> datetime | None:
    return None if value is None else require_utc_datetime(value)


class ReadinessCheck(ContractModel):
    check_id: str
    status: ReadinessCheckStatus
    requirement: RequirementLevel
    evaluated_at: datetime
    failure_code: ReadinessFailureCode | None
    evidence: tuple[EvidenceEntry, ...]

    _validate_evaluated_at = field_validator("evaluated_at")(require_utc_datetime)
    _canonicalize_evidence = field_validator("evidence")(canonical_evidence)

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if self.check_id in _FIXED_CHECK_ID_SET:
            if self.requirement is not RequirementLevel.REQUIRED:
                raise ValueError("fixed check_id requires REQUIRED requirement")
        elif self.check_id.startswith(_OPTIONAL_PREFIX):
            capability_id = self.check_id.removeprefix(_OPTIONAL_PREFIX)
            if not capability_id or _CAPABILITY_ID.fullmatch(capability_id) is None:
                raise ValueError("invalid optional check_id")
            if self.requirement is not RequirementLevel.OPTIONAL:
                raise ValueError("optional check_id requires OPTIONAL requirement")
        else:
            raise ValueError("unknown check_id")

        if self.status is ReadinessCheckStatus.PASS:
            if self.failure_code is not None:
                raise ValueError("PASS cannot contain failure_code")
        elif self.failure_code is None:
            raise ValueError("non-PASS check requires failure_code")
        if (
            self.requirement is RequirementLevel.REQUIRED
            and self.status is ReadinessCheckStatus.WARNING
        ):
            raise ValueError("REQUIRED check cannot be WARNING")
        if (
            self.requirement is RequirementLevel.OPTIONAL
            and self.status is ReadinessCheckStatus.FAIL
        ):
            raise ValueError("OPTIONAL check cannot be FAIL")
        return self


def _canonical_unique_thresholds(values: tuple[ThresholdEntry, ...]) -> tuple[ThresholdEntry, ...]:
    keys = tuple(value.key for value in values)
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate threshold key")
    return tuple(sorted(values, key=lambda value: value.key))


def _canonical_unique_profiles(values: tuple[ProfileReference, ...]) -> tuple[ProfileReference, ...]:
    keys = tuple((value.profile_id, value.profile_version) for value in values)
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate compatible profile")
    return tuple(sorted(values, key=lambda value: (value.profile_id, value.profile_version)))


class OperationalReadinessPolicy(ContractModel):
    policy_version: str
    required_check_ids: tuple[str, ...]
    accepted_health_states: tuple[HealthState, ...]
    schema_compatibility_policy: SchemaCompatibilityPolicy
    report_ttl_seconds: int = Field(gt=0)
    qualification_freshness_required: bool
    thresholds: tuple[ThresholdEntry, ...]
    compatible_profiles: tuple[ProfileReference, ...]
    optional_capability_check_prefix: str
    require_audit_subscriber: bool

    _canonicalize_thresholds = field_validator("thresholds")(_canonical_unique_thresholds)
    _canonicalize_profiles = field_validator("compatible_profiles")(_canonical_unique_profiles)

    @field_validator("required_check_ids")
    @classmethod
    def validate_required_check_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)) or set(values) != _FIXED_CHECK_ID_SET:
            raise ValueError("required_check_ids must contain exactly all fixed checks")
        return tuple(sorted(values))

    @field_validator("accepted_health_states")
    @classmethod
    def validate_health_states(cls, values: tuple[HealthState, ...]) -> tuple[HealthState, ...]:
        if set(values) != {HealthState.HEALTHY, HealthState.WARNING} or len(values) != 2:
            raise ValueError("accepted health states must be HEALTHY and WARNING")
        return (HealthState.HEALTHY, HealthState.WARNING)

    @field_validator("optional_capability_check_prefix")
    @classmethod
    def validate_optional_prefix(cls, value: str) -> str:
        if value != _OPTIONAL_PREFIX:
            raise ValueError("invalid optional capability check prefix")
        return value


class ReadinessEvaluationRecord(ContractModel):
    readiness_run_id: UUID
    system_identity_id: UUID
    worker_id: UUID
    operational_profile_id: str
    operational_profile_version: str
    status: ReadinessEvaluationStatus
    started_at: datetime
    completed_at: datetime | None
    lease_expires_at: datetime
    report_id: UUID | None
    failure_code: ReadinessEvaluationFailureCode | None
    revision: int = Field(ge=1)

    _validate_started_at = field_validator("started_at")(require_utc_datetime)
    _validate_completed_at = field_validator("completed_at")(_optional_utc)
    _validate_lease_expires_at = field_validator("lease_expires_at")(require_utc_datetime)

    @model_validator(mode="after")
    def validate_lifecycle(self) -> Self:
        active = self.status in {ReadinessEvaluationStatus.CLAIMED, ReadinessEvaluationStatus.RUNNING}
        completed = self.status is ReadinessEvaluationStatus.COMPLETED
        failed = self.status in {ReadinessEvaluationStatus.FAILED, ReadinessEvaluationStatus.ABANDONED}
        if active and any(x is not None for x in (self.completed_at, self.report_id, self.failure_code)):
            raise ValueError("active evaluation cannot contain terminal fields")
        if completed and (self.completed_at is None or self.report_id is None or self.failure_code is not None):
            raise ValueError("COMPLETED requires completed_at and report_id without failure_code")
        if failed and (self.completed_at is None or self.failure_code is None or self.report_id is not None):
            raise ValueError("failed evaluation requires completed_at and failure_code without report_id")
        if (
            self.status is ReadinessEvaluationStatus.ABANDONED
            and self.failure_code is not ReadinessEvaluationFailureCode.LEASE_EXPIRED
        ):
            raise ValueError("ABANDONED requires LEASE_EXPIRED failure_code")
        if (
            self.status is ReadinessEvaluationStatus.FAILED
            and self.failure_code is ReadinessEvaluationFailureCode.LEASE_EXPIRED
        ):
            raise ValueError("LEASE_EXPIRED requires ABANDONED status")
        if self.completed_at is not None and self.completed_at < self.started_at:
            raise ValueError("completed_at must not precede started_at")
        if self.lease_expires_at <= self.started_at:
            raise ValueError("lease_expires_at must be after started_at")
        if (
            self.status is ReadinessEvaluationStatus.COMPLETED
            and self.completed_at >= self.lease_expires_at
        ):
            raise ValueError("COMPLETED evaluation requires a live lease")
        return self


def _canonical_checks(values: tuple[ReadinessCheck, ...]) -> tuple[ReadinessCheck, ...]:
    ids = tuple(value.check_id for value in values)
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate readiness check_id")
    return tuple(sorted(values, key=lambda value: value.check_id))


def _sorted_unique_ids(values: tuple[str, ...]) -> tuple[str, ...]:
    if len(values) != len(set(values)):
        raise ValueError("duplicate projected check ID")
    return tuple(sorted(values))


class OperationalReadinessReport(ContractModel):
    report_id: UUID
    system_identity_id: UUID
    worker_id: UUID
    evaluation_started_at: datetime
    evaluation_completed_at: datetime
    policy_version: str
    operational_profile_id: str
    operational_profile_version: str
    overall_status: OperationalReadinessStatus
    valid_until: datetime
    checks: tuple[ReadinessCheck, ...]
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    evidence: tuple[EvidenceEntry, ...]

    _validate_started = field_validator("evaluation_started_at")(require_utc_datetime)
    _validate_completed = field_validator("evaluation_completed_at")(require_utc_datetime)
    _validate_valid_until = field_validator("valid_until")(require_utc_datetime)
    _canonicalize_checks = field_validator("checks")(_canonical_checks)
    _canonicalize_blockers = field_validator("blockers")(_sorted_unique_ids)
    _canonicalize_warnings = field_validator("warnings")(_sorted_unique_ids)
    _canonicalize_evidence = field_validator("evidence")(canonical_evidence)

    @model_validator(mode="after")
    def validate_projection(self) -> Self:
        if self.evaluation_completed_at < self.evaluation_started_at:
            raise ValueError("evaluation_completed_at must not precede evaluation_started_at")
        if self.valid_until <= self.evaluation_completed_at:
            raise ValueError("valid_until must be after evaluation_completed_at")
        ids = {check.check_id for check in self.checks}
        if not _FIXED_CHECK_ID_SET.issubset(ids):
            raise ValueError("report must contain all fixed readiness checks")
        expected_blockers = tuple(sorted(
            check.check_id for check in self.checks
            if check.requirement is RequirementLevel.REQUIRED and check.status is ReadinessCheckStatus.FAIL
        ))
        expected_warnings = tuple(sorted(
            check.check_id for check in self.checks
            if check.requirement is RequirementLevel.OPTIONAL and check.status is ReadinessCheckStatus.WARNING
        ))
        if self.blockers != expected_blockers:
            raise ValueError("blockers must equal required FAIL projection")
        if self.warnings != expected_warnings:
            raise ValueError("warnings must equal optional WARNING projection")
        expected_status = (
            OperationalReadinessStatus.NOT_READY if expected_blockers
            else OperationalReadinessStatus.READY_WITH_WARNINGS if expected_warnings
            else OperationalReadinessStatus.READY_ELIGIBLE
        )
        if self.overall_status is not expected_status:
            raise ValueError("overall_status must match check projections")
        return self
