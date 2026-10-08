"""Real PostgreSQL fixtures for the final V0.1-C integration gate.

The gate requires an administrative connection string in
``ORCHESTRATOR_TEST_POSTGRES_DSN``.  Every test session receives a uniquely
named temporary database, migrated explicitly to its gate revision and dropped during
fixture teardown.  No SQLite fallback or runtime auto-migration is used.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import NullPool


@dataclass(frozen=True, slots=True, repr=False)
class IsolatedPostgresDatabase:
    """A session-scoped, migrated database with no URL in its representation."""

    name: str
    url: URL = field(repr=False)
    engine: Engine = field(repr=False)

    def connect(self) -> Connection:
        return self.engine.connect()

    def current_revision(self) -> tuple[str, ...]:
        with self.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version"),
            ).scalar_one()
        return (revision,)


@dataclass(frozen=True, slots=True, repr=False)
class RestrictedPostgresRole:
    """Ephemeral login limited to the healthcheck relation."""

    name: str
    password: str = field(repr=False)
    url: URL = field(repr=False)


@pytest.fixture(scope="session")
def postgres_dsn() -> str:
    value = os.environ.get("ORCHESTRATOR_TEST_POSTGRES_DSN")
    if not value:
        pytest.fail(
            "ORCHESTRATOR_TEST_POSTGRES_DSN is required for the V0.1-C gate",
            pytrace=False,
        )
    return value


@pytest.fixture(scope="session")
def isolated_postgres_database(postgres_dsn: str) -> IsolatedPostgresDatabase:
    """Keep the V0.1-C gate on its own exact revision."""
    yield from _isolated_database(
        postgres_dsn,
        prefix="orch_v01c_test",
        revision="0003_v01c_operational_healthcheck",
    )


@pytest.fixture(scope="session")
def isolated_v02a_database(postgres_dsn: str) -> IsolatedPostgresDatabase:
    """Exercise the V0.2-A migration without changing the legacy gate."""
    yield from _isolated_database(
        postgres_dsn,
        prefix="orch_v02a_test",
        revision="0004_v02a_model_invocations",
    )


@pytest.fixture(scope="session")
def isolated_v02b_database(postgres_dsn: str) -> IsolatedPostgresDatabase:
    """Exercise the V0.2-B route migration at its exact revision."""
    yield from _isolated_database(
        postgres_dsn,
        prefix="orch_v02b_test",
        revision="0005_v02b_model_routes",
    )


@pytest.fixture(scope="session")
def isolated_v02c_database(postgres_dsn: str) -> IsolatedPostgresDatabase:
    """Exercise the V0.2-C1 authorization migration at its exact revision."""
    yield from _isolated_database(
        postgres_dsn,
        prefix="orch_v02c_test",
        revision="0006_v02c_action_grants",
    )


@pytest.fixture(scope="session")
def isolated_v02c1b_database(postgres_dsn: str) -> IsolatedPostgresDatabase:
    """Exercise local passkey approval at its exact revision."""
    yield from _isolated_database(
        postgres_dsn,
        prefix="orch_v02c1b_test",
        revision="0007_v02c1b_local_approval",
    )


def _isolated_database(
    postgres_dsn: str,
    *,
    prefix: str,
    revision: str,
) -> Iterator[IsolatedPostgresDatabase]:
    """Create, migrate, yield, and remove a uniquely named test database."""
    admin_url = make_url(postgres_dsn)
    database_name = f"{prefix}_{uuid4().hex}"
    database_url = admin_url.set(database=database_name)
    admin_engine = create_engine(admin_url, poolclass=NullPool)
    database_engine: Engine | None = None

    try:
        with admin_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT",
        ) as connection:
            quoted_name = admin_engine.dialect.identifier_preparer.quote(
                database_name,
            )
            connection.exec_driver_sql(f"CREATE DATABASE {quoted_name}")

        repository_root = Path(__file__).resolve().parents[3]
        alembic_config = Config(str(repository_root / "alembic.ini"))
        alembic_config.set_main_option(
            "sqlalchemy.url",
            database_url.render_as_string(hide_password=False).replace("%", "%%"),
        )
        command.upgrade(alembic_config, revision)

        database_engine = create_engine(database_url, poolclass=NullPool)
        yield IsolatedPostgresDatabase(
            name=database_name,
            url=database_url,
            engine=database_engine,
        )
    finally:
        if database_engine is not None:
            database_engine.dispose()
        try:
            with admin_engine.connect().execution_options(
                isolation_level="AUTOCOMMIT",
            ) as connection:
                connection.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) "
                        "FROM pg_stat_activity "
                        "WHERE datname = :database_name "
                        "AND pid <> pg_backend_pid()",
                    ),
                    {"database_name": database_name},
                )
                quoted_name = admin_engine.dialect.identifier_preparer.quote(
                    database_name,
                )
                connection.exec_driver_sql(f"DROP DATABASE IF EXISTS {quoted_name}")
        finally:
            admin_engine.dispose()


@pytest.fixture(scope="session")
def restricted_postgres_role(
    isolated_postgres_database: IsolatedPostgresDatabase,
    postgres_dsn: str,
) -> RestrictedPostgresRole:
    """Create a short-lived login with exactly the probe's table privileges."""
    database = isolated_postgres_database
    admin_url = make_url(postgres_dsn)
    role_name = f"orch_probe_{uuid4().hex[:16]}"
    role_password = secrets.token_urlsafe(36)
    admin_engine = create_engine(admin_url, poolclass=NullPool)
    quoted_role = admin_engine.dialect.identifier_preparer.quote(role_name)
    try:
        with admin_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT",
        ) as connection:
            connection.exec_driver_sql(
                f"CREATE ROLE {quoted_role} LOGIN PASSWORD '{role_password}'",
            )
        with database.engine.begin() as connection:
            connection.exec_driver_sql(
                f"GRANT USAGE ON SCHEMA orchestrator_healthcheck TO {quoted_role}",
            )
            connection.exec_driver_sql(
                "GRANT SELECT, INSERT ON TABLE "
                f"orchestrator_healthcheck.integrity_sentinels TO {quoted_role}",
            )
        yield RestrictedPostgresRole(
            name=role_name,
            password=role_password,
            url=database.url.set(username=role_name, password=role_password),
        )
    finally:
        try:
            with database.engine.begin() as connection:
                connection.exec_driver_sql(
                    "REVOKE ALL PRIVILEGES ON TABLE "
                    f"orchestrator_healthcheck.integrity_sentinels FROM {quoted_role}",
                )
                connection.exec_driver_sql(
                    "REVOKE ALL PRIVILEGES ON SCHEMA orchestrator_healthcheck "
                    f"FROM {quoted_role}",
                )
            with admin_engine.connect().execution_options(
                isolation_level="AUTOCOMMIT",
            ) as connection:
                connection.exec_driver_sql(f"DROP ROLE IF EXISTS {quoted_role}")
        finally:
            admin_engine.dispose()
