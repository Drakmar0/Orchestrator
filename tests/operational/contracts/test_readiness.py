from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from pydantic import ValidationError

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.contracts.system import HealthState
from orchestrator.operational.contracts.common import (
    EvidenceEntry, ProfileReference, RequirementLevel,
    SchemaCompatibilityPolicy, ThresholdEntry,
)
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    OperationalReadinessPolicy, OperationalReadinessReport,
    OperationalReadinessStatus, ReadinessCheck, ReadinessCheckStatus,
    ReadinessEvaluationFailureCode, ReadinessEvaluationRecord,
    ReadinessEvaluationStatus, ReadinessFailureCode,
)

NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)
RUN_ID = UUID("00000000-0000-0000-0000-000000000501")
REPORT_ID = UUID("00000000-0000-0000-0000-000000000502")
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000503")
WORKER_ID = UUID("00000000-0000-0000-0000-000000000504")


def evidence() -> EvidenceEntry:
    return EvidenceEntry(source="readiness", key="ok", normalized_value=True,
        output_digest=None, diagnostic_excerpt=None, observed_at=NOW,
        provenance=(ProvenanceEntry(key="source", value="test"),))


def readiness_check(*, check_id: str = "identity",
                    status: ReadinessCheckStatus = ReadinessCheckStatus.PASS,
                    requirement: RequirementLevel = RequirementLevel.REQUIRED,
                    **overrides: object) -> ReadinessCheck:
    fields: dict[str, object] = dict(check_id=check_id, status=status,
        requirement=requirement, evaluated_at=NOW,
        failure_code=None if status is ReadinessCheckStatus.PASS else ReadinessFailureCode.CHECK_EXECUTION_FAILED,
        evidence=(evidence(),))
    fields.update(overrides)
    return ReadinessCheck(**fields)


def baseline_checks() -> tuple[ReadinessCheck, ...]:
    return tuple(readiness_check(check_id=check_id) for check_id in reversed(FIXED_READINESS_CHECK_IDS))


def report(**overrides: object) -> OperationalReadinessReport:
    fields: dict[str, object] = dict(report_id=REPORT_ID, system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID, evaluation_started_at=NOW,
        evaluation_completed_at=NOW + timedelta(seconds=1), policy_version="1",
        operational_profile_id="x13", operational_profile_version="1",
        overall_status=OperationalReadinessStatus.READY_ELIGIBLE,
        valid_until=NOW + timedelta(seconds=121), checks=baseline_checks(),
        blockers=(), warnings=(), evidence=(evidence(),))
    fields.update(overrides)
    return OperationalReadinessReport(**fields)


def evaluation(*, status: ReadinessEvaluationStatus = ReadinessEvaluationStatus.RUNNING,
               **overrides: object) -> ReadinessEvaluationRecord:
    terminal = status in {ReadinessEvaluationStatus.COMPLETED,
        ReadinessEvaluationStatus.FAILED, ReadinessEvaluationStatus.ABANDONED}
    failed = status in {ReadinessEvaluationStatus.FAILED, ReadinessEvaluationStatus.ABANDONED}
    fields: dict[str, object] = dict(readiness_run_id=RUN_ID,
        system_identity_id=SYSTEM_ID, worker_id=WORKER_ID,
        operational_profile_id="x13", operational_profile_version="1", status=status,
        started_at=NOW, completed_at=NOW + timedelta(seconds=1) if terminal else None,
        lease_expires_at=NOW + timedelta(seconds=120),
        report_id=REPORT_ID if status is ReadinessEvaluationStatus.COMPLETED else None,
        failure_code=(
            ReadinessEvaluationFailureCode.LEASE_EXPIRED
            if status is ReadinessEvaluationStatus.ABANDONED
            else ReadinessEvaluationFailureCode.EVALUATION_FAILED if failed else None
        ),
        revision=1)
    fields.update(overrides)
    return ReadinessEvaluationRecord(**fields)


def test_enums_and_fixed_check_ids_are_exact() -> None:
    assert FIXED_READINESS_CHECK_IDS == (
        "identity", "security", "worker_continuity", "database_connectivity",
        "database_schema", "persistence_integrity", "required_capabilities",
        "qualification_freshness", "worker_health", "event_pipeline",
        "configuration_integrity",
    )
    assert tuple(OperationalReadinessStatus) == tuple(OperationalReadinessStatus[n] for n in
        ("READY_ELIGIBLE", "READY_WITH_WARNINGS", "NOT_READY"))
    assert tuple(ReadinessCheckStatus) == tuple(ReadinessCheckStatus[n] for n in ("PASS", "FAIL", "WARNING"))
    assert tuple(ReadinessEvaluationStatus) == tuple(ReadinessEvaluationStatus[n] for n in
        ("CLAIMED", "RUNNING", "COMPLETED", "FAILED", "ABANDONED"))
    assert tuple(ReadinessEvaluationFailureCode) == tuple(ReadinessEvaluationFailureCode[n] for n in
        ("LEASE_EXPIRED", "PERSISTENCE_FAILED", "EVALUATION_FAILED"))
    assert tuple(ReadinessFailureCode) == tuple(ReadinessFailureCode[n] for n in (
        "IDENTITY_INVALID", "SECURITY_INTEGRITY_FAILED", "WORKER_CONTINUITY_FAILED",
        "DATABASE_UNREACHABLE", "SCHEMA_INCOMPATIBLE", "PERSISTENCE_INTEGRITY_FAILED",
        "REQUIRED_CAPABILITY_NOT_QUALIFIED", "QUALIFICATION_EXPIRED",
        "WORKER_HEALTH_DEGRADED", "EVENT_PIPELINE_FAILED", "CONFIGURATION_INVALID",
        "CHECK_EXECUTION_FAILED"))


def test_check_fields_match_spec_and_status_controls_failure_code() -> None:
    assert tuple(ReadinessCheck.model_fields) == (
        "check_id", "status", "requirement", "evaluated_at", "failure_code", "evidence")
    for status in ReadinessCheckStatus:
        if status is ReadinessCheckStatus.PASS:
            assert readiness_check(status=status).failure_code is None
            with pytest.raises(ValidationError, match="failure_code"):
                readiness_check(status=status, failure_code=ReadinessFailureCode.IDENTITY_INVALID)
        else:
            requirement = RequirementLevel.REQUIRED if status is ReadinessCheckStatus.FAIL else RequirementLevel.OPTIONAL
            check_id = "identity" if requirement is RequirementLevel.REQUIRED else "optional_capability.runtime.node"
            assert readiness_check(check_id=check_id, status=status, requirement=requirement).failure_code
            with pytest.raises(ValidationError, match="failure_code"):
                readiness_check(check_id=check_id, status=status, requirement=requirement, failure_code=None)


def test_required_and_optional_checks_have_disjoint_status_shapes() -> None:
    with pytest.raises(ValidationError):
        readiness_check(requirement=RequirementLevel.REQUIRED, status=ReadinessCheckStatus.WARNING)
    with pytest.raises(ValidationError):
        readiness_check(check_id="optional_capability.runtime.node",
            requirement=RequirementLevel.OPTIONAL, status=ReadinessCheckStatus.FAIL)


def test_check_id_and_requirement_are_fixed_or_optional_capability() -> None:
    for check_id in FIXED_READINESS_CHECK_IDS:
        assert readiness_check(check_id=check_id).requirement is RequirementLevel.REQUIRED
    assert readiness_check(check_id="optional_capability.runtime.node",
        requirement=RequirementLevel.OPTIONAL).check_id.endswith("runtime.node")
    for invalid in ("unknown", "optional_capability.", "optional_capability.bad command"):
        with pytest.raises(ValidationError, match="check_id"):
            readiness_check(check_id=invalid, requirement=RequirementLevel.OPTIONAL)


def test_policy_exact_baseline_and_canonical_collections() -> None:
    policy = OperationalReadinessPolicy(policy_version="1",
        required_check_ids=tuple(reversed(FIXED_READINESS_CHECK_IDS)),
        accepted_health_states=(HealthState.WARNING, HealthState.HEALTHY),
        schema_compatibility_policy=SchemaCompatibilityPolicy.EXACT_REVISION,
        report_ttl_seconds=120, qualification_freshness_required=True,
        thresholds=(ThresholdEntry(key="z", value=2), ThresholdEntry(key="a", value=1)),
        compatible_profiles=(ProfileReference(profile_id="x13", profile_version="1"),),
        optional_capability_check_prefix="optional_capability.", require_audit_subscriber=False)
    assert policy.required_check_ids == tuple(sorted(FIXED_READINESS_CHECK_IDS))
    assert policy.accepted_health_states == (HealthState.HEALTHY, HealthState.WARNING)
    assert tuple(x.key for x in policy.thresholds) == ("a", "z")
    with pytest.raises(ValidationError):
        policy.model_copy(update={"report_ttl_seconds": 0}, deep=True).__class__(
            **{**policy.model_dump(), "report_ttl_seconds": 0})


@pytest.mark.parametrize("status", tuple(ReadinessEvaluationStatus))
def test_evaluation_lifecycle(status: ReadinessEvaluationStatus) -> None:
    item = evaluation(status=status)
    if status in {ReadinessEvaluationStatus.CLAIMED, ReadinessEvaluationStatus.RUNNING}:
        assert item.completed_at is item.report_id is item.failure_code is None
    elif status is ReadinessEvaluationStatus.COMPLETED:
        assert item.completed_at and item.report_id and item.failure_code is None
    else:
        assert item.completed_at and item.failure_code and item.report_id is None


def test_evaluation_rejects_invalid_shape_interval_and_revision() -> None:
    with pytest.raises(ValidationError): evaluation(status=ReadinessEvaluationStatus.COMPLETED, report_id=None)
    with pytest.raises(ValidationError): evaluation(status=ReadinessEvaluationStatus.FAILED, failure_code=None)
    with pytest.raises(ValidationError): evaluation(completed_at=NOW)
    with pytest.raises(ValidationError): evaluation(lease_expires_at=NOW)
    with pytest.raises(ValidationError): evaluation(revision=0)


def test_completed_evaluation_requires_a_live_lease() -> None:
    for completed_at in (NOW + timedelta(seconds=120), NOW + timedelta(seconds=121)):
        with pytest.raises(ValidationError, match="lease"):
            evaluation(
                status=ReadinessEvaluationStatus.COMPLETED,
                completed_at=completed_at,
            )
    assert evaluation(
        status=ReadinessEvaluationStatus.COMPLETED,
        completed_at=NOW + timedelta(seconds=119),
    ).report_id == REPORT_ID


def test_evaluation_failure_code_matches_terminal_status() -> None:
    for code in (
        ReadinessEvaluationFailureCode.PERSISTENCE_FAILED,
        ReadinessEvaluationFailureCode.EVALUATION_FAILED,
    ):
        assert evaluation(status=ReadinessEvaluationStatus.FAILED, failure_code=code)
        with pytest.raises(ValidationError, match="LEASE_EXPIRED"):
            evaluation(status=ReadinessEvaluationStatus.ABANDONED, failure_code=code)
    assert evaluation(
        status=ReadinessEvaluationStatus.ABANDONED,
        failure_code=ReadinessEvaluationFailureCode.LEASE_EXPIRED,
    )
    with pytest.raises(ValidationError, match="LEASE_EXPIRED"):
        evaluation(
            status=ReadinessEvaluationStatus.FAILED,
            failure_code=ReadinessEvaluationFailureCode.LEASE_EXPIRED,
        )


def test_report_blockers_and_warnings_equal_check_projection() -> None:
    failed = readiness_check(check_id="database_schema", status=ReadinessCheckStatus.FAIL)
    checks = tuple(failed if x.check_id == failed.check_id else x for x in baseline_checks())
    with pytest.raises(ValidationError, match="blockers"):
        report(checks=checks, blockers=(), overall_status=OperationalReadinessStatus.NOT_READY)
    optional = readiness_check(check_id="optional_capability.runtime.node",
        requirement=RequirementLevel.OPTIONAL, status=ReadinessCheckStatus.WARNING)
    with pytest.raises(ValidationError, match="warnings"):
        report(checks=baseline_checks() + (optional,), warnings=(),
            overall_status=OperationalReadinessStatus.READY_WITH_WARNINGS)


def test_report_derives_status_and_canonical_order() -> None:
    assert report().overall_status is OperationalReadinessStatus.READY_ELIGIBLE
    optional = readiness_check(check_id="optional_capability.runtime.node",
        requirement=RequirementLevel.OPTIONAL, status=ReadinessCheckStatus.WARNING)
    warned = report(checks=(optional,) + baseline_checks(),
        warnings=(optional.check_id,), overall_status=OperationalReadinessStatus.READY_WITH_WARNINGS)
    assert warned.checks == tuple(sorted(warned.checks, key=lambda x: x.check_id))
    failed = readiness_check(check_id="identity", status=ReadinessCheckStatus.FAIL)
    checks = tuple(failed if x.check_id == "identity" else x for x in baseline_checks())
    assert report(checks=checks, blockers=("identity",),
        overall_status=OperationalReadinessStatus.NOT_READY).blockers == ("identity",)
    with pytest.raises(ValidationError, match="overall_status"):
        report(overall_status=OperationalReadinessStatus.NOT_READY)


def test_report_requires_all_fixed_checks_unique_and_valid_utc_ttl() -> None:
    with pytest.raises(ValidationError, match="fixed"):
        report(checks=baseline_checks()[:-1])
    with pytest.raises(ValidationError, match="duplicate"):
        report(checks=baseline_checks() + (readiness_check(),))
    with pytest.raises(ValidationError): report(valid_until=NOW + timedelta(seconds=1))
    with pytest.raises(ValidationError): report(evaluation_started_at=NOW + timedelta(seconds=2))
    with pytest.raises(ValidationError, match="timezone-aware"):
        report(evaluation_started_at=NOW.replace(tzinfo=None))
