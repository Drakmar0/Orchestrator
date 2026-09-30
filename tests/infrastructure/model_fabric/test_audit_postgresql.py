"""Audit writes are short, append-only, and sanitized."""

from __future__ import annotations

import importlib
from datetime import datetime, timezone
from uuid import UUID

import pytest

from orchestrator.model_fabric.contracts import (
    DataClassification,
    ModelInvocationError,
    ModelInvocationRecord,
    ModelInvocationStatus,
    ModelLocality,
    ModelSelection,
)


REQUEST_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
NOW = datetime(2026, 9, 30, 12, 0, tzinfo=timezone.utc)


def audit_module():
    return importlib.import_module("orchestrator.infrastructure.model_fabric.audit_postgresql")


def started_record() -> ModelInvocationRecord:
    return ModelInvocationRecord(
        request_id=REQUEST_ID,
        sequence=0,
        status=ModelInvocationStatus.STARTED,
        occurred_at=NOW,
        selection=ModelSelection(provider_id="local", model_id="qwen"),
        locality=ModelLocality.LOCAL,
        data_classification=DataClassification.PUBLIC,
    )


class RecordingSession:
    def __init__(self, *, failure: Exception | None = None) -> None:
        self.failure = failure
        self.statements = []
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0

    def execute(self, statement):
        self.statements.append(statement)
        if self.failure:
            raise self.failure

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closes += 1


def test_append_uses_one_insert_commit_and_close() -> None:
    module = audit_module()
    session = RecordingSession()
    module.PostgreSQLModelAudit(lambda: session).append(started_record())
    assert len(session.statements) == 1
    sql = str(session.statements[0]).upper()
    assert sql.startswith("INSERT INTO MODEL_INVOCATION_RECORDS")
    assert "UPDATE" not in sql and "DELETE" not in sql
    assert (session.commits, session.rollbacks, session.closes) == (1, 0, 1)


def test_append_error_rolls_back_and_does_not_leak_driver_text() -> None:
    module = audit_module()
    session = RecordingSession(failure=RuntimeError("password=topsecret; INSERT raw SQL"))
    with pytest.raises(ModelInvocationError) as exc:
        module.PostgreSQLModelAudit(lambda: session).append(started_record())
    assert exc.value.code.value == "AUDIT_FAILURE"
    assert "topsecret" not in str(exc.value)
    assert "INSERT" not in str(exc.value)
    assert exc.value.__cause__ is None
    assert (session.commits, session.rollbacks, session.closes) == (0, 1, 1)


def test_audit_table_contains_metadata_only_and_composite_primary_key() -> None:
    module = audit_module()
    table = module.model_invocation_records
    names = set(table.c.keys())
    assert {column.name for column in table.primary_key.columns} == {
        "request_id",
        "sequence",
    }
    assert {
        "request_id",
        "sequence",
        "status",
        "occurred_at",
        "provider_id",
        "model_id",
        "data_classification",
        "cost_source",
    } <= names
    assert not names & {
        "messages",
        "prompt",
        "output_text",
        "secret",
        "headers",
        "body",
        "endpoint",
    }


def test_audit_migration_extends_only_the_current_head() -> None:
    from pathlib import Path

    from alembic.config import Config
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[3]
    config = Config()
    config.set_main_option("script_location", str(root / "migrations"))
    scripts = ScriptDirectory.from_config(config)
    revision = scripts.get_revision("0004_v02a_model_invocations")
    assert revision.down_revision == "0003_v01c_operational_healthcheck"
    assert scripts.get_current_head() == "0004_v02a_model_invocations"
