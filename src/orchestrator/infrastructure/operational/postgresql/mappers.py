"""Explicit contract-to-row mappers for the operational PostgreSQL authority.

Every mapper is hand-written and bidirectional (``to_row`` / ``from_row``);
no generic Pydantic serialization replaces them. ``from_row`` always returns
the immutable domain contract and ORM types never appear in mapper return
contracts. Tuple contracts are preserved in their canonical order; evidence
and provenance entries are encoded as canonical JSON arrays of scalar values.
"""

from __future__ import annotations

from uuid import UUID

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.infrastructure.operational.postgresql.models import (
    CapabilityAssessmentRow,
    CapabilityRecordRow,
    OperationalAuditRecordRow,
    OperationalReadinessReportRow,
    ProbeResultRow,
    QualificationRunRow,
    ReadinessCheckRow,
    ReadinessEvaluationRecordRow,
    ReadyGateDecisionRow,
    ReadyTransitionRecordRow,
)
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityRecord,
)
from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.contracts.qualification import (
    ProbeResult,
    QualificationRun,
)
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessReport,
    ReadinessCheck,
    ReadinessEvaluationRecord,
)
from orchestrator.operational.contracts.ready_gate import (
    GateDenialCode,
    ReadyGateDecision,
    ReadyTransitionRecord,
)


def _dump_evidence(entries: tuple[EvidenceEntry, ...]) -> list[dict[str, object]]:
    """Canonical scalar-JSON encoding of an evidence tuple, order preserved."""
    return [entry.model_dump(mode="json") for entry in entries]


def _load_evidence(rows: list[dict[str, object]]) -> tuple[EvidenceEntry, ...]:
    return tuple(EvidenceEntry.model_validate(entry) for entry in rows)


def _dump_provenance(entries: tuple[ProvenanceEntry, ...]) -> list[dict[str, object]]:
    return [entry.model_dump(mode="json") for entry in entries]


def _load_provenance(rows: list[dict[str, object]]) -> tuple[ProvenanceEntry, ...]:
    return tuple(ProvenanceEntry.model_validate(entry) for entry in rows)


def _dump_uuids(values: tuple[UUID, ...]) -> list[str]:
    return [str(value) for value in values]


def _load_uuids(values: list[str]) -> tuple[UUID, ...]:
    return tuple(UUID(value) for value in values)


def _dump_strings(values: tuple[str, ...]) -> list[str]:
    return list(values)


def _load_strings(values: list[str]) -> tuple[str, ...]:
    return tuple(values)


def _dump_str_enums(values: tuple[GateDenialCode, ...]) -> list[str]:
    return [value.value for value in values]


def _load_str_enums(
    enum_cls: type[GateDenialCode],
    values: list[str],
) -> tuple[GateDenialCode, ...]:
    return tuple(enum_cls(value) for value in values)

class CapabilityRecordMapper:
    """Maps ``CapabilityRecord`` to and from ``capability_records`` rows."""

    @staticmethod
    def to_row(contract: CapabilityRecord) -> CapabilityRecordRow:
        return CapabilityRecordRow(
            worker_id=contract.worker_id,
            capability_id=contract.capability_id,
            provider_reference=contract.provider_reference,
            status=contract.status,
            provider_fingerprint=contract.provider_fingerprint,
            observed_at=contract.observed_at,
            qualified_at=contract.qualified_at,
            valid_until=contract.valid_until,
            qualification_profile_version=contract.qualification_profile_version,
            dependency_fingerprint=contract.dependency_fingerprint,
            worker_fingerprint=contract.worker_fingerprint,
            evidence=_dump_evidence(contract.evidence),
            failure_code=contract.failure_code,
            revision=contract.revision,
            provenance=_dump_provenance(contract.provenance),
        )

    @staticmethod
    def from_row(row: CapabilityRecordRow) -> CapabilityRecord:
        return CapabilityRecord(
            worker_id=row.worker_id,
            capability_id=row.capability_id,
            status=row.status,
            provider_reference=row.provider_reference,
            provider_fingerprint=row.provider_fingerprint,
            observed_at=row.observed_at,
            qualified_at=row.qualified_at,
            valid_until=row.valid_until,
            qualification_profile_version=row.qualification_profile_version,
            dependency_fingerprint=row.dependency_fingerprint,
            worker_fingerprint=row.worker_fingerprint,
            evidence=_load_evidence(row.evidence),
            failure_code=row.failure_code,
            revision=row.revision,
            provenance=_load_provenance(row.provenance),
        )


class CapabilityAssessmentMapper:
    """Maps ``CapabilityAssessment`` to and from ``capability_assessments`` rows."""

    @staticmethod
    def to_row(contract: CapabilityAssessment) -> CapabilityAssessmentRow:
        return CapabilityAssessmentRow(
            assessment_id=contract.assessment_id,
            qualification_run_id=contract.qualification_run_id,
            capability_id=contract.capability_id,
            worker_id=contract.worker_id,
            provider_reference=contract.provider_reference,
            profile_version=contract.profile_version,
            previous_status=contract.previous_status,
            resulting_status=contract.resulting_status,
            assessed_at=contract.assessed_at,
            valid_until=contract.valid_until,
            probe_result_ids=_dump_uuids(contract.probe_result_ids),
            failure_code=contract.failure_code,
            evidence=_dump_evidence(contract.evidence),
            provenance=_dump_provenance(contract.provenance),
        )

    @staticmethod
    def from_row(row: CapabilityAssessmentRow) -> CapabilityAssessment:
        return CapabilityAssessment(
            assessment_id=row.assessment_id,
            qualification_run_id=row.qualification_run_id,
            capability_id=row.capability_id,
            worker_id=row.worker_id,
            provider_reference=row.provider_reference,
            profile_version=row.profile_version,
            previous_status=row.previous_status,
            resulting_status=row.resulting_status,
            assessed_at=row.assessed_at,
            valid_until=row.valid_until,
            probe_result_ids=_load_uuids(row.probe_result_ids),
            failure_code=row.failure_code,
            evidence=_load_evidence(row.evidence),
            provenance=_load_provenance(row.provenance),
        )

class QualificationRunMapper:
    """Maps ``QualificationRun`` to and from ``qualification_runs`` rows."""

    @staticmethod
    def to_row(contract: QualificationRun) -> QualificationRunRow:
        return QualificationRunRow(
            qualification_run_id=contract.qualification_run_id,
            capability_id=contract.capability_id,
            worker_id=contract.worker_id,
            provider_reference=contract.provider_reference,
            profile_version=contract.profile_version,
            status=contract.status,
            started_at=contract.started_at,
            completed_at=contract.completed_at,
            lease_expires_at=contract.lease_expires_at,
            probe_result_ids=_dump_uuids(contract.probe_result_ids),
            failure_code=contract.failure_code,
            revision=contract.revision,
        )

    @staticmethod
    def from_row(row: QualificationRunRow) -> QualificationRun:
        return QualificationRun(
            qualification_run_id=row.qualification_run_id,
            capability_id=row.capability_id,
            worker_id=row.worker_id,
            provider_reference=row.provider_reference,
            profile_version=row.profile_version,
            status=row.status,
            started_at=row.started_at,
            completed_at=row.completed_at,
            lease_expires_at=row.lease_expires_at,
            probe_result_ids=_load_uuids(row.probe_result_ids),
            failure_code=row.failure_code,
            revision=row.revision,
        )


class ProbeResultMapper:
    """Maps ``ProbeResult`` to and from ``probe_results`` rows."""

    @staticmethod
    def to_row(contract: ProbeResult) -> ProbeResultRow:
        return ProbeResultRow(
            probe_result_id=contract.probe_result_id,
            probe_id=contract.probe_id,
            capability_id=contract.capability_id,
            worker_id=contract.worker_id,
            provider_reference=contract.provider_reference,
            started_at=contract.started_at,
            completed_at=contract.completed_at,
            outcome=contract.outcome,
            normalized_value=contract.normalized_value,
            failure_code=contract.failure_code,
            evidence=_dump_evidence(contract.evidence),
        )

    @staticmethod
    def from_row(row: ProbeResultRow) -> ProbeResult:
        return ProbeResult(
            probe_result_id=row.probe_result_id,
            probe_id=row.probe_id,
            capability_id=row.capability_id,
            worker_id=row.worker_id,
            provider_reference=row.provider_reference,
            started_at=row.started_at,
            completed_at=row.completed_at,
            outcome=row.outcome,
            normalized_value=row.normalized_value,
            failure_code=row.failure_code,
            evidence=_load_evidence(row.evidence),
        )


class ReadinessEvaluationRecordMapper:
    """Maps ``ReadinessEvaluationRecord`` to and from ``readiness_evaluations`` rows."""

    @staticmethod
    def to_row(contract: ReadinessEvaluationRecord) -> ReadinessEvaluationRecordRow:
        return ReadinessEvaluationRecordRow(
            readiness_run_id=contract.readiness_run_id,
            system_identity_id=contract.system_identity_id,
            worker_id=contract.worker_id,
            operational_profile_id=contract.operational_profile_id,
            operational_profile_version=contract.operational_profile_version,
            status=contract.status,
            started_at=contract.started_at,
            completed_at=contract.completed_at,
            lease_expires_at=contract.lease_expires_at,
            report_id=contract.report_id,
            failure_code=contract.failure_code,
            revision=contract.revision,
        )

    @staticmethod
    def from_row(row: ReadinessEvaluationRecordRow) -> ReadinessEvaluationRecord:
        return ReadinessEvaluationRecord(
            readiness_run_id=row.readiness_run_id,
            system_identity_id=row.system_identity_id,
            worker_id=row.worker_id,
            operational_profile_id=row.operational_profile_id,
            operational_profile_version=row.operational_profile_version,
            status=row.status,
            started_at=row.started_at,
            completed_at=row.completed_at,
            lease_expires_at=row.lease_expires_at,
            report_id=row.report_id,
            failure_code=row.failure_code,
            revision=row.revision,
        )

class ReadinessCheckMapper:
    """Maps ``ReadinessCheck`` to and from ``readiness_checks`` rows.

    Checks are report-scoped rows: the linkage column comes from the report
    context, so ``to_row`` takes it explicitly.
    """

    @staticmethod
    def to_row(contract: ReadinessCheck, *, report_id: UUID) -> ReadinessCheckRow:
        return ReadinessCheckRow(
            report_id=report_id,
            check_id=contract.check_id,
            status=contract.status,
            requirement=contract.requirement,
            evaluated_at=contract.evaluated_at,
            failure_code=contract.failure_code,
            evidence=_dump_evidence(contract.evidence),
        )

    @staticmethod
    def from_row(row: ReadinessCheckRow) -> ReadinessCheck:
        return ReadinessCheck(
            check_id=row.check_id,
            status=row.status,
            requirement=row.requirement,
            evaluated_at=row.evaluated_at,
            failure_code=row.failure_code,
            evidence=_load_evidence(row.evidence),
        )


class OperationalReadinessReportMapper:
    """Maps ``OperationalReadinessReport`` to and from its row bundle.

    ``to_row`` returns the report row plus its report-scoped check rows;
    ``from_row`` accepts that bundle as one argument, so the canonical
    round trip ``from_row(to_row(contract)) == contract`` holds exactly.
    """

    @staticmethod
    def to_row(
        contract: OperationalReadinessReport,
    ) -> tuple[OperationalReadinessReportRow, tuple[ReadinessCheckRow, ...]]:
        check_rows = tuple(
            ReadinessCheckMapper.to_row(check, report_id=contract.report_id)
            for check in contract.checks
        )
        row = OperationalReadinessReportRow(
            report_id=contract.report_id,
            system_identity_id=contract.system_identity_id,
            worker_id=contract.worker_id,
            evaluation_started_at=contract.evaluation_started_at,
            evaluation_completed_at=contract.evaluation_completed_at,
            policy_version=contract.policy_version,
            operational_profile_id=contract.operational_profile_id,
            operational_profile_version=contract.operational_profile_version,
            overall_status=contract.overall_status,
            valid_until=contract.valid_until,
            blockers=_dump_strings(contract.blockers),
            warnings=_dump_strings(contract.warnings),
            evidence=_dump_evidence(contract.evidence),
        )
        return (row, check_rows)

    @staticmethod
    def from_row(
        rows: tuple[OperationalReadinessReportRow, tuple[ReadinessCheckRow, ...]],
    ) -> OperationalReadinessReport:
        row, check_rows = rows
        return OperationalReadinessReport(
            report_id=row.report_id,
            system_identity_id=row.system_identity_id,
            worker_id=row.worker_id,
            evaluation_started_at=row.evaluation_started_at,
            evaluation_completed_at=row.evaluation_completed_at,
            policy_version=row.policy_version,
            operational_profile_id=row.operational_profile_id,
            operational_profile_version=row.operational_profile_version,
            overall_status=row.overall_status,
            valid_until=row.valid_until,
            checks=tuple(ReadinessCheckMapper.from_row(check) for check in check_rows),
            blockers=_load_strings(row.blockers),
            warnings=_load_strings(row.warnings),
            evidence=_load_evidence(row.evidence),
        )

class ReadyGateDecisionMapper:
    """Maps ``ReadyGateDecision`` to and from ``ready_gate_decisions`` rows."""

    @staticmethod
    def to_row(contract: ReadyGateDecision) -> ReadyGateDecisionRow:
        return ReadyGateDecisionRow(
            decision_id=contract.decision_id,
            report_id=contract.report_id,
            system_identity_id=contract.system_identity_id,
            worker_id=contract.worker_id,
            outcome=contract.outcome,
            decided_at=contract.decided_at,
            policy_version=contract.policy_version,
            operational_profile_id=contract.operational_profile_id,
            operational_profile_version=contract.operational_profile_version,
            reason_codes=_dump_str_enums(contract.reason_codes),
            evidence_reference=contract.evidence_reference,
            provenance=_dump_provenance(contract.provenance),
        )

    @staticmethod
    def from_row(row: ReadyGateDecisionRow) -> ReadyGateDecision:
        return ReadyGateDecision(
            decision_id=row.decision_id,
            report_id=row.report_id,
            system_identity_id=row.system_identity_id,
            worker_id=row.worker_id,
            outcome=row.outcome,
            decided_at=row.decided_at,
            policy_version=row.policy_version,
            operational_profile_id=row.operational_profile_id,
            operational_profile_version=row.operational_profile_version,
            reason_codes=_load_str_enums(GateDenialCode, row.reason_codes),
            evidence_reference=row.evidence_reference,
            provenance=_load_provenance(row.provenance),
        )


class ReadyTransitionRecordMapper:
    """Maps ``ReadyTransitionRecord`` to and from ``ready_transition_records`` rows."""

    @staticmethod
    def to_row(contract: ReadyTransitionRecord) -> ReadyTransitionRecordRow:
        return ReadyTransitionRecordRow(
            transition_id=contract.transition_id,
            decision_id=contract.decision_id,
            report_id=contract.report_id,
            from_state=contract.from_state,
            to_state=contract.to_state,
            status=contract.status,
            created_at=contract.created_at,
            updated_at=contract.updated_at,
            failure_code=contract.failure_code,
            revision=contract.revision,
            provenance=_dump_provenance(contract.provenance),
        )

    @staticmethod
    def from_row(row: ReadyTransitionRecordRow) -> ReadyTransitionRecord:
        return ReadyTransitionRecord(
            transition_id=row.transition_id,
            decision_id=row.decision_id,
            report_id=row.report_id,
            from_state=row.from_state,
            to_state=row.to_state,
            status=row.status,
            created_at=row.created_at,
            updated_at=row.updated_at,
            failure_code=row.failure_code,
            revision=row.revision,
            provenance=_load_provenance(row.provenance),
        )


class OperationalAuditMapper:
    """Maps ``OperationalAuditRecord`` to and from ``operational_audit_records`` rows."""

    @staticmethod
    def to_row(contract: OperationalAuditRecord) -> OperationalAuditRecordRow:
        return OperationalAuditRecordRow(
            audit_id=contract.audit_id,
            event_type=contract.event_type,
            code=contract.code,
            occurred_at=contract.occurred_at,
            system_identity_id=contract.system_identity_id,
            worker_id=contract.worker_id,
            report_id=contract.report_id,
            decision_id=contract.decision_id,
            transition_id=contract.transition_id,
            capability_id=contract.capability_id,
            correlation_id=contract.correlation_id,
            causation_id=contract.causation_id,
            evidence_reference=contract.evidence_reference,
            provenance=_dump_provenance(contract.provenance),
        )

    @staticmethod
    def from_row(row: OperationalAuditRecordRow) -> OperationalAuditRecord:
        return OperationalAuditRecord(
            audit_id=row.audit_id,
            event_type=row.event_type,
            code=row.code,
            occurred_at=row.occurred_at,
            system_identity_id=row.system_identity_id,
            worker_id=row.worker_id,
            report_id=row.report_id,
            decision_id=row.decision_id,
            transition_id=row.transition_id,
            capability_id=row.capability_id,
            correlation_id=row.correlation_id,
            causation_id=row.causation_id,
            evidence_reference=row.evidence_reference,
            provenance=_load_provenance(row.provenance),
        )




