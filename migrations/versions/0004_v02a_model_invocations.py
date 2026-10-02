"""Add durable append-only model invocation facts.

Revision ID: 0004_v02a_model_invocations
Revises: 0003_v01c_operational_healthcheck
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0004_v02a_model_invocations"
down_revision: Union[str, None] = "0003_v01c_operational_healthcheck"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "model_invocation_records",
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.SmallInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_id", sa.String(), nullable=False),
        sa.Column("model_id", sa.String(), nullable=False),
        sa.Column("locality", sa.String(8)),
        sa.Column("data_classification", sa.String(8), nullable=False),
        sa.Column("reported_version", sa.String()),
        sa.Column("error_code", sa.String(40)),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("total_tokens", sa.Integer()),
        sa.Column("cost_source", sa.String(24), nullable=False),
        sa.Column("cost_amount", sa.Numeric(asdecimal=True)),
        sa.Column("cost_currency", sa.String(3)),
        sa.PrimaryKeyConstraint("request_id", "sequence"),
        sa.CheckConstraint(
            "(sequence = 0 AND status IN ('DENIED', 'STARTED')) OR "
            "(sequence = 1 AND status IN ('SUCCEEDED', 'FAILED'))",
            name="ck_model_invocation_sequence_status",
        ),
        sa.CheckConstraint(
            "(status IN ('DENIED', 'FAILED') AND error_code IS NOT NULL) OR "
            "(status IN ('STARTED', 'SUCCEEDED') AND error_code IS NULL)",
            name="ck_model_invocation_error_code",
        ),
    )


def downgrade() -> None:
    op.drop_table("model_invocation_records")
