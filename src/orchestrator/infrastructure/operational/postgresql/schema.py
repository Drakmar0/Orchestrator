"""Read-only PostgreSQL schema observation and compatibility policy."""

from __future__ import annotations

from sqlalchemy import Column, MetaData, String, Table, select
from sqlalchemy.engine import Engine

from orchestrator.operational.contracts import SchemaCompatibilityPolicy
from orchestrator.operational.ports.persistence import OperationalPersistenceError


_METADATA = MetaData()
_ALEMBIC_VERSION = Table(
    "alembic_version",
    _METADATA,
    Column("version_num", String(32), nullable=False),
)


class PostgreSQLSchemaRevisionReader:
    """Observe all durable Alembic heads through one short read connection."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def current_revision(self) -> tuple[str, ...]:
        try:
            with self._engine.connect() as connection:
                observed = connection.execute(
                    select(_ALEMBIC_VERSION.c.version_num),
                ).scalars().all()
        except Exception:
            raise OperationalPersistenceError(
                "operational schema revision read failed",
            ) from None
        return tuple(sorted(observed))


def schema_is_compatible(
    required: str,
    current: tuple[str, ...],
    policy: SchemaCompatibilityPolicy,
) -> bool:
    """Apply the closed V0.1-C schema policy without changing database state."""
    return (
        policy is SchemaCompatibilityPolicy.EXACT_REVISION
        and current == (required,)
    )
