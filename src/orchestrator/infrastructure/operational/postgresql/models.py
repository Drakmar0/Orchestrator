"""SQLAlchemy 2 ORM rows for the V0.1-C operational PostgreSQL authority.

Task 9 scope: declarative models only. No engine, sessions, repositories,
unit of work, claims, locking, or Alembic migrations belong here. JSON columns
carry only canonical arrays of scalar evidence/provenance (plus the single
``ScalarValue`` of probe results); open structures are forbidden.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    JSON,
    String,
    Table,
    Uuid,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from orchestrator.contracts.system import SystemState
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import RequirementLevel
from orchestrator.operational.contracts.qualification import (
    ProbeFailureCode,
    ProbeOutcome,
    QualificationRunStatus,
)
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessStatus,
    ReadinessCheckStatus,
    ReadinessEvaluationFailureCode,
    ReadinessEvaluationStatus,
    ReadinessFailureCode,
)
from orchestrator.operational.contracts.ready_gate import (
    GateDenialCode,
    ReadyGateOutcome,
    ReadyTransitionFailureCode,
    ReadyTransitionStatus,
)


def _string_enum(enum_cls: type[StrEnum]) -> Enum:
    """Explicit string-backed values; never a native PostgreSQL enum type."""
    return Enum(
        enum_cls,
        native_enum=False,
        values_callable=lambda cls: [member.value for member in cls],
    )


class Base(DeclarativeBase):
    """Declarative base shared by every operational row (Task 10 metadata)."""


class CapabilityRecordRow(Base):
    """Current capability state; the composite identity is the primary key."""

    __tablename__ = "capability_records"
    __table_args__ = (
        CheckConstraint(
            "revision >= 1",
            name="ck_capability_records_revision_non_negative",
        ),
    )

    worker_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    capability_id: Mapped[str] = mapped_column(String, primary_key=True)
    provider_reference: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[CapabilityRecordStatus] = mapped_column(
        _string_enum(CapabilityRecordStatus),
    )
    provider_fingerprint: Mapped[str | None] = mapped_column(String)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    qualified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    qualification_profile_version: Mapped[str | None] = mapped_column(String)
    dependency_fingerprint: Mapped[str | None] = mapped_column(String)
    worker_fingerprint: Mapped[str] = mapped_column(String)
    evidence: Mapped[list] = mapped_column(JSON)
    failure_code: Mapped[CapabilityFailureCode | None] = mapped_column(
        _string_enum(CapabilityFailureCode),
    )
    revision: Mapped[int] = mapped_column()
    provenance: Mapped[list] = mapped_column(JSON)

class CapabilityAssessmentRow(Base):
    """Append-only history of qualification assessments per capability."""

    __tablename__ = "capability_assessments"

    assessment_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    qualification_run_id: Mapped[UUID] = mapped_column(Uuid)
    capability_id: Mapped[str] = mapped_column(String)
    worker_id: Mapped[UUID] = mapped_column(Uuid)
    provider_reference: Mapped[str] = mapped_column(String)
    profile_version: Mapped[str] = mapped_column(String)
    previous_status: Mapped[CapabilityRecordStatus] = mapped_column(
        _string_enum(CapabilityRecordStatus),
    )
    resulting_status: Mapped[CapabilityRecordStatus] = mapped_column(
        _string_enum(CapabilityRecordStatus),
    )
    assessed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    probe_result_ids: Mapped[list] = mapped_column(JSON)
    failure_code: Mapped[CapabilityFailureCode | None] = mapped_column(
        _string_enum(CapabilityFailureCode),
    )
    evidence: Mapped[list] = mapped_column(JSON)
    provenance: Mapped[list] = mapped_column(JSON)


class QualificationRunRow(Base):
    """Versioned qualification lifecycle row with its fixed 120-second lease."""

    __tablename__ = "qualification_runs"
    __table_args__ = (
        CheckConstraint(
            "revision >= 1",
            name="ck_qualification_runs_revision_non_negative",
        ),
    )

    qualification_run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    capability_id: Mapped[str] = mapped_column(String)
    worker_id: Mapped[UUID] = mapped_column(Uuid)
    provider_reference: Mapped[str] = mapped_column(String)
    profile_version: Mapped[str] = mapped_column(String)
    status: Mapped[QualificationRunStatus] = mapped_column(
        _string_enum(QualificationRunStatus),
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    probe_result_ids: Mapped[list] = mapped_column(JSON)
    failure_code: Mapped[CapabilityFailureCode | None] = mapped_column(
        _string_enum(CapabilityFailureCode),
    )
    revision: Mapped[int] = mapped_column()


class ProbeResultRow(Base):
    """Append-only sanitized probe result with canonical evidence JSON."""

    __tablename__ = "probe_results"

    probe_result_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    probe_id: Mapped[str] = mapped_column(String)
    capability_id: Mapped[str] = mapped_column(String)
    worker_id: Mapped[UUID] = mapped_column(Uuid)
    provider_reference: Mapped[str] = mapped_column(String)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[ProbeOutcome] = mapped_column(_string_enum(ProbeOutcome))
    normalized_value: Mapped[str | int | float | bool | None] = mapped_column(JSON)
    failure_code: Mapped[ProbeFailureCode | None] = mapped_column(
        _string_enum(ProbeFailureCode),
    )
    evidence: Mapped[list] = mapped_column(JSON)


class ReadinessClaimLockRow(Base):
    """Infrastructure-only serialization key for a system/worker pair."""

    __tablename__ = "readiness_claim_locks"

    system_identity_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    worker_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)


class ReadinessEvaluationRecordRow(Base):
    """Versioned readiness evaluation claim with its fixed 120-second lease."""

    __tablename__ = "readiness_evaluations"
    __table_args__ = (
        CheckConstraint(
            "revision >= 1",
            name="ck_readiness_evaluations_revision_non_negative",
        ),
    )

    readiness_run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    system_identity_id: Mapped[UUID] = mapped_column(Uuid)
    worker_id: Mapped[UUID] = mapped_column(Uuid)
    operational_profile_id: Mapped[str] = mapped_column(String)
    operational_profile_version: Mapped[str] = mapped_column(String)
    status: Mapped[ReadinessEvaluationStatus] = mapped_column(
        _string_enum(ReadinessEvaluationStatus),
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    report_id: Mapped[UUID | None] = mapped_column(Uuid)
    failure_code: Mapped[ReadinessEvaluationFailureCode | None] = mapped_column(
        _string_enum(ReadinessEvaluationFailureCode),
    )
    revision: Mapped[int] = mapped_column()


class OperationalReadinessReportRow(Base):
    """Append-only readiness report; its checks are separate rows."""

    __tablename__ = "readiness_reports"

    report_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    system_identity_id: Mapped[UUID] = mapped_column(Uuid)
    worker_id: Mapped[UUID] = mapped_column(Uuid)
    evaluation_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    evaluation_completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    policy_version: Mapped[str] = mapped_column(String)
    operational_profile_id: Mapped[str] = mapped_column(String)
    operational_profile_version: Mapped[str] = mapped_column(String)
    overall_status: Mapped[OperationalReadinessStatus] = mapped_column(
        _string_enum(OperationalReadinessStatus),
    )
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    blockers: Mapped[list] = mapped_column(JSON)
    warnings: Mapped[list] = mapped_column(JSON)
    evidence: Mapped[list] = mapped_column(JSON)


class ReadinessCheckRow(Base):
    """Append-only readiness check row scoped to its report."""

    __tablename__ = "readiness_checks"

    report_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("readiness_reports.report_id"),
        primary_key=True,
    )
    check_id: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[ReadinessCheckStatus] = mapped_column(
        _string_enum(ReadinessCheckStatus),
    )
    requirement: Mapped[RequirementLevel] = mapped_column(
        _string_enum(RequirementLevel),
    )
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[ReadinessFailureCode | None] = mapped_column(
        _string_enum(ReadinessFailureCode),
    )
    evidence: Mapped[list] = mapped_column(JSON)

class ReadyGateDecisionRow(Base):
    """Append-only READY gate decision authoritative for GRANTED/DENIED."""

    __tablename__ = "ready_gate_decisions"

    decision_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    report_id: Mapped[UUID] = mapped_column(Uuid)
    system_identity_id: Mapped[UUID] = mapped_column(Uuid)
    worker_id: Mapped[UUID] = mapped_column(Uuid)
    outcome: Mapped[ReadyGateOutcome] = mapped_column(_string_enum(ReadyGateOutcome))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    policy_version: Mapped[str] = mapped_column(String)
    operational_profile_id: Mapped[str] = mapped_column(String)
    operational_profile_version: Mapped[str] = mapped_column(String)
    reason_codes: Mapped[list] = mapped_column(JSON)
    evidence_reference: Mapped[str] = mapped_column(String)
    provenance: Mapped[list] = mapped_column(JSON)


class ReadyTransitionRecordRow(Base):
    """Versioned INITIALIZING -> READY transition row (PENDING/terminal)."""

    __tablename__ = "ready_transition_records"
    __table_args__ = (
        CheckConstraint(
            "revision >= 1",
            name="ck_ready_transition_records_revision_non_negative",
        ),
    )

    transition_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    decision_id: Mapped[UUID] = mapped_column(Uuid)
    report_id: Mapped[UUID] = mapped_column(Uuid)
    from_state: Mapped[SystemState] = mapped_column(_string_enum(SystemState))
    to_state: Mapped[SystemState] = mapped_column(_string_enum(SystemState))
    status: Mapped[ReadyTransitionStatus] = mapped_column(
        _string_enum(ReadyTransitionStatus),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[ReadyTransitionFailureCode | None] = mapped_column(
        _string_enum(ReadyTransitionFailureCode),
    )
    revision: Mapped[int] = mapped_column()
    provenance: Mapped[list] = mapped_column(JSON)


HEALTHCHECK_SCHEMA = "orchestrator_healthcheck"

integrity_sentinels = Table(
    "integrity_sentinels",
    Base.metadata,
    Column("sentinel_id", Uuid, primary_key=True, nullable=False),
    Column("sentinel_value", Uuid, nullable=False),
    schema=HEALTHCHECK_SCHEMA,
)


class OperationalAuditRecordRow(Base):
    """Append-only sanitized C6 audit fact; never updated or deleted."""

    __tablename__ = "operational_audit_records"

    audit_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    event_type: Mapped[OperationalAuditEventType] = mapped_column(
        _string_enum(OperationalAuditEventType),
    )
    code: Mapped[OperationalAuditCode] = mapped_column(
        _string_enum(OperationalAuditCode),
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    system_identity_id: Mapped[UUID] = mapped_column(Uuid)
    worker_id: Mapped[UUID] = mapped_column(Uuid)
    report_id: Mapped[UUID | None] = mapped_column(Uuid)
    decision_id: Mapped[UUID | None] = mapped_column(Uuid)
    transition_id: Mapped[UUID | None] = mapped_column(Uuid)
    capability_id: Mapped[str | None] = mapped_column(String)
    correlation_id: Mapped[UUID] = mapped_column(Uuid)
    causation_id: Mapped[UUID] = mapped_column(Uuid)
    evidence_reference: Mapped[str | None] = mapped_column(String)
    provenance: Mapped[list] = mapped_column(JSON)



