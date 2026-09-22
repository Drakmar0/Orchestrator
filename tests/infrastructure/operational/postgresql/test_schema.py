"""Tests for read-only PostgreSQL schema observation and compatibility."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.sql import Select

from orchestrator.operational.contracts import SchemaCompatibilityPolicy
from orchestrator.operational.ports.persistence import OperationalPersistenceError
from orchestrator.infrastructure.operational.postgresql.schema import (
    PostgreSQLSchemaRevisionReader,
    schema_is_compatible,
)


REQUIRED = "0002_v01c_readiness_claim_locks"


class FakeScalarResult:
    def __init__(self, heads: tuple[str, ...]) -> None:
        self._heads = heads

    def all(self) -> list[str]:
        return list(self._heads)


class FakeResult:
    def __init__(self, heads: tuple[str, ...]) -> None:
        self._heads = heads

    def scalars(self) -> FakeScalarResult:
        return FakeScalarResult(self._heads)


class FakeConnection:
    def __init__(self, heads: tuple[str, ...], error: Exception | None = None) -> None:
        self.heads = heads
        self.error = error
        self.statements: list[object] = []
        self.closed = False

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        del exc_type, exc, traceback
        self.closed = True

    def execute(self, statement: object) -> FakeResult:
        self.statements.append(statement)
        if self.error is not None:
            raise self.error
        return FakeResult(self.heads)


class FakeEngine:
    def __init__(
        self,
        heads: tuple[str, ...] = (),
        *,
        connect_error: Exception | None = None,
        read_error: Exception | None = None,
    ) -> None:
        self.connection = FakeConnection(heads, read_error)
        self.connect_error = connect_error

    def connect(self) -> FakeConnection:
        if self.connect_error is not None:
            raise self.connect_error
        return self.connection


@pytest.mark.parametrize(
    ("heads", "expected"),
    (
        ((), ()),
        ((REQUIRED,), (REQUIRED,)),
        (("0002_branch_b", "0001_branch_a"), ("0001_branch_a", "0002_branch_b")),
        ((REQUIRED, REQUIRED), (REQUIRED, REQUIRED)),
        (("different",), ("different",)),
    ),
)
def test_reader_observes_all_heads_in_lexical_order_without_deduplication(
    heads: tuple[str, ...],
    expected: tuple[str, ...],
) -> None:
    engine = FakeEngine(heads)

    assert PostgreSQLSchemaRevisionReader(engine).current_revision() == expected
    assert engine.connection.closed is True
    assert len(engine.connection.statements) == 1
    assert isinstance(engine.connection.statements[0], Select)


@pytest.mark.parametrize("stage", ("connect", "read"))
def test_reader_sanitizes_missing_table_driver_and_query_failures(stage: str) -> None:
    raw = SQLAlchemyError("password=exposed raw SELECT alembic_version")
    engine = FakeEngine(
        connect_error=raw if stage == "connect" else None,
        read_error=raw if stage == "read" else None,
    )

    with pytest.raises(OperationalPersistenceError) as captured:
        PostgreSQLSchemaRevisionReader(engine).current_revision()

    assert str(captured.value) == "operational schema revision read failed"
    assert "password" not in str(captured.value)
    assert "SELECT" not in str(captured.value)
    assert "alembic_version" not in str(captured.value)
    if stage == "read":
        assert engine.connection.closed is True


@pytest.mark.parametrize(
    ("current", "expected"),
    (
        ((), False),
        ((REQUIRED,), True),
        (("0001_v01c_operational_core",), False),
        (("different",), False),
        ((REQUIRED, "extra"), False),
        (("a", "b"), False),
        ((REQUIRED, REQUIRED), False),
    ),
)
def test_exact_revision_accepts_only_one_exact_head(
    current: tuple[str, ...],
    expected: bool,
) -> None:
    assert schema_is_compatible(
        REQUIRED,
        current,
        SchemaCompatibilityPolicy.EXACT_REVISION,
    ) is expected


def test_schema_adapter_never_migrates_or_repairs() -> None:
    source = Path(__file__).parents[4] / "src/orchestrator/infrastructure/operational/postgresql/schema.py"
    text = source.read_text(encoding="utf-8")
    assert "command.upgrade" not in text
    assert "create_all" not in text
    assert "repair" not in text.lower()
