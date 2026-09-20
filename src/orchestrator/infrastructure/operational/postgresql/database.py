"""Sanitized construction of the operational PostgreSQL engine."""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from orchestrator.config.models import PostgreSQLConfig
from orchestrator.operational.ports.persistence import OperationalPersistenceError
from orchestrator.operational.ports.secrets import SecretResolver


def build_operational_engine(
    config: PostgreSQLConfig,
    resolver: SecretResolver,
) -> Engine:
    """Build a lazy engine without exposing resolved connection material."""
    try:
        resolved_secret = resolver.resolve(config.secret)
        return create_engine(
            config.target,
            pool_pre_ping=True,
            connect_args={"password": resolved_secret},
        )
    except Exception:
        raise OperationalPersistenceError(
            "operational database engine creation failed",
        ) from None
    finally:
        if "resolved_secret" in locals():
            resolved_secret = ""
