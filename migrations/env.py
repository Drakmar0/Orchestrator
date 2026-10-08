"""Alembic environment for the V0.1-C operational schema.

Administrative tooling only: startup and readiness never run migrations and
this module is never imported by the runtime. It consumes the Task 9 ORM
metadata for offline rendering and autogenerate comparison; the database URL
is resolved from configuration at invocation time and is never logged.
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from orchestrator.infrastructure.operational.postgresql.models import Base
from orchestrator.infrastructure.model_fabric.audit_postgresql import MODEL_AUDIT_METADATA
from orchestrator.infrastructure.model_fabric.routing_audit_postgresql import MODEL_ROUTE_METADATA
from orchestrator.infrastructure.authorization.postgresql import AUTHORIZATION_METADATA
from orchestrator.infrastructure.approval.postgresql import LOCAL_APPROVAL_METADATA

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = (
    Base.metadata, MODEL_AUDIT_METADATA, MODEL_ROUTE_METADATA,
    AUTHORIZATION_METADATA, LOCAL_APPROVAL_METADATA,
)


def _database_url() -> str:
    """Resolve the administrative URL; no DSN is stored or logged anywhere."""
    url = config.get_main_option("sqlalchemy.url")
    if not url:
        cmd_opts = getattr(config, "cmd_opts", None)
        for pair in getattr(cmd_opts, "x", None) or []:
            key, separator, value = str(pair).partition("=")
            if separator and key == "db_url" and value:
                return value
        raise SystemExit(
            "No operational database URL was provided. Run migrations "
            "administratively, e.g. `alembic -x db_url=<url> upgrade head`; "
            "the committed configuration intentionally carries no DSN."
        )
    return url


def run_migrations_offline() -> None:
    """Emit SQL without connecting, for reviewed administrative scripts."""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Connect with a null-pooled engine and apply the requested revision."""
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
