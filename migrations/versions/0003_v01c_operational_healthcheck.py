"""Add the PostgreSQL integrity healthcheck relation.

Revision ID: 0003_v01c_operational_healthcheck
Revises: 0002_v01c_readiness_claim_locks
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0003_v01c_operational_healthcheck"
down_revision: Union[str, None] = "0002_v01c_readiness_claim_locks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

HEALTHCHECK_SCHEMA = "orchestrator_healthcheck"
SENTINELS_TABLE = "integrity_sentinels"


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA {HEALTHCHECK_SCHEMA}")
    op.create_table(
        SENTINELS_TABLE,
        sa.Column("sentinel_id", sa.Uuid(), nullable=False),
        sa.Column("sentinel_value", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("sentinel_id"),
        schema=HEALTHCHECK_SCHEMA,
    )


def downgrade() -> None:
    op.drop_table(SENTINELS_TABLE, schema=HEALTHCHECK_SCHEMA)
    op.execute(f"DROP SCHEMA {HEALTHCHECK_SCHEMA}")
