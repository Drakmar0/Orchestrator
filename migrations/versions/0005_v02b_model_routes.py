"""Add append-only model routing decisions.

Revision ID: 0005_v02b_model_routes
Revises: 0004_v02a_model_invocations
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0005_v02b_model_routes"
down_revision: Union[str, None] = "0004_v02a_model_invocations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "model_route_records",
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("data_classification", sa.String(8), nullable=False),
        sa.Column("provider_id", sa.String()),
        sa.Column("model_id", sa.String()),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.PrimaryKeyConstraint("request_id"),
        sa.CheckConstraint(
            "(reason IN ('LOCAL_SELECTED', 'REMOTE_FREE_SELECTED') "
            "AND provider_id IS NOT NULL AND model_id IS NOT NULL) OR "
            "(reason NOT IN ('LOCAL_SELECTED', 'REMOTE_FREE_SELECTED') "
            "AND provider_id IS NULL AND model_id IS NULL)",
            name="ck_model_route_selection_reason",
        ),
    )


def downgrade() -> None:
    op.drop_table("model_route_records")
