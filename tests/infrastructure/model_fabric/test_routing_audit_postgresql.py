"""Route decisions are durable, metadata-only facts."""

from __future__ import annotations

import importlib
from datetime import datetime, timezone
from uuid import UUID

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint
from sqlalchemy.dialects import postgresql

from orchestrator.model_fabric.contracts import (
    DataClassification,
    ModelErrorCode,
    ModelInvocationError,
    ModelSelection,
)
from orchestrator.model_fabric.routing_contracts import ModelRouteRecord, RouteReason


REQUEST_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
NOW = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)


def module():
    return importlib.import_module(
        "orchestrator.infrastructure.model_fabric.routing_audit_postgresql"
    )


def record() -> ModelRouteRecord:
    return ModelRouteRecord(
        request_id=REQUEST_ID,
        occurred_at=NOW,
        data_classification=DataClassification.PUBLIC,
        selection=ModelSelection(provider_id="ollama", model_id="qwen"),
        reason=RouteReason.LOCAL_SELECTED,
    )


class RecordingSession:
    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.statements = []
        self.commits = self.rollbacks = self.closes = 0

    def execute(self, statement) -> None:
        self.statements.append(statement)
        if self.failure is not None:
            raise self.failure

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closes += 1


def test_append_inserts_one_metadata_row_and_commits_before_returning() -> None:
    m = module()
    session = RecordingSession()
    m.PostgreSQLModelRouteAudit(lambda: session).append(record())
    assert (session.commits, session.rollbacks, session.closes) == (1, 0, 1)
    assert len(session.statements) == 1
    compiled = session.statements[0].compile(dialect=postgresql.dialect())
    assert str(compiled).startswith("INSERT INTO model_route_records")
    assert compiled.params == {
        "request_id": REQUEST_ID,
        "occurred_at": NOW,
        "data_classification": "PUBLIC",
        "provider_id": "ollama",
        "model_id": "qwen",
        "reason": "LOCAL_SELECTED",
    }


def test_append_failure_rolls_back_and_never_leaks_external_text() -> None:
    m = module()
    session = RecordingSession(RuntimeError("password=secret; raw INSERT"))
    with pytest.raises(ModelInvocationError) as failure:
        m.PostgreSQLModelRouteAudit(lambda: session).append(record())
    assert failure.value.code is ModelErrorCode.AUDIT_FAILURE
    assert "secret" not in str(failure.value)
    assert failure.value.__cause__ is None
    assert (session.commits, session.rollbacks, session.closes) == (0, 1, 1)


def test_route_table_is_unique_and_contains_no_message_or_secret() -> None:
    table = module().model_route_records
    assert {column.name for column in table.primary_key.columns} == {"request_id"}
    assert set(table.c.keys()) == {
        "request_id", "occurred_at", "data_classification", "provider_id",
        "model_id", "reason",
    }
    checks = " ".join(
        str(item.sqltext)
        for item in table.constraints
        if isinstance(item, CheckConstraint)
    )
    assert "LOCAL_SELECTED" in checks and "REMOTE_FREE_SELECTED" in checks
    assert "provider_id IS NULL" in checks and "model_id IS NULL" in checks


def test_route_migration_follows_invocation_migration() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    config = Config()
    config.set_main_option("script_location", str(root / "migrations"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_current_head() == "0007_v02c1b_local_approval"
    assert scripts.get_revision("0005_v02b_model_routes").down_revision == (
        "0004_v02a_model_invocations"
    )
