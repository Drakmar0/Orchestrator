"""Operational persistence ports: capability key, repository protocols, UoW, errors.

This module defines the persistence API surface for V0.1-C operational state.
It is deliberately implementation-free: no SQLAlchemy, no psycopg, no Alembic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.audit import OperationalAuditRecord
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityRecord,
    CapabilityRecordStatus,
    CapabilityFailureCode,
)
from orchestrator.operational.contracts.qualification import (
    ProbeDefinition,
    QualificationRun,
    QualificationRunStatus,
)
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessReport,
    ReadinessEvaluationRecord,
)
from orchestrator.operational.contracts.ready_gate import (
    ReadyGateDecision,
    ReadyTransitionRecord,
)


LEASE_SECONDS = 120


def _validate_non_empty_identifier(value: str, label: str) -> str:
    if not value:
        raise ValueError(f"{label} must not be empty")
    return value


@dataclass(frozen=True, slots=True)
class CapabilityKey:
    worker_id: UUID
    capability_id: str
    provider_reference: str

    def __post_init__(self) -> None:
        _validate_non_empty_identifier(self.capability_id, "capability_id")
        _validate_non_empty_identifier(
            self.provider_reference, "provider_reference"
        )


class CapabilityRepository(Protocol):
    def get(self, key: CapabilityKey) -> CapabilityRecord | None: ...
    def list_current(self, worker_id: UUID) -> tuple[CapabilityRecord, ...]: ...
    def put(
        self,
        record: CapabilityRecord,
        expected_revision: int,
    ) -> CapabilityRecord: ...
    def add_assessment(self, assessment: CapabilityAssessment) -> CapabilityAssessment: ...
    def revoke(
        self,
        worker_id: UUID,
        capability_id: str,
        expected_revision: int,
    ) -> CapabilityRecord: ...
    def clear_revocation(
        self,
        worker_id: UUID,
        capability_id: str,
        expected_revision: int,
    ) -> CapabilityRecord: ...


class QualificationRepository(Protocol):
    def require_claim(
        self,
        worker_id: UUID,
        run_id: UUID,
        capability_id: str,
        provider_reference: str,
    ) -> None: ...
    def add_results(
        self,
        run_id: UUID,
        results: tuple[ProbeDefinition, ...],
    ) -> None: ...
    def add_assessment(
        self,
        assessment: CapabilityAssessment,
    ) -> CapabilityAssessment: ...
    def complete(
        self,
        run_id: UUID,
        completed_at: datetime,
        status: QualificationRunStatus,
    ) -> QualificationRun: ...
    def get_live_run_for_update(
        self,
        worker_id: UUID,
        run_id: UUID,
        capability_id: str,
    ) -> QualificationRun | None: ...


class ReadinessRepository(Protocol):
    def require_claim(
        self,
        worker_id: UUID,
        report_id: UUID,
        system_identity_id: UUID,
    ) -> None: ...
    def add_report(self, report: OperationalReadinessReport) -> OperationalReadinessReport: ...
    def get_report(self, report_id: UUID) -> OperationalReadinessReport | None: ...
    def report_exists(self, report_id: UUID) -> bool: ...
    def add_evidence(self, evidence: tuple[ReadinessEvaluationRecord, ...]) -> None: ...


class ReadyGateRepository(Protocol):
    def add_decision(self, decision: ReadyGateDecision) -> ReadyGateDecision: ...
    def get_decision(self, decision_id: UUID) -> ReadyGateDecision | None: ...
    def put_transition(
        self,
        record: ReadyTransitionRecord,
        expected_revision: int,
    ) -> ReadyTransitionRecord: ...


class OperationalAuditRepository(Protocol):
    def add(self, record: OperationalAuditRecord) -> OperationalAuditRecord: ...


class OperationalUnitOfWork(Protocol):
    capabilities: CapabilityRepository
    qualifications: QualificationRepository
    readiness: ReadinessRepository
    ready_gate: ReadyGateRepository
    audit: OperationalAuditRepository

    def __enter__(self) -> OperationalUnitOfWork: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object | None,
    ) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


class OperationalUnitOfWorkFactory(Protocol):
    def __call__(self) -> OperationalUnitOfWork: ...


class ProbeRunner(Protocol):
    """Approved probe execution port."""

    def run(
        self,
        definition: ProbeDefinition,
        provider: str,
        environment: tuple[str, ...],
    ) -> ProbeDefinition: ...


class SchemaRevisionReader(Protocol):
    """Read the current Alembic schema revision without opening a migration."""

    def current_revision(self) -> str: ...


class OperationalPersistenceError(RuntimeError):
    """Base class for operational persistence failures."""


class OptimisticConcurrencyError(OperationalPersistenceError):
    """Raised when an expected_revision mismatch is detected."""


class ClaimUnavailableError(OperationalPersistenceError):
    """Raised when a claim cannot be obtained because it is expired or contested."""


class AppendOnlyConflictError(OperationalPersistenceError):
    """Raised when an append-only insert conflicts with an existing record."""


@dataclass
class FakeCapabilityRepository:
    """In-memory fake for contract and usage-proof tests only."""

    _records: tuple[CapabilityRecord, ...] = field(default_factory=tuple)
    _assessments: dict[tuple[UUID, UUID], CapabilityAssessment] = field(
        default_factory=dict
    )


    def get(self, key: CapabilityKey) -> CapabilityRecord | None:
        for record in self._records:
            if (
                record.worker_id == key.worker_id
                and record.capability_id == key.capability_id
                and record.provider_reference == key.provider_reference
            ):
                return record
        return None


    def list_current(self, worker_id: UUID) -> tuple[CapabilityRecord, ...]:
        return tuple(
            r for r in self._records if r.worker_id == worker_id
        )


    def put(
        self,
        record: CapabilityRecord,
        expected_revision: int,
    ) -> CapabilityRecord:
        existing = self.get(
            CapabilityKey(
                worker_id=record.worker_id,
                capability_id=record.capability_id,
                provider_reference=record.provider_reference,
            )
        )
        if existing is not None and existing.revision != expected_revision:
            raise OptimisticConcurrencyError(
                f"Expected revision {expected_revision}, got {existing.revision}"
            )
        updated = record.model_copy(update={"revision": record.revision + 1})
        records = list(self._records)
        try:
            idx = next(
                i
                for i, r in enumerate(records)
                if (
                    r.worker_id == record.worker_id
                    and r.capability_id == record.capability_id
                    and r.provider_reference == record.provider_reference
                )
            )
            records[idx] = updated
        except StopIteration:
            records.append(updated)
        self._records = tuple(records)
        return updated


    def add_assessment(self, assessment: CapabilityAssessment) -> CapabilityAssessment:
        key = (assessment.assessment_id, assessment.qualification_run_id)
        if key in self._assessments:
            existing = self._assessments[key]
            if (
                existing.assessment_id == assessment.assessment_id
                and existing.qualification_run_id == assessment.qualification_run_id
                and existing.capability_id == assessment.capability_id
                and existing.worker_id == assessment.worker_id
                and existing.provider_reference == assessment.provider_reference
                and existing.profile_version == assessment.profile_version
                and existing.previous_status == assessment.previous_status
                and existing.resulting_status == assessment.resulting_status
                and existing.assessed_at == assessment.assessed_at
                and existing.valid_until == assessment.valid_until
                and existing.probe_result_ids == assessment.probe_result_ids
                and existing.failure_code == assessment.failure_code
                and existing.evidence == assessment.evidence
                and existing.provenance == assessment.provenance
            ):
                return existing
            raise AppendOnlyConflictError(
                "Duplicate assessment with different content"
            )
        self._assessments[key] = assessment
        return assessment


    def revoke(
        self,
        worker_id: UUID,
        capability_id: str,
        expected_revision: int,
    ) -> CapabilityRecord:
        for record in self._records:
            if (
                record.worker_id == worker_id
                and record.capability_id == capability_id
            ):
                if record.revision != expected_revision:
                    raise OptimisticConcurrencyError(
                        f"Expected revision {expected_revision}, got {record.revision}"
                    )
                updated = record.model_copy(
                    update={
                        "status": CapabilityRecordStatus.REVOKED,
                        "revision": record.revision + 1,
                    }
                )
                records = list(self._records)
                idx = self._records.index(record)
                records[idx] = updated
                self._records = tuple(records)
                return updated
        raise ValueError(f"Capability {capability_id} not found")


    def clear_revocation(
        self,
        worker_id: UUID,
        capability_id: str,
        expected_revision: int,
    ) -> CapabilityRecord:
        for record in self._records:
            if (
                record.worker_id == worker_id
                and record.capability_id == capability_id
                and record.status == CapabilityRecordStatus.REVOKED
            ):
                if record.revision != expected_revision:
                    raise OptimisticConcurrencyError(
                        f"Expected revision {expected_revision}, got {record.revision}"
                    )
                updated = record.model_copy(
                    update={
                        "status": CapabilityRecordStatus.OBSERVED,
                        "revision": record.revision + 1,
                    }
                )
                records = list(self._records)
                idx = self._records.index(record)
                records[idx] = updated
                self._records = tuple(records)
                return updated
        raise ValueError(f"Revoked capability {capability_id} not found")
