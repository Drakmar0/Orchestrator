"""Pure persistence ports for V0.1-C operational state."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID

from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityRecord,
)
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
    ReadyGateDecision,
    ReadyTransitionRecord,
)


@dataclass(frozen=True, slots=True)
class CapabilityKey:
    worker_id: UUID
    capability_id: str
    provider_reference: str

    def __post_init__(self) -> None:
        if not self.capability_id:
            raise ValueError("capability_id must not be empty")
        if not self.provider_reference:
            raise ValueError("provider_reference must not be empty")


class CapabilityRepository(Protocol):
    def get(self, key: CapabilityKey) -> CapabilityRecord | None: ...
    def require(self, key: CapabilityKey) -> CapabilityRecord: ...
    def require_for_update(self, key: CapabilityKey) -> CapabilityRecord: ...
    def list_current(self, worker_id: UUID) -> tuple[CapabilityRecord, ...]: ...
    def add(self, record: CapabilityRecord) -> CapabilityRecord: ...
    def put(
        self,
        record: CapabilityRecord,
        *,
        expected_revision: int,
    ) -> CapabilityRecord: ...
    def add_assessment(self, assessment: CapabilityAssessment) -> None: ...


class QualificationRepository(Protocol):
    def claim(
        self,
        key: CapabilityKey,
        run_id: UUID,
        profile_version: str,
        started_at: datetime,
        lease_expires_at: datetime,
    ) -> QualificationRun: ...
    def require(self, run_id: UUID) -> QualificationRun: ...
    def require_owned_live_run_for_update(
        self,
        run_id: UUID,
        now: datetime,
    ) -> QualificationRun: ...
    def fail(
        self,
        run: QualificationRun,
        completed_at: datetime,
    ) -> QualificationRun: ...
    def add_results(self, results: tuple[ProbeResult, ...]) -> None: ...
    def add_assessment(self, assessment: CapabilityAssessment) -> None: ...
    def complete(
        self,
        run: QualificationRun,
        results: tuple[ProbeResult, ...],
    ) -> QualificationRun: ...


class ReadinessRepository(Protocol):
    def claim(
        self,
        system_identity_id: UUID,
        worker_id: UUID,
        evaluation_id: UUID,
        operational_profile_id: str,
        operational_profile_version: str,
        started_at: datetime,
        lease_expires_at: datetime,
    ) -> ReadinessEvaluationRecord: ...
    def require_owned_live_claim_for_update(
        self,
        evaluation_id: UUID,
        now: datetime,
    ) -> ReadinessEvaluationRecord: ...
    def add_report(self, report: OperationalReadinessReport) -> None: ...
    def add_checks(
        self,
        report_id: UUID,
        checks: tuple[ReadinessCheck, ...],
    ) -> None: ...
    def complete(
        self,
        evaluation: ReadinessEvaluationRecord,
        report: OperationalReadinessReport,
    ) -> ReadinessEvaluationRecord: ...
    def get(self, report_id: UUID) -> OperationalReadinessReport | None: ...
    def exists(self, report_id: UUID) -> bool: ...


class ReadyGateRepository(Protocol):
    def add_decision(self, decision: ReadyGateDecision) -> None: ...
    def get_decision(self, decision_id: UUID) -> ReadyGateDecision | None: ...
    def add_transition(
        self,
        record: ReadyTransitionRecord,
    ) -> ReadyTransitionRecord: ...
    def get_transition(
        self,
        transition_id: UUID,
    ) -> ReadyTransitionRecord | None: ...
    def require(self, transition_id: UUID) -> ReadyTransitionRecord: ...
    def list_pending(
        self,
        system_identity_id: UUID,
        worker_id: UUID,
    ) -> tuple[ReadyTransitionRecord, ...]: ...
    def put_transition(
        self,
        record: ReadyTransitionRecord,
        *,
        expected_revision: int,
    ) -> ReadyTransitionRecord: ...


class OperationalAuditRepository(Protocol):
    def append(self, record: OperationalAuditRecord) -> None: ...
    def get(self, audit_id: UUID) -> OperationalAuditRecord | None: ...
    def query(
        self,
        *,
        event_type: OperationalAuditEventType | None = None,
        code: OperationalAuditCode | None = None,
        system_identity_id: UUID | None = None,
        worker_id: UUID | None = None,
        correlation_id: UUID | None = None,
        capability_id: str | None = None,
    ) -> tuple[OperationalAuditRecord, ...]: ...


class OperationalUnitOfWork(Protocol):
    capabilities: CapabilityRepository
    qualifications: QualificationRepository
    readiness: ReadinessRepository
    ready_gate: ReadyGateRepository
    audit: OperationalAuditRepository

    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


class OperationalUnitOfWorkFactory(Protocol):
    def __call__(self) -> OperationalUnitOfWork: ...


class OperationalPersistenceError(RuntimeError):
    """Base class for operational persistence failures."""


class OptimisticConcurrencyError(OperationalPersistenceError):
    """An expected revision did not match durable current state."""


class ClaimUnavailableError(OperationalPersistenceError):
    """A live claim is unavailable or no longer owned by the caller."""


class AppendOnlyConflictError(OperationalPersistenceError):
    """An append-only identifier already exists with different content."""
