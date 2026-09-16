from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from pydantic import ValidationError

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.capabilities import CapabilityFailureCode
from orchestrator.operational.contracts.common import (
    EvidenceEntry,
    ProviderConstraint,
    ThresholdEntry,
)
from orchestrator.operational.contracts.qualification import (
    OptionalFailureEffect,
    ProbeDefinition,
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
    ProbeSafetyClass,
    ProbeType,
    QualificationProfile,
    QualificationRun,
    QualificationRunStatus,
)


UTC_NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000101")
RUN_ID = UUID("00000000-0000-0000-0000-000000000301")
RESULT_A = UUID("00000000-0000-0000-0000-000000000401")
RESULT_B = UUID("00000000-0000-0000-0000-000000000402")
DIGEST = "sha256:" + "a" * 64


def evidence(*, key: str = "runtime.version") -> EvidenceEntry:
    return EvidenceEntry(
        source="qualification",
        key=key,
        normalized_value="3.14.6",
        output_digest=DIGEST,
        diagnostic_excerpt="sanitized diagnostic",
        observed_at=UTC_NOW,
        provenance=(ProvenanceEntry(key="method", value="probe"),),
    )


def qualification_profile(**overrides: object) -> QualificationProfile:
    fields: dict[str, object] = {
        "capability_id": "runtime.python",
        "profile_version": "1",
        "required_probe_ids": ("runtime.python.version", "runtime.python.presence"),
        "optional_probe_ids": ("runtime.python.smoke",),
        "ttl_seconds": 86400,
        "dependency_requirements": (),
        "operational_thresholds": (ThresholdEntry(key="major", value=3),),
        "provider_constraints": (ProviderConstraint(key="kind", value="executable"),),
        "optional_failure_effect": OptionalFailureEffect.DEGRADE,
    }
    fields.update(overrides)
    return QualificationProfile(**fields)


def probe_definition(**overrides: object) -> ProbeDefinition:
    fields: dict[str, object] = {
        "probe_id": "runtime.python.presence",
        "capability_id": "runtime.python",
        "probe_type": ProbeType.PRESENCE,
        "safety_class": ProbeSafetyClass.SAFE_READ_ONLY,
        "command_id": "python.presence",
        "timeout_seconds": 5,
        "max_output_bytes": 4096,
        "working_directory_policy": "orchestrator_data",
        "environment_policy": "minimal_allowlist",
    }
    fields.update(overrides)
    return ProbeDefinition(**fields)


def qualification_run(
    *,
    status: QualificationRunStatus = QualificationRunStatus.RUNNING,
    **overrides: object,
) -> QualificationRun:
    terminal = status in {
        QualificationRunStatus.COMPLETED,
        QualificationRunStatus.FAILED,
        QualificationRunStatus.ABANDONED,
    }
    failed = status in {
        QualificationRunStatus.FAILED,
        QualificationRunStatus.ABANDONED,
    }
    fields: dict[str, object] = {
        "qualification_run_id": RUN_ID,
        "capability_id": "runtime.python",
        "worker_id": WORKER_ID,
        "provider_reference": DIGEST,
        "profile_version": "1",
        "status": status,
        "started_at": UTC_NOW,
        "completed_at": UTC_NOW + timedelta(seconds=2) if terminal else None,
        "lease_expires_at": UTC_NOW + timedelta(seconds=120),
        "probe_result_ids": (RESULT_B, RESULT_A),
        "failure_code": CapabilityFailureCode.QUALIFICATION_FAILED if failed else None,
        "revision": 1,
    }
    fields.update(overrides)
    return QualificationRun(**fields)


def probe_result(
    *,
    outcome: ProbeOutcome = ProbeOutcome.PASS,
    failure_code: ProbeFailureCode | None = None,
    **overrides: object,
) -> ProbeResult:
    fields: dict[str, object] = {
        "probe_result_id": RESULT_A,
        "probe_id": "runtime.python.version",
        "capability_id": "runtime.python",
        "worker_id": WORKER_ID,
        "provider_reference": DIGEST,
        "started_at": UTC_NOW,
        "completed_at": UTC_NOW + timedelta(seconds=1),
        "outcome": outcome,
        "normalized_value": "3.14.6",
        "failure_code": failure_code,
        "evidence": (evidence(),),
    }
    fields.update(overrides)
    return ProbeResult(**fields)


def test_qualification_enums_have_exact_values() -> None:
    assert tuple(QualificationRunStatus) == tuple(QualificationRunStatus[name] for name in (
        "CLAIMED", "RUNNING", "COMPLETED", "FAILED", "ABANDONED"
    ))
    assert tuple(ProbeType) == tuple(ProbeType[name] for name in (
        "PRESENCE", "VERSION", "READ_ONLY_OPERATION", "RESOURCE_CHECK",
        "DEPENDENCY_CHECK", "EPHEMERAL_SELF_CLEANING_PROBE",
        "TRANSACTION_ROLLBACK_PROBE",
    ))
    assert tuple(ProbeSafetyClass) == tuple(ProbeSafetyClass[name] for name in (
        "SAFE_READ_ONLY", "LOCAL_OBSERVATION", "EXTERNAL_READ_ONLY",
        "SANDBOXED_LOCAL_MUTATION", "TRANSACTION_ROLLBACK_PROBE",
    ))
    assert tuple(OptionalFailureEffect) == (
        OptionalFailureEffect.IGNORE,
        OptionalFailureEffect.DEGRADE,
    )
    assert tuple(ProbeOutcome) == tuple(ProbeOutcome[name] for name in (
        "PASS", "FAIL", "UNSUPPORTED", "TIMEOUT", "ERROR"
    ))
    assert tuple(ProbeFailureCode) == tuple(ProbeFailureCode[name] for name in (
        "EXECUTABLE_NOT_FOUND", "VERSION_UNAVAILABLE", "DEPENDENCY_MISSING",
        "TIMEOUT", "OUTPUT_LIMIT_EXCEEDED", "UNSUPPORTED_PLATFORM",
        "PERMISSION_DENIED", "INVALID_OUTPUT", "PROBE_EXECUTION_FAILED",
        "RESOURCE_INSUFFICIENT",
    ))


def test_contract_fields_match_the_spec() -> None:
    assert tuple(QualificationRun.model_fields) == (
        "qualification_run_id", "capability_id", "worker_id", "provider_reference",
        "profile_version", "status", "started_at", "completed_at",
        "lease_expires_at", "probe_result_ids", "failure_code", "revision",
    )
    assert tuple(QualificationProfile.model_fields) == (
        "capability_id", "profile_version", "required_probe_ids", "optional_probe_ids",
        "ttl_seconds", "dependency_requirements", "operational_thresholds",
        "provider_constraints", "optional_failure_effect",
    )
    assert tuple(ProbeDefinition.model_fields) == (
        "probe_id", "capability_id", "probe_type", "safety_class", "command_id",
        "timeout_seconds", "max_output_bytes", "working_directory_policy",
        "environment_policy",
    )
    assert tuple(ProbeResult.model_fields) == (
        "probe_result_id", "probe_id", "capability_id", "worker_id",
        "provider_reference", "started_at", "completed_at", "outcome",
        "normalized_value", "failure_code", "evidence",
    )


def test_profile_is_canonical_and_probe_sets_are_disjoint() -> None:
    profile = qualification_profile()
    assert profile.required_probe_ids == (
        "runtime.python.presence",
        "runtime.python.version",
    )
    with pytest.raises(ValidationError, match="duplicate"):
        qualification_profile(required_probe_ids=("presence", "presence"))
    with pytest.raises(ValidationError, match="overlap"):
        qualification_profile(
            required_probe_ids=("presence",),
            optional_probe_ids=("presence",),
        )


def test_profile_rejects_duplicate_policy_keys_and_orders_entries() -> None:
    profile = qualification_profile(
        operational_thresholds=(
            ThresholdEntry(key="z", value=2),
            ThresholdEntry(key="a", value=1),
        ),
        provider_constraints=(
            ProviderConstraint(key="z", value="second"),
            ProviderConstraint(key="a", value="first"),
        ),
    )
    assert tuple(entry.key for entry in profile.operational_thresholds) == ("a", "z")
    assert tuple(entry.key for entry in profile.provider_constraints) == ("a", "z")
    with pytest.raises(ValidationError, match="duplicate"):
        qualification_profile(
            operational_thresholds=(
                ThresholdEntry(key="minimum", value=1),
                ThresholdEntry(key="minimum", value=2),
            ),
        )
    with pytest.raises(ValidationError, match="duplicate"):
        qualification_profile(
            provider_constraints=(
                ProviderConstraint(key="kind", value="executable"),
                ProviderConstraint(key="kind", value="api"),
            ),
        )


@pytest.mark.parametrize("field", ("ttl_seconds",))
@pytest.mark.parametrize("value", (0, -1))
def test_profile_positive_integer_limits(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        qualification_profile(**{field: value})


@pytest.mark.parametrize("field", ("timeout_seconds", "max_output_bytes"))
@pytest.mark.parametrize("value", (0, -1))
def test_probe_definition_positive_integer_limits(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        probe_definition(**{field: value})


@pytest.mark.parametrize(
    ("probe_type", "safety_class"),
    (
        (ProbeType.EPHEMERAL_SELF_CLEANING_PROBE, ProbeSafetyClass.SANDBOXED_LOCAL_MUTATION),
        (ProbeType.TRANSACTION_ROLLBACK_PROBE, ProbeSafetyClass.TRANSACTION_ROLLBACK_PROBE),
    ),
)
def test_controlled_mutation_requires_matching_safety_class(
    probe_type: ProbeType,
    safety_class: ProbeSafetyClass,
) -> None:
    assert probe_definition(probe_type=probe_type, safety_class=safety_class)
    with pytest.raises(ValidationError, match="safety"):
        probe_definition(probe_type=probe_type, safety_class=ProbeSafetyClass.SAFE_READ_ONLY)
    with pytest.raises(ValidationError, match="safety"):
        probe_definition(probe_type=ProbeType.PRESENCE, safety_class=safety_class)


def test_probe_definition_is_declarative_and_output_limit_is_bytes() -> None:
    definition = probe_definition()
    assert definition.command_id == "python.presence"
    assert definition.max_output_bytes == 4096
    assert "command" not in ProbeDefinition.model_fields
    assert "callable" not in ProbeDefinition.model_fields


@pytest.mark.parametrize(
    "command_id",
    (
        "powershell -Command Remove-Item",
        "python;remove",
        "../python",
        "python$(invoke)",
        "Python.Presence",
    ),
)
def test_command_id_is_an_opaque_allowlist_identifier(command_id: str) -> None:
    with pytest.raises(ValidationError):
        probe_definition(command_id=command_id)


@pytest.mark.parametrize("status", tuple(QualificationRunStatus))
def test_run_lifecycle_shape(status: QualificationRunStatus) -> None:
    run = qualification_run(status=status)
    terminal = status in {
        QualificationRunStatus.COMPLETED,
        QualificationRunStatus.FAILED,
        QualificationRunStatus.ABANDONED,
    }
    assert (run.completed_at is not None) is terminal
    assert (run.failure_code is not None) is (
        status in {QualificationRunStatus.FAILED, QualificationRunStatus.ABANDONED}
    )


def test_terminal_run_requires_completion_and_active_run_rejects_it() -> None:
    with pytest.raises(ValidationError, match="completed_at"):
        qualification_run(status=QualificationRunStatus.COMPLETED, completed_at=None)
    with pytest.raises(ValidationError, match="completed_at"):
        qualification_run(status=QualificationRunStatus.RUNNING, completed_at=UTC_NOW)


def test_run_failure_code_matches_lifecycle_state() -> None:
    with pytest.raises(ValidationError, match="failure_code"):
        qualification_run(status=QualificationRunStatus.FAILED, failure_code=None)
    with pytest.raises(ValidationError, match="failure_code"):
        qualification_run(
            status=QualificationRunStatus.COMPLETED,
            failure_code=CapabilityFailureCode.QUALIFICATION_FAILED,
        )


@pytest.mark.parametrize(
    "failure_code",
    tuple(
        code
        for code in CapabilityFailureCode
        if code is not CapabilityFailureCode.QUALIFICATION_FAILED
    ),
)
def test_failed_or_abandoned_run_uses_qualification_failure_code(
    failure_code: CapabilityFailureCode,
) -> None:
    for status in (QualificationRunStatus.FAILED, QualificationRunStatus.ABANDONED):
        with pytest.raises(ValidationError, match="QUALIFICATION_FAILED"):
            qualification_run(status=status, failure_code=failure_code)


@pytest.mark.parametrize("revision", (0, -1))
def test_run_revision_must_be_positive(revision: int) -> None:
    with pytest.raises(ValidationError):
        qualification_run(revision=revision)


def test_run_requires_utc_ordered_interval_and_positive_lease() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        qualification_run(started_at=UTC_NOW.replace(tzinfo=None))
    with pytest.raises(ValidationError, match="completed_at"):
        qualification_run(
            status=QualificationRunStatus.COMPLETED,
            completed_at=UTC_NOW - timedelta(seconds=1),
        )
    with pytest.raises(ValidationError, match="lease_expires_at"):
        qualification_run(lease_expires_at=UTC_NOW)


def test_run_probe_result_ids_are_canonical() -> None:
    run = qualification_run(probe_result_ids=(RESULT_B, RESULT_A, RESULT_A))
    assert run.probe_result_ids == (RESULT_A, RESULT_B)


@pytest.mark.parametrize("outcome", tuple(ProbeOutcome))
def test_probe_result_outcome_controls_failure_code(outcome: ProbeOutcome) -> None:
    failure_code = None if outcome is ProbeOutcome.PASS else ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert probe_result(outcome=outcome, failure_code=failure_code).outcome is outcome
    invalid_code = ProbeFailureCode.TIMEOUT if outcome is ProbeOutcome.PASS else None
    with pytest.raises(ValidationError, match="failure_code"):
        probe_result(outcome=outcome, failure_code=invalid_code)


def test_probe_result_requires_utc_ordered_interval() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        probe_result(started_at=UTC_NOW.replace(tzinfo=None))
    with pytest.raises(ValidationError, match="completed_at"):
        probe_result(completed_at=UTC_NOW - timedelta(seconds=1))


def test_probe_result_rejects_non_finite_values_and_canonicalizes_evidence() -> None:
    with pytest.raises(ValidationError, match="finite"):
        probe_result(normalized_value=float("nan"))
    first = evidence(key="z")
    second = evidence(key="a")
    result = probe_result(evidence=(first, second, first))
    assert len(result.evidence) == 2
    assert {item.key for item in result.evidence} == {"a", "z"}


def test_diagnostics_remain_sanitized_evidence_not_raw_output() -> None:
    result = probe_result()
    assert result.evidence[0].diagnostic_excerpt == "sanitized diagnostic"
    assert "diagnostic_excerpt" not in ProbeResult.model_fields
    assert "stdout" not in ProbeResult.model_fields
    assert "stderr" not in ProbeResult.model_fields
