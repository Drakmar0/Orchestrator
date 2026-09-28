from datetime import datetime, timezone
from importlib import import_module

from orchestrator.contracts.system import HealthState
from orchestrator.operational.contracts.common import RequirementLevel
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    OperationalReadinessStatus,
    ReadinessCheck,
    ReadinessCheckStatus,
    ReadinessFailureCode,
)


def readiness_policy_module():
    return import_module("orchestrator.operational.readiness_policy")

NOW = datetime(2026, 9, 28, tzinfo=timezone.utc)


def check(
    check_id: str,
    requirement: RequirementLevel,
    status: ReadinessCheckStatus,
) -> ReadinessCheck:
    return ReadinessCheck(
        check_id=check_id,
        requirement=requirement,
        status=status,
        evaluated_at=NOW,
        failure_code=(
            None if status is ReadinessCheckStatus.PASS
            else ReadinessFailureCode.CHECK_EXECUTION_FAILED
        ),
        evidence=(),
    )


def test_initial_policy_requires_exactly_the_eleven_fixed_checks() -> None:
    assert readiness_policy_module().INITIAL_READINESS_POLICY.required_check_ids == tuple(sorted(FIXED_READINESS_CHECK_IDS))


def test_initial_policy_uses_120_second_report_ttl() -> None:
    assert readiness_policy_module().INITIAL_READINESS_POLICY.report_ttl_seconds == 120


def test_initial_policy_accepts_healthy_and_warning_workers() -> None:
    assert readiness_policy_module().INITIAL_READINESS_POLICY.accepted_health_states == (
        HealthState.HEALTHY,
        HealthState.WARNING,
    )


def test_required_failure_makes_report_not_ready() -> None:
    failed = check("identity", RequirementLevel.REQUIRED, ReadinessCheckStatus.FAIL)
    assert readiness_policy_module().derive_overall_status((failed,)) is OperationalReadinessStatus.NOT_READY


def test_optional_warning_makes_report_ready_with_warnings() -> None:
    warning = check(
        "optional_capability.runtime.node",
        RequirementLevel.OPTIONAL,
        ReadinessCheckStatus.WARNING,
    )
    assert readiness_policy_module().derive_overall_status((warning,)) is OperationalReadinessStatus.READY_WITH_WARNINGS


def test_all_passing_checks_make_report_ready_eligible() -> None:
    passing = check("identity", RequirementLevel.REQUIRED, ReadinessCheckStatus.PASS)
    assert readiness_policy_module().derive_overall_status((passing,)) is OperationalReadinessStatus.READY_ELIGIBLE
