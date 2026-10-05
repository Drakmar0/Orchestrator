"""Add single-use local action authorization grants and decision audit.

Revision ID: 0006_v02c_action_grants
Revises: 0005_v02b_model_routes
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0006_v02c_action_grants"
down_revision: Union[str, None] = "0005_v02b_model_routes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "authorization_grants",
        sa.Column("grant_id", sa.Uuid(), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=False),
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("locality", sa.String(16), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by", sa.Uuid()),
        sa.PrimaryKeyConstraint("grant_id"),
        sa.UniqueConstraint("approval_id", name="uq_authorization_grants_approval"),
        sa.UniqueConstraint("action_id", name="uq_authorization_grants_action"),
        sa.CheckConstraint(
            "operation = 'WORKER_STATUS_READ'",
            name="ck_authorization_grants_operation",
        ),
        sa.CheckConstraint(
            "locality = 'LOCAL'",
            name="ck_authorization_grants_locality",
        ),
        sa.CheckConstraint(
            "expires_at > issued_at AND "
            "expires_at <= issued_at + INTERVAL '10 minutes'",
            name="ck_authorization_grants_lifetime",
        ),
        sa.CheckConstraint(
            "consumed_at IS NULL OR revoked_at IS NULL",
            name="ck_authorization_grants_single_terminal",
        ),
        sa.CheckConstraint(
            "consumed_at IS NULL OR "
            "(consumed_at >= issued_at AND consumed_at < expires_at)",
            name="ck_authorization_grants_consumed_window",
        ),
        sa.CheckConstraint(
            "revoked_at IS NULL OR "
            "(revoked_at >= issued_at AND revoked_at < expires_at)",
            name="ck_authorization_grants_revoked_window",
        ),
        sa.CheckConstraint(
            "(revoked_at IS NULL AND revoked_by IS NULL) OR "
            "(revoked_at IS NOT NULL AND revoked_by IS NOT NULL)",
            name="ck_authorization_grants_revoker",
        ),
    )
    op.create_table(
        "authorization_events",
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("grant_id", sa.Uuid()),
        sa.Column("reason", sa.String(32)),
        sa.PrimaryKeyConstraint("action_id", "sequence"),
        sa.ForeignKeyConstraint(
            ["grant_id"], ["authorization_grants.grant_id"],
        ),
        sa.CheckConstraint(
            "sequence >= 0", name="ck_authorization_events_sequence",
        ),
        sa.CheckConstraint(
            "kind IN ('GRANTED', 'DENIED', 'AUTHORIZED', "
            "'REVOKED', 'READ_FAILED')",
            name="ck_authorization_events_kind",
        ),
        sa.CheckConstraint(
            "(kind = 'DENIED' AND reason IS NOT NULL) OR "
            "(kind <> 'DENIED' AND reason IS NULL)",
            name="ck_authorization_events_reason_presence",
        ),
        sa.CheckConstraint(
            "reason IS NULL OR reason IN ("
            "'NO_APPROVAL', 'PROOF_INVALID', 'GRANT_NOT_FOUND', "
            "'SCOPE_MISMATCH', 'EXPIRED', 'REVOKED', 'CONSUMED', "
            "'WORKER_NOT_FOUND', 'WORKER_READ_FAILED')",
            name="ck_authorization_events_reason_value",
        ),
    )


def downgrade() -> None:
    op.drop_table("authorization_events")
    op.drop_table("authorization_grants")
