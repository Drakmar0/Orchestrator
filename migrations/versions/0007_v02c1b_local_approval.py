"""Persist local passkey actors, sessions, challenges and exact requests.

Revision ID: 0007_v02c1b_local_approval
Revises: 0006_v02c_action_grants
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0007_v02c1b_local_approval"
down_revision: Union[str, None] = "0006_v02c_action_grants"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "local_approval_bootstrap",
        sa.Column("bootstrap_id", sa.Uuid(), primary_key=True),
        sa.Column("code_digest", sa.LargeBinary(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("failed_attempts", sa.Integer(), nullable=False),
        sa.UniqueConstraint("code_digest", name="uq_local_approval_bootstrap_digest"),
        sa.CheckConstraint("expires_at > issued_at", name="ck_local_approval_bootstrap_window"),
        sa.CheckConstraint("used_at IS NULL OR used_at >= issued_at", name="ck_local_approval_bootstrap_use"),
        sa.CheckConstraint("failed_attempts BETWEEN 0 AND 5", name="ck_local_approval_bootstrap_attempts"),
    )
    op.create_table(
        "local_approval_actors",
        sa.Column("actor_id", sa.Uuid(), primary_key=True),
        sa.Column("recovery_verifier", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recovery_rotated_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "local_approval_credentials",
        sa.Column("credential_id", sa.LargeBinary(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("local_approval_actors.actor_id"), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("sign_count >= 0", name="ck_local_approval_credentials_count"),
        sa.CheckConstraint("revoked_at IS NULL OR revoked_at >= created_at", name="ck_local_approval_credentials_revocation"),
    )
    op.create_table(
        "local_approval_sessions",
        sa.Column("session_id", sa.Uuid(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("local_approval_actors.actor_id"), nullable=False),
        sa.Column("credential_id", sa.LargeBinary(), sa.ForeignKey("local_approval_credentials.credential_id"), nullable=False),
        sa.Column("token_digest", sa.LargeBinary(), nullable=False),
        sa.Column("csrf_digest", sa.LargeBinary(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("token_digest", name="uq_local_approval_sessions_token"),
        sa.UniqueConstraint("csrf_digest", name="uq_local_approval_sessions_csrf"),
        sa.CheckConstraint("expires_at > issued_at", name="ck_local_approval_sessions_window"),
        sa.CheckConstraint("revoked_at IS NULL OR revoked_at >= issued_at", name="ck_local_approval_sessions_revocation"),
    )
    op.create_table(
        "local_approval_requests",
        sa.Column("action_id", sa.Uuid(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("local_approval_actors.actor_id"), nullable=False),
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("local_approval_sessions.session_id"), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("approval_id", sa.Uuid()),
        sa.UniqueConstraint("approval_id", name="uq_local_approval_requests_approval"),
        sa.CheckConstraint("operation = 'WORKER_STATUS_READ'", name="ck_local_approval_requests_operation"),
        sa.CheckConstraint("state IN ('PENDING', 'APPROVED', 'DENIED', 'EXPIRED')", name="ck_local_approval_requests_state"),
        sa.CheckConstraint("expires_at > created_at", name="ck_local_approval_requests_window"),
        sa.CheckConstraint("(state = 'PENDING' AND resolved_at IS NULL AND approval_id IS NULL) OR "
                           "(state = 'APPROVED' AND resolved_at IS NOT NULL AND approval_id IS NOT NULL) OR "
                           "(state IN ('DENIED', 'EXPIRED') AND resolved_at IS NOT NULL AND approval_id IS NULL)",
                           name="ck_local_approval_requests_resolution"),
        sa.CheckConstraint("resolved_at IS NULL OR resolved_at >= created_at", name="ck_local_approval_requests_resolved_time"),
    )
    op.create_table(
        "local_approval_challenges",
        sa.Column("challenge_id", sa.Uuid(), primary_key=True),
        sa.Column("challenge", sa.LargeBinary(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.Uuid()),
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("local_approval_sessions.session_id")),
        sa.Column("action_id", sa.Uuid(), sa.ForeignKey("local_approval_requests.action_id")),
        sa.Column("credential_id", sa.LargeBinary(), sa.ForeignKey("local_approval_credentials.credential_id")),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("challenge", name="uq_local_approval_challenges_value"),
        sa.CheckConstraint("kind IN ('REGISTER', 'LOGIN', 'APPROVE', 'ADD_KEY', 'REVOKE_KEY', 'RECOVERY')",
                           name="ck_local_approval_challenges_kind"),
        sa.CheckConstraint("expires_at > issued_at", name="ck_local_approval_challenges_window"),
        sa.CheckConstraint("used_at IS NULL OR used_at >= issued_at", name="ck_local_approval_challenges_use"),
    )


def downgrade() -> None:
    op.drop_table("local_approval_challenges")
    op.drop_table("local_approval_requests")
    op.drop_table("local_approval_sessions")
    op.drop_table("local_approval_credentials")
    op.drop_table("local_approval_actors")
    op.drop_table("local_approval_bootstrap")
