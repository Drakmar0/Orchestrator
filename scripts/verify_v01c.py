"""Run the final V0.1-C regression and live PostgreSQL verification gates."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_REVISION = "0003_v01c_operational_healthcheck"


def verify_database_state(dsn: str) -> bool:
    """Verify a throwaway migrated database and remove it without URL output."""
    admin_url = make_url(dsn)
    database_name = f"orch_v01c_verify_{uuid4().hex}"
    database_url: URL = admin_url.set(database=database_name)
    admin_engine = create_engine(admin_url, poolclass=NullPool)
    database_engine = None
    passed = False
    try:
        with admin_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT",
        ) as connection:
            quoted_name = admin_engine.dialect.identifier_preparer.quote(
                database_name,
            )
            connection.exec_driver_sql(f"CREATE DATABASE {quoted_name}")

        alembic_config = Config(str(ROOT / "alembic.ini"))
        alembic_config.set_main_option(
            "sqlalchemy.url",
            database_url.render_as_string(hide_password=False).replace("%", "%%"),
        )
        command.upgrade(alembic_config, "head")
        database_engine = create_engine(database_url, poolclass=NullPool)
        with database_engine.connect() as connection:
            revisions = tuple(connection.execute(
                text("SELECT version_num FROM alembic_version ORDER BY version_num"),
            ).scalars())
            remaining_sentinels = connection.execute(
                text("SELECT count(*) FROM orchestrator_healthcheck.integrity_sentinels"),
            ).scalar_one()
        passed = revisions == (EXPECTED_REVISION,) and remaining_sentinels == 0
    except Exception:
        passed = False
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
                connection.exec_driver_sql(
                    f"DROP DATABASE IF EXISTS {quoted_name}",
                )
        except Exception:
            passed = False
        finally:
            admin_engine.dispose()
    return passed


def main() -> int:
    dsn = os.environ.get("ORCHESTRATOR_TEST_POSTGRES_DSN")
    if not dsn:
        print("Required test database is not configured.", file=sys.stderr)
        return 2

    commands = (
        (
            sys.executable,
            "-m", "pytest", "-q", "-m", "not postgres_integration",
            "-p", "no:cacheprovider",
        ),
        (
            sys.executable,
            "-m", "pytest",
            "tests/integration/postgresql",
            "tests/integration/test_v01c_two_boot_ready.py",
            "tests/integration/test_v01c_failure_injection.py",
            "-q", "-m", "postgres_integration", "-p", "no:cacheprovider",
        ),
    )
    temp_root = Path(tempfile.gettempdir()) / f"orch_v01c_verify_{uuid4().hex}"
    temp_root.mkdir(parents=True)
    for index, command in enumerate(commands):
        result = subprocess.run(
            (*command, "--basetemp", str(temp_root / str(index))),
            cwd=ROOT,
            check=False,
        )
        if result.returncode:
            return result.returncode

    if not verify_database_state(dsn):
        print("Database revision or integrity-probe cleanup check failed.", file=sys.stderr)
        return 1

    print("V0.1-C verification gates passed; database is migrated and clean.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
