"""Live PostgreSQL migration and healthcheck privilege contract."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.pool import NullPool

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.infrastructure.operational.postgresql.models import integrity_sentinels
from orchestrator.infrastructure.operational.postgresql.integrity_probe import (
    PostgreSQLIntegrityProbe,
)
from orchestrator.operational.contracts.qualification import ProbeOutcome


NOW = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)


@pytest.mark.postgres_integration
def test_real_postgresql_is_migrated_to_the_exact_v01c_head(
    isolated_postgres_database,
) -> None:
    assert isolated_postgres_database.current_revision() == (
        "0003_v01c_operational_healthcheck",
    )


@pytest.mark.postgres_integration
def test_healthcheck_relation_has_exact_uuid_columns_and_primary_key(
    isolated_postgres_database,
) -> None:
    with isolated_postgres_database.connect() as connection:
        columns = connection.execute(
            text(
                "SELECT column_name, data_type, is_nullable, ordinal_position "
                "FROM information_schema.columns "
                "WHERE table_schema = 'orchestrator_healthcheck' "
                "AND table_name = 'integrity_sentinels' "
                "ORDER BY ordinal_position",
            ),
        ).all()
        primary_key_columns = connection.execute(
            text(
                "SELECT attribute.attname "
                "FROM pg_catalog.pg_constraint AS constraint_row "
                "JOIN pg_catalog.pg_class AS relation "
                "ON relation.oid = constraint_row.conrelid "
                "JOIN pg_catalog.pg_namespace AS namespace "
                "ON namespace.oid = relation.relnamespace "
                "JOIN LATERAL unnest(constraint_row.conkey) WITH ORDINALITY "
                "AS key_column(attnum, position) ON TRUE "
                "JOIN pg_catalog.pg_attribute AS attribute "
                "ON attribute.attrelid = relation.oid "
                "AND attribute.attnum = key_column.attnum "
                "WHERE constraint_row.contype = 'p' "
                "AND namespace.nspname = 'orchestrator_healthcheck' "
                "AND relation.relname = 'integrity_sentinels' "
                "ORDER BY key_column.position",
            ),
        ).scalars().all()

    assert [tuple(column) for column in columns] == [
        ("sentinel_id", "uuid", "NO", 1),
        ("sentinel_value", "uuid", "NO", 2),
    ]
    assert primary_key_columns == ["sentinel_id"]


@pytest.mark.postgres_integration
def test_runtime_role_has_only_required_healthcheck_privileges(
    isolated_postgres_database,
    restricted_postgres_role,
) -> None:
    with isolated_postgres_database.connect() as connection:
        privileges = connection.execute(
            text(
                "SELECT "
                "has_schema_privilege(:role_name, 'orchestrator_healthcheck', 'USAGE'), "
                "has_schema_privilege(:role_name, 'orchestrator_healthcheck', 'CREATE'), "
                "has_table_privilege(:role_name, "
                "'orchestrator_healthcheck.integrity_sentinels', 'SELECT'), "
                "has_table_privilege(:role_name, "
                "'orchestrator_healthcheck.integrity_sentinels', 'INSERT'), "
                "has_table_privilege(:role_name, "
                "'orchestrator_healthcheck.integrity_sentinels', 'UPDATE'), "
                "has_table_privilege(:role_name, "
                "'orchestrator_healthcheck.integrity_sentinels', 'DELETE'), "
                "has_table_privilege(:role_name, "
                "'orchestrator_healthcheck.integrity_sentinels', 'TRUNCATE'), "
                "has_table_privilege(:role_name, 'capability_records', 'SELECT'), "
                "EXISTS ("
                "SELECT 1 FROM pg_catalog.pg_class AS relation "
                "JOIN pg_catalog.pg_namespace AS namespace "
                "ON namespace.oid = relation.relnamespace "
                "JOIN pg_catalog.pg_roles AS owner "
                "ON owner.oid = relation.relowner "
                "WHERE namespace.nspname = 'orchestrator_healthcheck' "
                "AND relation.relname = 'integrity_sentinels' "
                "AND owner.rolname = :role_name)"
            ),
            {"role_name": restricted_postgres_role.name},
        ).one()

    assert tuple(privileges) == (
        True,   # USAGE on the healthcheck schema
        False,  # no CREATE on the healthcheck schema
        True,   # SELECT the sentinel relation
        True,   # INSERT sentinels
        False,  # no UPDATE
        False,  # no DELETE
        False,  # no TRUNCATE
        False,  # no access to operational capability data
        False,  # not owner of the relation
    )


@pytest.mark.postgres_integration
def test_real_integrity_probe_uses_two_connections_and_leaves_no_sentinel(
    isolated_postgres_database,
    restricted_postgres_role,
) -> None:
    role_engine = create_engine(restricted_postgres_role.url, poolclass=NullPool)
    opened = []
    identifiers = iter((
        UUID("00000000-0000-0000-0000-000000003201"),
        UUID("00000000-0000-0000-0000-000000003202"),
    ))

    def open_connection():
        connection = role_engine.connect()
        opened.append(connection)
        return connection

    try:
        probe = PostgreSQLIntegrityProbe(
            open_connection,
            lambda: NOW,
            lambda: next(identifiers),
        )
        result = probe.run(
            worker_id=UUID("00000000-0000-0000-0000-000000003203"),
            provider_reference="task31-postgres",
        )
        assert result.outcome is ProbeOutcome.PASS
        assert result.normalized_value == "postgresql-integrity-ok"
        assert len(opened) == 2
        assert opened[0] is not opened[1]
        assert all(connection.closed for connection in opened)
        assert all(
            evidence.source == "postgresql_integrity_probe"
            and evidence.key == "postgresql.integrity"
            and evidence.output_digest is None
            and all(
                item == ProvenanceEntry(
                    key="source",
                    value="orchestrator.postgresql_integrity_probe",
                )
                for item in evidence.provenance
            )
            for evidence in result.evidence
        )
        assert result.probe_result_id == UUID(
            "00000000-0000-0000-0000-000000003201",
        )
        with isolated_postgres_database.connect() as connection:
            remaining = connection.execute(
                select(func.count()).select_from(integrity_sentinels),
            ).scalar_one()
        assert remaining == 0
    finally:
        role_engine.dispose()
