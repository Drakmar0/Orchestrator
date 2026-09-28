"""Canonical assembly of immutable operational-readiness reports."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from orchestrator.operational.contracts.capabilities import OperationalProfile
from orchestrator.operational.contracts.common import (
    EvidenceEntry,
    RequirementLevel,
    canonical_evidence,
)
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessPolicy,
    OperationalReadinessReport,
    ReadinessCheck,
    ReadinessCheckStatus,
)
from orchestrator.operational.readiness_policy import derive_overall_status


@dataclass(frozen=True, slots=True)
class ReadinessReportInputs:
    report_id: UUID
    system_identity_id: UUID
    worker_id: UUID
    started_at: datetime
    completed_at: datetime
    profile: OperationalProfile
    policy: OperationalReadinessPolicy
    checks: tuple[ReadinessCheck, ...]
    evidence: tuple[EvidenceEntry, ...]


def assemble_report(inputs: ReadinessReportInputs) -> OperationalReadinessReport:
    checks = tuple(sorted(inputs.checks, key=lambda check: check.check_id))
    blockers = tuple(
        check.check_id
        for check in checks
        if check.requirement is RequirementLevel.REQUIRED
        and check.status is ReadinessCheckStatus.FAIL
    )
    warnings = tuple(
        check.check_id
        for check in checks
        if check.requirement is RequirementLevel.OPTIONAL
        and check.status is ReadinessCheckStatus.WARNING
    )
    return OperationalReadinessReport(
        report_id=inputs.report_id,
        system_identity_id=inputs.system_identity_id,
        worker_id=inputs.worker_id,
        evaluation_started_at=inputs.started_at,
        evaluation_completed_at=inputs.completed_at,
        policy_version=inputs.policy.policy_version,
        operational_profile_id=inputs.profile.profile_id,
        operational_profile_version=inputs.profile.profile_version,
        overall_status=derive_overall_status(checks),
        valid_until=inputs.completed_at + timedelta(
            seconds=inputs.policy.report_ttl_seconds,
        ),
        checks=checks,
        blockers=blockers,
        warnings=warnings,
        evidence=canonical_evidence(inputs.evidence),
    )
