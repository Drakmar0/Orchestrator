"""Initial V0.1-C operational core schema.

Revision ID: 0001_v01c_operational_core
Revises:
Create Date: 2026-09-20

Written explicitly from the Task 9 SQLAlchemy metadata in
``src/orchestrator/infrastructure/operational/postgresql/models.py``; no
autogenerate output and no runtime schema auto-creation is involved. Startup
and readiness never invoke this revision: migrations are an explicit
administrative operation. Every column mirrors the ORM declaration order with
TIMESTAMPTZ timestamps, VARCHAR-backed contract enums, canonical JSON arrays,
positive-revision checks, and the two lease expiry indexes.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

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
    ReadyGateOutcome,
    ReadyTransitionFailureCode,
    ReadyTransitionStatus,
)

# revision identifiers, used by Alembic.
revision: str = "0001_v01c_operational_core"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _string_enum(enum_cls: type[StrEnum]) -> sa.Enum:
    """Same explicit string-backed VARCHAR enums as the Task 9 models."""
    return sa.Enum(
        enum_cls,
        native_enum=False,
        values_callable=lambda cls: [member.value for member in cls],
    )


def create_capability_tables() -> None:
    """Current capability state plus its append-only assessment history."""
    op.create_table(
        "capability_records",
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("capability_id", sa.String(), nullable=False),
        sa.Column("provider_reference", sa.String(), nullable=False),
        sa.Column("status", _string_enum(CapabilityRecordStatus), nullable=False),
        sa.Column("provider_fingerprint", sa.String(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("qualified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("qualification_profile_version", sa.String(), nullable=True),
        sa.Column("dependency_fingerprint", sa.String(), nullable=True),
        sa.Column("worker_fingerprint", sa.String(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("failure_code", _string_enum(CapabilityFailureCode), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("provenance", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("worker_id", "capability_id", "provider_reference"),
        sa.CheckConstraint(
            "revision >= 1",
            name="ck_capability_records_revision_non_negative",
        ),
    )
    op.create_table(
        "capability_assessments",
        sa.Column("assessment_id", sa.Uuid(), nullable=False),
        sa.Column("qualification_run_id", sa.Uuid(), nullable=False),
        sa.Column("capability_id", sa.String(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("provider_reference", sa.String(), nullable=False),
        sa.Column("profile_version", sa.String(), nullable=False),
        sa.Column("previous_status", _string_enum(CapabilityRecordStatus), nullable=False),
        sa.Column("resulting_status", _string_enum(CapabilityRecordStatus), nullable=False),
        sa.Column("assessed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("probe_result_ids", sa.JSON(), nullable=False),
        sa.Column("failure_code", _string_enum(CapabilityFailureCode), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("provenance", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("assessment_id"),
    )


def create_qualification_tables() -> None:
    """Qualification run claims with their lease, and append-only results."""
    op.create_table(
        "qualification_runs",
        sa.Column("qualification_run_id", sa.Uuid(), nullable=False),
        sa.Column("capability_id", sa.String(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("provider_reference", sa.String(), nullable=False),
        sa.Column("profile_version", sa.String(), nullable=False),
        sa.Column("status", _string_enum(QualificationRunStatus), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("probe_result_ids", sa.JSON(), nullable=False),
        sa.Column("failure_code", _string_enum(CapabilityFailureCode), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("qualification_run_id"),
        sa.CheckConstraint(
            "revision >= 1",
            name="ck_qualification_runs_revision_non_negative",
        ),
    )
    op.create_index(
        "ix_qualification_runs_lease_expires_at",
        "qualification_runs",
        ["lease_expires_at"],
        unique=False,
    )
    op.create_table(
        "probe_results",
        sa.Column("probe_result_id", sa.Uuid(), nullable=False),
        sa.Column("probe_id", sa.String(), nullable=False),
        sa.Column("capability_id", sa.String(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("provider_reference", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", _string_enum(ProbeOutcome), nullable=False),
        sa.Column("normalized_value", sa.JSON(), nullable=True),
        sa.Column("failure_code", _string_enum(ProbeFailureCode), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("probe_result_id"),
    )


def create_readiness_tables() -> None:
    """Readiness evaluations, reports, and their report-scoped checks."""
    op.create_table(
        "readiness_evaluations",
        sa.Column("readiness_run_id", sa.Uuid(), nullable=False),
        sa.Column("system_identity_id", sa.Uuid(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("operational_profile_id", sa.String(), nullable=False),
        sa.Column("operational_profile_version", sa.String(), nullable=False),
        sa.Column("status", _string_enum(ReadinessEvaluationStatus), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=True),
        sa.Column("failure_code", _string_enum(ReadinessEvaluationFailureCode), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("readiness_run_id"),
        sa.CheckConstraint(
            "revision >= 1",
            name="ck_readiness_evaluations_revision_non_negative",
        ),
    )
    op.create_index(
        "ix_readiness_evaluations_lease_expires_at",
        "readiness_evaluations",
        ["lease_expires_at"],
        unique=False,
    )
    op.create_table(
        "readiness_reports",
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("system_identity_id", sa.Uuid(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("evaluation_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("evaluation_completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("policy_version", sa.String(), nullable=False),
        sa.Column("operational_profile_id", sa.String(), nullable=False),
        sa.Column("operational_profile_version", sa.String(), nullable=False),
        sa.Column("overall_status", _string_enum(OperationalReadinessStatus), nullable=False),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("blockers", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("report_id"),
    )
    op.create_table(
        "readiness_checks",
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("check_id", sa.String(), nullable=False),
        sa.Column("status", _string_enum(ReadinessCheckStatus), nullable=False),
        sa.Column("requirement", _string_enum(RequirementLevel), nullable=False),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("failure_code", _string_enum(ReadinessFailureCode), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("report_id", "check_id"),
        sa.ForeignKeyConstraint(["report_id"], ["readiness_reports.report_id"]),
    )


def create_ready_gate_tables() -> None:
    """READY gate decisions and the versioned transition record."""
    op.create_table(
        "ready_gate_decisions",
        sa.Column("decision_id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("system_identity_id", sa.Uuid(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("outcome", _string_enum(ReadyGateOutcome), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("policy_version", sa.String(), nullable=False),
        sa.Column("operational_profile_id", sa.String(), nullable=False),
        sa.Column("operational_profile_version", sa.String(), nullable=False),
        sa.Column("reason_codes", sa.JSON(), nullable=False),
        sa.Column("evidence_reference", sa.String(), nullable=False),
        sa.Column("provenance", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("decision_id"),
    )
    op.create_table(
        "ready_transition_records",
        sa.Column("transition_id", sa.Uuid(), nullable=False),
        sa.Column("decision_id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("from_state", _string_enum(SystemState), nullable=False),
        sa.Column("to_state", _string_enum(SystemState), nullable=False),
        sa.Column("status", _string_enum(ReadyTransitionStatus), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("failure_code", _string_enum(ReadyTransitionFailureCode), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("provenance", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("transition_id"),
        sa.CheckConstraint(
            "revision >= 1",
            name="ck_ready_transition_records_revision_non_negative",
        ),
    )


def create_audit_tables() -> None:
    """Append-only sanitized operational audit facts."""
    op.create_table(
        "operational_audit_records",
        sa.Column("audit_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", _string_enum(OperationalAuditEventType), nullable=False),
        sa.Column("code", _string_enum(OperationalAuditCode), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("system_identity_id", sa.Uuid(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=True),
        sa.Column("decision_id", sa.Uuid(), nullable=True),
        sa.Column("transition_id", sa.Uuid(), nullable=True),
        sa.Column("capability_id", sa.String(), nullable=True),
        sa.Column("correlation_id", sa.Uuid(), nullable=False),
        sa.Column("causation_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_reference", sa.String(), nullable=True),
        sa.Column("provenance", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("audit_id"),
    )


def upgrade() -> None:
    """Create every operational table in dependency order."""
    create_capability_tables()
    create_qualification_tables()
    create_readiness_tables()
    create_ready_gate_tables()
    create_audit_tables()


def downgrade() -> None:
    """Drop the lease indexes first, then the tables in reverse order."""
    op.drop_index(
        "ix_readiness_evaluations_lease_expires_at",
        table_name="readiness_evaluations",
    )
    op.drop_index(
        "ix_qualification_runs_lease_expires_at",
        table_name="qualification_runs",
    )
    op.drop_table("operational_audit_records")
    op.drop_table("ready_transition_records")
    op.drop_table("ready_gate_decisions")
    op.drop_table("readiness_checks")
    op.drop_table("readiness_reports")
    op.drop_table("readiness_evaluations")
    op.drop_table("probe_results")
    op.drop_table("qualification_runs")
    op.drop_table("capability_assessments")
    op.drop_table("capability_records")


