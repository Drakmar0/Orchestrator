"""Round-trip and dependency-boundary tests for Task 9 operational mappers."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import JSON, CheckConstraint, DateTime, Uuid
from sqlalchemy.sql.sqltypes import Enum as SAEnum

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.contracts.system import SystemState
from orchestrator.infrastructure.operational.postgresql.mappers import (
    CapabilityAssessmentMapper,
    CapabilityRecordMapper,
    OperationalAuditMapper,
    OperationalReadinessReportMapper,
    ProbeResultMapper,
    QualificationRunMapper,
    ReadinessCheckMapper,
    ReadinessEvaluationRecordMapper,
    ReadyGateDecisionMapper,
    ReadyTransitionRecordMapper,
)
from orchestrator.infrastructure.operational.postgresql.models import (
    Base,
    CapabilityRecordRow,
)
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import EvidenceEntry, RequirementLevel
from orchestrator.operational.contracts.qualification import (
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
    QualificationRun,
    QualificationRunStatus,
)
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    OperationalReadinessReport,
    OperationalReadinessStatus,
    ReadinessCheck,
    ReadinessCheckStatus,
    ReadinessEvaluationFailureCode,
    ReadinessEvaluationRecord,
    ReadinessEvaluationStatus,
    ReadinessFailureCode,
)
from orchestrator.operational.contracts.ready_gate import (
    GateDenialCode,
    ReadyGateDecision,
    ReadyGateOutcome,
    ReadyTransitionFailureCode,
    ReadyTransitionRecord,
    ReadyTransitionStatus,
)

NOW = datetime(2026, 9, 15, 12, 0, 0, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000901")
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000902")
RUN_ID = UUID("00000000-0000-0000-0000-000000000903")
EVALUATION_ID = UUID("00000000-0000-0000-0000-000000000904")
REPORT_ID = UUID("00000000-0000-0000-0000-000000000905")
DECISION_ID = UUID("00000000-0000-0000-0000-000000000906")
TRANSITION_ID = UUID("00000000-0000-0000-0000-000000000907")
ASSESSMENT_ID = UUID("00000000-0000-0000-0000-000000000908")
PROBE_RESULT_ID_A = UUID("00000000-0000-0000-0000-000000000909")
PROBE_RESULT_ID_B = UUID("00000000-0000-0000-0000-000000000910")
AUDIT_ID = UUID("00000000-0000-0000-0000-000000000911")
CORRELATION_ID = UUID("00000000-0000-0000-0000-000000000912")
CAUSATION_ID = UUID("00000000-0000-0000-0000-000000000913")
CAPABILITY_ID = "runtime.python"
PROVIDER = "sha256:" + "a" * 64
FINGERPRINT = "sha256:" + "b" * 64
DIGEST = "sha256:" + "c" * 64

# Insertion order is deliberately non-canonical: contract validators reorder
# provenance (canonical JSON) and evidence (canonical JSON) on construction.
PROVENANCE_Z = ProvenanceEntry(key="zeta", value=1)
PROVENANCE_A = ProvenanceEntry(key="alpha", value="two")


def evidence(
    source: str,
    key: str,
    normalized_value: object,
    *,
    excerpt: str | None = None,
) -> EvidenceEntry:
    return EvidenceEntry(
        source=source,
        key=key,
        normalized_value=normalized_value,  # type: ignore[arg-type]
        output_digest=DIGEST,
        diagnostic_excerpt=excerpt,
        observed_at=NOW,
        provenance=(PROVENANCE_Z, PROVENANCE_A),
    )


EVIDENCE_Z = evidence("zulu", "k", 1)
EVIDENCE_M = evidence("mike", "k", None, excerpt="sanitized")
EVIDENCE_A = evidence("alpha", "k", "v")

def observed_record() -> CapabilityRecord:
    return CapabilityRecord(
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        status=CapabilityRecordStatus.OBSERVED,
        provider_reference=PROVIDER,
        provider_fingerprint=FINGERPRINT,
        observed_at=NOW,
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=None,
        worker_fingerprint=FINGERPRINT,
        evidence=(EVIDENCE_Z, EVIDENCE_M, EVIDENCE_A),
        failure_code=None,
        revision=1,
        provenance=(PROVENANCE_Z, PROVENANCE_A),
    )


def unavailable_record() -> CapabilityRecord:
    return CapabilityRecord(
        capability_id="storage.local",
        worker_id=WORKER_ID,
        status=CapabilityRecordStatus.UNAVAILABLE,
        provider_reference="runtime:storage.local:unavailable",
        provider_fingerprint=None,
        observed_at=NOW,
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=None,
        worker_fingerprint=FINGERPRINT,
        evidence=(),
        failure_code=CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
        revision=3,
        provenance=(PROVENANCE_A,),
    )


def assessment() -> CapabilityAssessment:
    return CapabilityAssessment(
        assessment_id=ASSESSMENT_ID,
        qualification_run_id=RUN_ID,
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER,
        profile_version="1",
        previous_status=CapabilityRecordStatus.OBSERVED,
        resulting_status=CapabilityRecordStatus.QUALIFIED,
        assessed_at=NOW,
        valid_until=NOW + timedelta(seconds=86400),
        probe_result_ids=(PROBE_RESULT_ID_B, PROBE_RESULT_ID_A),
        failure_code=None,
        evidence=(EVIDENCE_Z, EVIDENCE_A),
        provenance=(PROVENANCE_Z, PROVENANCE_A),
    )


def claimed_run() -> QualificationRun:
    return QualificationRun(
        qualification_run_id=RUN_ID,
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER,
        profile_version="1",
        status=QualificationRunStatus.CLAIMED,
        started_at=NOW,
        completed_at=None,
        lease_expires_at=NOW + timedelta(seconds=120),
        probe_result_ids=(),
        failure_code=None,
        revision=1,
    )


def failed_run() -> QualificationRun:
    return QualificationRun(
        qualification_run_id=RUN_ID,
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER,
        profile_version="1",
        status=QualificationRunStatus.FAILED,
        started_at=NOW,
        completed_at=NOW + timedelta(seconds=30),
        lease_expires_at=NOW + timedelta(seconds=120),
        probe_result_ids=(PROBE_RESULT_ID_A,),
        failure_code=CapabilityFailureCode.QUALIFICATION_FAILED,
        revision=2,
    )

def pass_result() -> ProbeResult:
    return ProbeResult(
        probe_result_id=PROBE_RESULT_ID_A,
        probe_id="runtime.python.version",
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER,
        started_at=NOW,
        completed_at=NOW + timedelta(seconds=2),
        outcome=ProbeOutcome.PASS,
        normalized_value="3.14.0",
        failure_code=None,
        evidence=(EVIDENCE_Z, EVIDENCE_A),
    )


def timeout_result() -> ProbeResult:
    return ProbeResult(
        probe_result_id=PROBE_RESULT_ID_B,
        probe_id="runtime.python.version",
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER,
        started_at=NOW,
        completed_at=NOW + timedelta(seconds=5),
        outcome=ProbeOutcome.TIMEOUT,
        normalized_value=None,
        failure_code=ProbeFailureCode.TIMEOUT,
        evidence=(),
    )


def running_evaluation() -> ReadinessEvaluationRecord:
    return ReadinessEvaluationRecord(
        readiness_run_id=EVALUATION_ID,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        operational_profile_id="local.default",
        operational_profile_version="1",
        status=ReadinessEvaluationStatus.RUNNING,
        started_at=NOW,
        completed_at=None,
        lease_expires_at=NOW + timedelta(seconds=120),
        report_id=None,
        failure_code=None,
        revision=1,
    )


def completed_evaluation() -> ReadinessEvaluationRecord:
    return ReadinessEvaluationRecord(
        readiness_run_id=EVALUATION_ID,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        operational_profile_id="local.default",
        operational_profile_version="1",
        status=ReadinessEvaluationStatus.COMPLETED,
        started_at=NOW,
        completed_at=NOW + timedelta(seconds=1),
        lease_expires_at=NOW + timedelta(seconds=120),
        report_id=REPORT_ID,
        failure_code=None,
        revision=2,
    )


def readiness_check(
    check_id: str,
    status: ReadinessCheckStatus = ReadinessCheckStatus.PASS,
    requirement: RequirementLevel = RequirementLevel.REQUIRED,
) -> ReadinessCheck:
    return ReadinessCheck(
        check_id=check_id,
        status=status,
        requirement=requirement,
        evaluated_at=NOW,
        failure_code=(
            None
            if status is ReadinessCheckStatus.PASS
            else ReadinessFailureCode.CHECK_EXECUTION_FAILED
        ),
        evidence=(EVIDENCE_Z, EVIDENCE_A),
    )


def baseline_checks() -> tuple[ReadinessCheck, ...]:
    return tuple(
        readiness_check(check_id) for check_id in reversed(FIXED_READINESS_CHECK_IDS)
    )


def ready_report() -> OperationalReadinessReport:
    return OperationalReadinessReport(
        report_id=REPORT_ID,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        evaluation_started_at=NOW,
        evaluation_completed_at=NOW + timedelta(seconds=1),
        policy_version="1",
        operational_profile_id="local.default",
        operational_profile_version="1",
        overall_status=OperationalReadinessStatus.READY_ELIGIBLE,
        valid_until=NOW + timedelta(seconds=121),
        checks=baseline_checks(),
        blockers=(),
        warnings=(),
        evidence=(EVIDENCE_Z, EVIDENCE_A),
    )


def warnings_report() -> OperationalReadinessReport:
    optional_warning = readiness_check(
        "optional_capability.runtime.node",
        ReadinessCheckStatus.WARNING,
        RequirementLevel.OPTIONAL,
    )
    return OperationalReadinessReport(
        report_id=REPORT_ID,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        evaluation_started_at=NOW,
        evaluation_completed_at=NOW + timedelta(seconds=1),
        policy_version="1",
        operational_profile_id="local.default",
        operational_profile_version="1",
        overall_status=OperationalReadinessStatus.READY_WITH_WARNINGS,
        valid_until=NOW + timedelta(seconds=121),
        checks=baseline_checks() + (optional_warning,),
        blockers=(),
        warnings=("optional_capability.runtime.node",),
        evidence=(),
    )

def granted_decision() -> ReadyGateDecision:
    return ReadyGateDecision(
        decision_id=DECISION_ID,
        report_id=REPORT_ID,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        outcome=ReadyGateOutcome.GRANTED,
        decided_at=NOW,
        policy_version="1",
        operational_profile_id="local.default",
        operational_profile_version="1",
        reason_codes=(),
        evidence_reference=DIGEST,
        provenance=(PROVENANCE_Z, PROVENANCE_A),
    )


def denied_decision() -> ReadyGateDecision:
    return ReadyGateDecision(
        decision_id=DECISION_ID,
        report_id=REPORT_ID,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        outcome=ReadyGateOutcome.DENIED,
        decided_at=NOW + timedelta(seconds=1),
        policy_version="1",
        operational_profile_id="local.default",
        operational_profile_version="1",
        reason_codes=(
            GateDenialCode.INVALID_RUNTIME_STATE,
            GateDenialCode.REPORT_EXPIRED,
        ),
        evidence_reference=DIGEST,
        provenance=(PROVENANCE_A,),
    )


def pending_transition() -> ReadyTransitionRecord:
    return ReadyTransitionRecord(
        transition_id=TRANSITION_ID,
        decision_id=DECISION_ID,
        report_id=REPORT_ID,
        from_state=SystemState.INITIALIZING,
        to_state=SystemState.READY,
        status=ReadyTransitionStatus.PENDING,
        created_at=NOW,
        updated_at=NOW,
        failure_code=None,
        revision=1,
        provenance=(PROVENANCE_A,),
    )


def failed_transition() -> ReadyTransitionRecord:
    return ReadyTransitionRecord(
        transition_id=TRANSITION_ID,
        decision_id=DECISION_ID,
        report_id=REPORT_ID,
        from_state=SystemState.INITIALIZING,
        to_state=SystemState.READY,
        status=ReadyTransitionStatus.FAILED,
        created_at=NOW,
        updated_at=NOW + timedelta(seconds=1),
        failure_code=ReadyTransitionFailureCode.STATE_TRANSITION_FAILED,
        revision=3,
        provenance=(PROVENANCE_A,),
    )


def abandoned_transition() -> ReadyTransitionRecord:
    return ReadyTransitionRecord(
        transition_id=TRANSITION_ID,
        decision_id=DECISION_ID,
        report_id=REPORT_ID,
        from_state=SystemState.INITIALIZING,
        to_state=SystemState.READY,
        status=ReadyTransitionStatus.ABANDONED,
        created_at=NOW,
        updated_at=NOW + timedelta(seconds=1),
        failure_code=ReadyTransitionFailureCode.PENDING_FROM_PREVIOUS_BOOT,
        revision=2,
        provenance=(PROVENANCE_A,),
    )


def gate_granted_audit() -> OperationalAuditRecord:
    return OperationalAuditRecord(
        audit_id=AUDIT_ID,
        event_type=OperationalAuditEventType.READY_GATE_GRANTED,
        code=OperationalAuditCode.GATE_GRANTED,
        occurred_at=NOW,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        report_id=REPORT_ID,
        decision_id=DECISION_ID,
        transition_id=TRANSITION_ID,
        capability_id=None,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
        evidence_reference=DIGEST,
        provenance=(PROVENANCE_A,),
    )


def revocation_audit() -> OperationalAuditRecord:
    return OperationalAuditRecord(
        audit_id=AUDIT_ID,
        event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
        code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED,
        occurred_at=NOW,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        report_id=None,
        decision_id=None,
        transition_id=None,
        capability_id=CAPABILITY_ID,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
        evidence_reference=None,
        provenance=(PROVENANCE_A, PROVENANCE_Z),
    )

ALL_OPERATIONAL_MAPPER_CASES = [
    pytest.param(observed_record(), CapabilityRecordMapper, id="capability_record"),
    pytest.param(assessment(), CapabilityAssessmentMapper, id="capability_assessment"),
    pytest.param(claimed_run(), QualificationRunMapper, id="qualification_run"),
    pytest.param(pass_result(), ProbeResultMapper, id="probe_result"),
    pytest.param(
        running_evaluation(),
        ReadinessEvaluationRecordMapper,
        id="readiness_evaluation",
    ),
    pytest.param(ready_report(), OperationalReadinessReportMapper, id="readiness_report"),
    pytest.param(granted_decision(), ReadyGateDecisionMapper, id="ready_gate_decision"),
    pytest.param(pending_transition(), ReadyTransitionRecordMapper, id="ready_transition"),
    pytest.param(gate_granted_audit(), OperationalAuditMapper, id="operational_audit"),
]

VARIANT_CASES = [
    pytest.param(unavailable_record(), CapabilityRecordMapper, id="unavailable_record"),
    pytest.param(failed_run(), QualificationRunMapper, id="failed_run"),
    pytest.param(timeout_result(), ProbeResultMapper, id="timeout_result"),
    pytest.param(
        completed_evaluation(),
        ReadinessEvaluationRecordMapper,
        id="completed_evaluation",
    ),
    pytest.param(warnings_report(), OperationalReadinessReportMapper, id="warnings_report"),
    pytest.param(denied_decision(), ReadyGateDecisionMapper, id="denied_decision"),
    pytest.param(failed_transition(), ReadyTransitionRecordMapper, id="failed_transition"),
    pytest.param(
        abandoned_transition(),
        ReadyTransitionRecordMapper,
        id="abandoned_transition",
    ),
    pytest.param(revocation_audit(), OperationalAuditMapper, id="revocation_audit"),
]

EXPECTED_ROW_TABLES = {
    "readiness_claim_locks",
    "capability_records",
    "capability_assessments",
    "qualification_runs",
    "probe_results",
    "readiness_evaluations",
    "readiness_reports",
    "readiness_checks",
    "ready_gate_decisions",
    "ready_transition_records",
    "operational_audit_records",
    "orchestrator_healthcheck.integrity_sentinels",
}


@pytest.mark.parametrize("contract, mapper", ALL_OPERATIONAL_MAPPER_CASES)
def test_mapper_round_trip_preserves_contract(contract, mapper) -> None:
    assert mapper.from_row(mapper.to_row(contract)) == contract


@pytest.mark.parametrize("contract, mapper", VARIANT_CASES)
def test_mapper_round_trip_preserves_variant_contracts(contract, mapper) -> None:
    assert mapper.from_row(mapper.to_row(contract)) == contract


def test_readiness_check_round_trip_preserves_report_linkage() -> None:
    check = baseline_checks()[0]
    row = ReadinessCheckMapper.to_row(check, report_id=REPORT_ID)
    assert row.report_id == REPORT_ID
    assert row.check_id == check.check_id
    assert ReadinessCheckMapper.from_row(row) == check


def test_report_bundle_round_trip_keeps_checks_linked() -> None:
    report = warnings_report()
    row, check_rows = OperationalReadinessReportMapper.to_row(report)
    assert len(check_rows) == len(report.checks)
    assert all(check_row.report_id == REPORT_ID for check_row in check_rows)
    assert OperationalReadinessReportMapper.from_row((row, check_rows)) == report

def test_canonical_tuple_order_survives_mapping() -> None:
    canonical_assessment = assessment()
    assert canonical_assessment.probe_result_ids == (PROBE_RESULT_ID_A, PROBE_RESULT_ID_B)
    assessment_row = CapabilityAssessmentMapper.to_row(canonical_assessment)
    assert assessment_row.probe_result_ids == [
        "00000000-0000-0000-0000-000000000909",
        "00000000-0000-0000-0000-000000000910",
    ]
    assert (
        CapabilityAssessmentMapper.from_row(assessment_row).probe_result_ids
        == canonical_assessment.probe_result_ids
    )

    denied = denied_decision()
    assert denied.reason_codes == (
        GateDenialCode.REPORT_EXPIRED,
        GateDenialCode.INVALID_RUNTIME_STATE,
    )
    decision_row = ReadyGateDecisionMapper.to_row(denied)
    assert decision_row.reason_codes == ["REPORT_EXPIRED", "INVALID_RUNTIME_STATE"]
    assert ReadyGateDecisionMapper.from_row(decision_row).reason_codes == denied.reason_codes

    report = warnings_report()
    row, check_rows = OperationalReadinessReportMapper.to_row(report)
    assert row.warnings == ["optional_capability.runtime.node"]
    derived = OperationalReadinessReportMapper.from_row((row, check_rows))
    assert derived.warnings == ("optional_capability.runtime.node",)


def test_evidence_and_provenance_survive_round_trip() -> None:
    record = observed_record()
    # Canonical evidence order compares canonical JSON, where the excerpted
    # entry sorts before non-excerpted entries.
    assert record.evidence == (EVIDENCE_M, EVIDENCE_A, EVIDENCE_Z)
    assert record.provenance == (PROVENANCE_A, PROVENANCE_Z)
    row = CapabilityRecordMapper.to_row(record)
    assert row.evidence == [entry.model_dump(mode="json") for entry in record.evidence]
    assert row.provenance == [entry.model_dump(mode="json") for entry in record.provenance]
    derived = CapabilityRecordMapper.from_row(row)
    assert derived.evidence == record.evidence
    assert derived.provenance == record.provenance


def test_uuid_fields_survive_round_trip() -> None:
    canonical_assessment = assessment()
    row = CapabilityAssessmentMapper.to_row(canonical_assessment)
    assert isinstance(row.assessment_id, UUID)
    assert row.assessment_id == ASSESSMENT_ID
    assert row.qualification_run_id == RUN_ID
    assert row.worker_id == WORKER_ID
    derived = CapabilityAssessmentMapper.from_row(row)
    assert derived.assessment_id == ASSESSMENT_ID
    assert derived.qualification_run_id == RUN_ID
    assert derived.worker_id == WORKER_ID


def test_utc_timestamps_survive_round_trip() -> None:
    run = claimed_run()
    row = QualificationRunMapper.to_row(run)
    assert row.started_at.tzinfo is not None
    assert row.started_at.utcoffset() == timedelta(0)
    assert row.lease_expires_at == NOW + timedelta(seconds=120)
    derived = QualificationRunMapper.from_row(row)
    assert derived.started_at == run.started_at
    assert derived.lease_expires_at == run.lease_expires_at


def test_revisions_survive_round_trip() -> None:
    revision_cases = [
        (observed_record(), CapabilityRecordMapper),
        (failed_run(), QualificationRunMapper),
        (running_evaluation(), ReadinessEvaluationRecordMapper),
        (pending_transition(), ReadyTransitionRecordMapper),
        (abandoned_transition(), ReadyTransitionRecordMapper),
    ]
    for contract, mapper in revision_cases:
        row = mapper.to_row(contract)
        assert row.revision == contract.revision
        assert row.revision >= 1
        assert mapper.from_row(row).revision == contract.revision


def test_optional_columns_round_trip_null_and_set_values() -> None:
    unavailable = unavailable_record()
    row = CapabilityRecordMapper.to_row(unavailable)
    assert row.provider_fingerprint is None
    assert row.qualified_at is None
    assert row.valid_until is None
    assert row.qualification_profile_version is None
    assert row.dependency_fingerprint is None
    assert CapabilityRecordMapper.from_row(row) == unavailable

    run_row = QualificationRunMapper.to_row(claimed_run())
    assert run_row.completed_at is None
    assert run_row.failure_code is None


def test_rows_are_mutable_while_contracts_stay_frozen() -> None:
    record = observed_record()
    row = CapabilityRecordMapper.to_row(record)
    assert isinstance(row, CapabilityRecordRow)
    assert not isinstance(row, CapabilityRecord)
    row.revision = 99
    assert CapabilityRecordMapper.from_row(row) != record
    with pytest.raises(ValidationError):
        record.revision = 99
    assert record.revision == 1
    assert CapabilityRecordMapper.from_row(CapabilityRecordMapper.to_row(record)) == record

def test_domain_does_not_import_sqlalchemy_psycopg_or_alembic() -> None:
    domain_root = (
        Path(__file__).resolve().parents[4] / "src" / "orchestrator" / "operational"
    )
    assert domain_root.is_dir()
    for path in sorted(domain_root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        lowered = source.lower()
        # Plan boundary: sqlalchemy and psycopg must not appear anywhere.
        assert "sqlalchemy" not in lowered, f"{path} must not reference sqlalchemy"
        assert "psycopg" not in lowered, f"{path} must not reference psycopg"
        # Alembic must never be imported; documentation prose (e.g. the
        # SchemaRevisionReader docstring) may name it without a dependency.
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported = [node.module or ""]
            else:
                continue
            for name in imported:
                root = name.split(".")[0].lower()
                assert root not in {"sqlalchemy", "psycopg", "alembic"}, (
                    f"{path} must not import {name}"
                )


def test_base_metadata_contains_exactly_the_operational_row_tables() -> None:
    assert set(Base.metadata.tables) == EXPECTED_ROW_TABLES


def test_capability_identity_uses_composite_primary_key() -> None:
    table = Base.metadata.tables["capability_records"]
    assert [column.name for column in table.primary_key.columns] == [
        "worker_id",
        "capability_id",
        "provider_reference",
    ]
    assert isinstance(table.columns["worker_id"].type, Uuid)
    for name in ("capability_id", "provider_reference"):
        assert isinstance(table.columns[name].type, SAEnum) is False


def test_readiness_checks_use_report_scoped_composite_key() -> None:
    table = Base.metadata.tables["readiness_checks"]
    assert [column.name for column in table.primary_key.columns] == ["report_id", "check_id"]
    assert table.columns["report_id"].foreign_keys
    targets = {key.target_fullname for key in table.columns["report_id"].foreign_keys}
    assert targets == {"readiness_reports.report_id"}


def test_all_timestamp_columns_are_timezone_aware() -> None:
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, DateTime):
                assert column.type.timezone is True, (
                    f"{table.name}.{column.name} must be TIMESTAMPTZ"
                )


def test_enum_columns_store_explicit_strings() -> None:
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, SAEnum):
                assert column.type.native_enum is False
    assert (
        Base.metadata.tables["capability_records"].columns["status"].type.enum_class
        is CapabilityRecordStatus
    )
    assert (
        Base.metadata.tables["operational_audit_records"]
        .columns["event_type"]
        .type.enum_class
        is OperationalAuditEventType
    )
    assert (
        Base.metadata.tables["ready_transition_records"].columns["status"].type.enum_class
        is ReadyTransitionStatus
    )


def test_json_columns_carry_only_canonical_scalar_arrays() -> None:
    expected_json_columns = {
        "capability_records": {"evidence", "provenance"},
        "capability_assessments": {"evidence", "provenance", "probe_result_ids"},
        "qualification_runs": {"probe_result_ids"},
        "probe_results": {"evidence", "normalized_value"},
        "readiness_evaluations": set(),
        "readiness_reports": {"evidence", "blockers", "warnings"},
        "readiness_checks": {"evidence"},
        "ready_gate_decisions": {"reason_codes", "provenance"},
        "ready_transition_records": {"provenance"},
        "operational_audit_records": {"provenance"},
    }
    for name, expected in expected_json_columns.items():
        table = Base.metadata.tables[name]
        json_columns = {
            column.name for column in table.columns if isinstance(column.type, JSON)
        }
        assert json_columns == expected, f"{name} JSON columns must be exactly {expected}"


def test_revision_columns_carry_non_negative_checks() -> None:
    for name in (
        "capability_records",
        "qualification_runs",
        "readiness_evaluations",
        "ready_transition_records",
    ):
        table = Base.metadata.tables[name]
        assert any(
            isinstance(constraint, CheckConstraint)
            and "revision >= 1" in str(constraint.sqltext)
            for constraint in table.constraints
        ), f"{name} must carry a revision >= 1 check"






