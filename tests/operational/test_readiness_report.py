from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from importlib import import_module
from uuid import UUID

import pytest

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.common import EvidenceEntry, RequirementLevel
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    OperationalReadinessStatus,
    ReadinessCheck,
    ReadinessCheckStatus,
    ReadinessFailureCode,
)
from orchestrator.operational.profiles import create_initial_profile_catalog
from orchestrator.operational.readiness_policy import INITIAL_READINESS_POLICY

NOW = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
REPORT_ID = UUID("00000000-0000-0000-0000-000000000401")
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000402")
WORKER_ID = UUID("00000000-0000-0000-0000-000000000403")


def report_module():
    return import_module("orchestrator.operational.readiness_report")


def evidence(key: str) -> EvidenceEntry:
    return EvidenceEntry(
        source="readiness-test",
        key=key,
        normalized_value=key,
        output_digest=None,
        diagnostic_excerpt=None,
        observed_at=NOW,
        provenance=(ProvenanceEntry(key="source", value="test"),),
    )


def check(check_id: str, status=ReadinessCheckStatus.PASS, requirement=RequirementLevel.REQUIRED):
    return ReadinessCheck(
        check_id=check_id,
        status=status,
        requirement=requirement,
        evaluated_at=NOW,
        failure_code=None if status is ReadinessCheckStatus.PASS else ReadinessFailureCode.CHECK_EXECUTION_FAILED,
        evidence=(),
    )


def inputs(checks=None, evidences=None):
    current_profile = create_initial_profile_catalog().operational_profiles[0]
    if checks is None:
        checks = tuple(check(check_id) for check_id in reversed(FIXED_READINESS_CHECK_IDS))
    return report_module().ReadinessReportInputs(
        report_id=REPORT_ID,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        started_at=NOW,
        completed_at=NOW + timedelta(seconds=3),
        profile=current_profile,
        policy=INITIAL_READINESS_POLICY,
        checks=tuple(checks),
        evidence=tuple(evidences or ()),
    )


def test_report_assembly_canonicalizes_checks_and_projects_blockers_warnings() -> None:
    checks = [check(check_id) for check_id in reversed(FIXED_READINESS_CHECK_IDS)
              if check_id != "security"]
    checks.extend((check("optional_capability.container.docker", ReadinessCheckStatus.WARNING,
                         RequirementLevel.OPTIONAL), check("security", ReadinessCheckStatus.FAIL)))
    report = report_module().assemble_report(inputs(checks))
    assert tuple(item.check_id for item in report.checks) == tuple(sorted(item.check_id for item in checks))
    assert report.blockers == ("security",)
    assert report.warnings == ("optional_capability.container.docker",)
    assert report.overall_status is OperationalReadinessStatus.NOT_READY


def test_optional_warning_alone_yields_ready_with_warnings_not_a_blocker() -> None:
    checks = [check(check_id) for check_id in FIXED_READINESS_CHECK_IDS]
    checks.append(check("optional_capability.container.docker", ReadinessCheckStatus.WARNING,
                        RequirementLevel.OPTIONAL))
    report = report_module().assemble_report(inputs(checks))
    assert report.overall_status is OperationalReadinessStatus.READY_WITH_WARNINGS
    assert report.blockers == ()
    assert report.warnings == ("optional_capability.container.docker",)


def test_report_without_warnings_or_blockers_is_ready_eligible() -> None:
    report = report_module().assemble_report(inputs())
    assert report.overall_status is OperationalReadinessStatus.READY_ELIGIBLE
    assert report.blockers == report.warnings == ()


def test_report_preserves_identity_profile_and_policy_versions_and_applies_ttl() -> None:
    report = report_module().assemble_report(inputs())
    assert report.report_id == REPORT_ID
    assert report.system_identity_id == SYSTEM_ID
    assert report.worker_id == WORKER_ID
    assert report.policy_version == INITIAL_READINESS_POLICY.policy_version
    assert report.operational_profile_id == "worker.windows.local"
    assert report.operational_profile_version == "1"
    assert report.valid_until == report.evaluation_completed_at + timedelta(
        seconds=INITIAL_READINESS_POLICY.report_ttl_seconds,
    )


def test_report_evidence_is_canonical_and_deduplicated() -> None:
    first, second = evidence("z"), evidence("a")
    report = report_module().assemble_report(inputs(evidences=(first, second, first)))
    assert tuple(item.key for item in report.evidence) == ("a", "z")


def test_report_inputs_are_immutable_and_slotted() -> None:
    report_inputs = inputs()
    assert not hasattr(report_inputs, "__dict__")
    with pytest.raises((FrozenInstanceError, AttributeError)):
        report_inputs.report_id = WORKER_ID
