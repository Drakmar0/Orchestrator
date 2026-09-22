"""Add the infrastructure serialization key for readiness claims.

Revision ID: 0002_v01c_readiness_claim_locks
Revises: 0001_v01c_operational_core
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0002_v01c_readiness_claim_locks"
down_revision: Union[str, None] = "0001_v01c_operational_core"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "readiness_claim_locks",
        sa.Column("system_identity_id", sa.Uuid(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("system_identity_id", "worker_id"),
    )


def downgrade() -> None:
    op.drop_table("readiness_claim_locks")
