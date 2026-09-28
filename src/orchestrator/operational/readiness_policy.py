"""Initial immutable operational-readiness policy and status derivation."""

from orchestrator.contracts.system import HealthState
from orchestrator.operational.contracts.common import (
    ProfileReference,
    RequirementLevel,
    SchemaCompatibilityPolicy,
)
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    OperationalReadinessPolicy,
    OperationalReadinessStatus,
    ReadinessCheck,
    ReadinessCheckStatus,
)


INITIAL_READINESS_POLICY = OperationalReadinessPolicy(
    policy_version="1",
    required_check_ids=FIXED_READINESS_CHECK_IDS,
    accepted_health_states=(HealthState.HEALTHY, HealthState.WARNING),
    schema_compatibility_policy=SchemaCompatibilityPolicy.EXACT_REVISION,
    report_ttl_seconds=120,
    qualification_freshness_required=True,
    thresholds=(),
    compatible_profiles=(
        ProfileReference(profile_id="worker.windows.local", profile_version="1"),
    ),
    optional_capability_check_prefix="optional_capability.",
    require_audit_subscriber=False,
)


def derive_overall_status(
    checks: tuple[ReadinessCheck, ...],
) -> OperationalReadinessStatus:
    if any(
        check.requirement is RequirementLevel.REQUIRED
        and check.status is not ReadinessCheckStatus.PASS
        for check in checks
    ):
        return OperationalReadinessStatus.NOT_READY
    if any(
        check.requirement is RequirementLevel.OPTIONAL
        and check.status is ReadinessCheckStatus.WARNING
        for check in checks
    ):
        return OperationalReadinessStatus.READY_WITH_WARNINGS
    return OperationalReadinessStatus.READY_ELIGIBLE
