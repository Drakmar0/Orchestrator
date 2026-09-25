"""Contract tests for Task 19 Phase B: the PostgreSQL rollback integrity probe.

The probe runs against a scripted SQLAlchemy ``Connection`` double that records
semantic statements, honours explicit ``rollback()``/``close()`` and can
simulate a broken rollback. The pinned contract: exactly two clock calls and two
UUID calls per returned result, ``sentinel_id == probe_result_id``, a private
``sentinel_value``, two fresh independent connections, ``SET LOCAL
statement_timeout = 10000`` in both transactions, explicit begin/rollback/close
without any commit, only the ``orchestrator_healthcheck.integrity_sentinels``
relation, independent confirmation requiring zero surviving rows, exact SQLSTATE
classification, exact cleanup-failure precedence, exact evidence and provenance,
and no SQL, DSN, credential, raw response, exception text or sentinel leakage.
"""

from __future__ import annotations

import ast
import inspect
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.contracts.qualification import (
    ProbeFailureCode,
    ProbeOutcome,
)


NOW = datetime(2026, 9, 21, 9, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 9, 21, 9, 0, 1, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000981")
PROBE_RESULT_ID = UUID("00000000-0000-0000-0000-000000000982")
SENTINEL_VALUE = UUID("00000000-0000-0000-0000-000000000983")
OTHER_VALUE = UUID("00000000-0000-0000-0000-000000000984")
CONCURRENT_RESULT_A = UUID("00000000-0000-0000-0000-000000000985")
CONCURRENT_VALUE_A = UUID("00000000-0000-0000-0000-000000000986")
CONCURRENT_RESULT_B = UUID("00000000-0000-0000-0000-000000000987")
CONCURRENT_VALUE_B = UUID("00000000-0000-0000-0000-000000000988")
PROVIDER_REFERENCE = "sha256:" + "e" * 64

TABLE_SQL = "ORCHESTRATOR_HEALTHCHECK.INTEGRITY_SENTINELS"
TIMEOUT_SQL = "SET LOCAL STATEMENT_TIMEOUT = 10000"

DIAG_TRANSACTION = "postgresql integrity transaction could not start"
DIAG_WRITE = "postgresql integrity sentinel write failed"
DIAG_READ = "postgresql integrity sentinel read failed"
DIAG_VERIFICATION = "postgresql integrity sentinel verification failed"
DIAG_ROLLBACK = "postgresql integrity rollback failed"
DIAG_CONFIRMATION = "postgresql integrity rollback confirmation failed"
DIAG_CLOSE = "postgresql integrity connection close failed"
DIAG_TIMEOUT = "postgresql integrity probe timed out"
DIAG_PERMISSION = "postgresql integrity permission denied"
DIAG_UNEXPECTED = "postgresql integrity probe failed"
CLOCK_ERROR = "postgresql integrity probe clock moved backwards"

DSN = "postgresql+psycopg://orchestrator:task19-secret@db.example/orchestrator"
SECRET_TEXT = "task19-secret"

_DIALECT = postgresql.dialect()


class _Echo:
    pass


_ECHO = _Echo()
_MISSING = _Echo()


def _normalized_sql(statement: Any) -> str:
    compiled = str(statement.compile(dialect=_DIALECT))
    return " ".join(compiled.replace('"', "").split()).upper()


def _bound_parameters(statement: Any) -> dict[str, Any]:
    return dict(statement.compile(dialect=_DIALECT).params)


class _Sequencer:
    def __init__(self, values: list[Any]) -> None:
        self._values = list(values)
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        if not self._values:
            raise AssertionError("unexpected extra lifecycle call")
        return self._values.pop(0)


class _FakeResult:
    def __init__(self, rows: tuple[tuple[Any, ...], ...]) -> None:
        self._rows = rows

    def first(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def one_or_none(self) -> tuple[Any, ...] | None:
        return self.first()

    def scalar_one_or_none(self) -> Any | None:
        return self._rows[0][0] if self._rows else None

    def scalar_one(self) -> Any:
        if not self._rows:
            raise AssertionError("scalar_one on empty result")
        return self._rows[0][0]

    def all(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def __iter__(self) -> Any:
        return iter(self._rows)


class _Event:
    __slots__ = ("action", "role", "sql")

    def __init__(self, role: int, action: str, sql: str | None) -> None:
        self.role = role
        self.action = action
        self.sql = sql

    def __repr__(self) -> str:
        return f"_Event(role={self.role}, action={self.action}, sql={self.sql})"


class _FakeConnection:
    def __init__(self, database: _FakeDatabase, role: int) -> None:
        self._database = database
        self.role = role
        self.pending: dict[str, Any] | None = None

    def begin(self) -> None:
        self._database.record(self.role, "begin", None)
        self._database.scripted(self.role, "begin", None)

    def execute(self, statement: Any, *args: Any, **kwargs: Any) -> _FakeResult:
        del args, kwargs
        rendered = _normalized_sql(statement)
        self._database.record(self.role, "execute", rendered)
        self._database.scripted(self.role, "execute", rendered)
        return self._database.respond(self, rendered, _bound_parameters(statement))

    def rollback(self) -> None:
        self._database.record(self.role, "rollback", None)
        self._database.scripted(self.role, "rollback", None)
        if not self._database.rollback_is_noop:
            self.pending = None

    def close(self) -> None:
        self._database.record(self.role, "close", None)
        self._database.scripted(self.role, "close", None)


class _FakeDatabase:
    def __init__(
        self,
        *,
        commit_broken: bool = False,
        primary_read_value: Any = _ECHO,
        barrier: threading.Barrier | None = None,
    ) -> None:
        self.events: list[_Event] = []
        self.connections: list[_FakeConnection] = []
        self.primary_writes: list[dict[str, Any]] = []
        self.committed: dict[UUID, UUID] = {}
        self.rollback_is_noop = commit_broken
        self.primary_read_value = primary_read_value
        self.open_errors: dict[int, BaseException] = {}
        self.bad_connections: dict[int, Any] = {}
        self._failures: list[tuple[int, str, str, BaseException]] = []
        self._barrier = barrier
        self._lock = threading.Lock()

    def record(self, role: int, action: str, sql: str | None) -> None:
        with self._lock:
            self.events.append(_Event(role, action, sql))

    def scripted(self, role: int, action: str, sql: str | None) -> None:
        for index, (f_role, f_action, needle, error) in enumerate(self._failures):
            if f_role != role or f_action != action:
                continue
            if needle and (sql is None or needle.upper() not in sql):
                continue
            del self._failures[index]
            raise error

    def fail(
        self,
        role: int,
        action: str,
        needle: str,
        error: BaseException,
    ) -> None:
        self._failures.append((role, action, needle, error))

    def open(self) -> Any:
        role = len(self.connections)
        self.record(role, "open", None)
        error = self.open_errors.pop(role, None)
        if error is not None:
            raise error
        if role in self.bad_connections:
            return self.bad_connections.pop(role)
        connection = _FakeConnection(self, role)
        with self._lock:
            self.connections.append(connection)
        return connection

    def respond(
        self,
        connection: _FakeConnection,
        rendered: str,
        params: dict[str, Any],
    ) -> _FakeResult:
        if rendered.startswith("SET LOCAL"):
            return _FakeResult(())
        if rendered.startswith("INSERT"):
            with self._lock:
                self.primary_writes.append(dict(params))
                if self.rollback_is_noop:
                    self.committed[params["sentinel_id"]] = params["sentinel_value"]
            connection.pending = dict(params)
            if self._barrier is not None:
                self._barrier.wait(timeout=20)
            return _FakeResult(())
        if rendered.startswith("SELECT 1"):
            if params.get("sentinel_id_1", params.get("sentinel_id")) in (
                self.committed
            ):
                return _FakeResult(((1,),))
            return _FakeResult(())
        if rendered.startswith("SELECT"):
            if self.primary_read_value is _MISSING:
                return _FakeResult(())
            if self.primary_read_value is _ECHO:
                pending = connection.pending
                if pending is None:
                    return _FakeResult(())
                return _FakeResult(((pending["sentinel_value"],),))
            return _FakeResult(((self.primary_read_value,),))
        raise AssertionError(f"unexpected statement rendered as {rendered}")


class _SqlstateError(Exception):
    def __init__(self, sqlstate: str, message: str) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


def _db_error(sqlstate: str = "08006") -> _SqlstateError:
    return _SqlstateError(sqlstate, f"driver failure exposing {DSN} and {SECRET_TEXT}")


def _timeout_error() -> _SqlstateError:
    return _SqlstateError("57014", "canceling statement due to statement timeout")


def _permission_error() -> _SqlstateError:
    return _SqlstateError("42501", f"permission denied for relation {SECRET_TEXT}")


class _Run:
    def __init__(self, result: Any, clock: _Sequencer, uuids: _Sequencer) -> None:
        self.result = result
        self.clock = clock
        self.uuids = uuids


def _run_probe(
    probe_module: ModuleType,
    database: _FakeDatabase,
    *,
    clock: _Sequencer | None = None,
    uuids: _Sequencer | None = None,
) -> _Run:
    clock = clock if clock is not None else _Sequencer([NOW, LATER])
    uuids = (
        uuids
        if uuids is not None
        else _Sequencer([PROBE_RESULT_ID, SENTINEL_VALUE])
    )
    probe = probe_module.PostgreSQLIntegrityProbe(
        database.open,
        clock,
        uuids,
    )
    result = probe.run(
        worker_id=WORKER_ID,
        provider_reference=PROVIDER_REFERENCE,
    )
    return _Run(result, clock, uuids)


def _executed(database: _FakeDatabase) -> list[str]:
    return [event.sql for event in database.events if event.action == "execute"]


def _executed_for_role(database: _FakeDatabase, role: int) -> list[str]:
    return [
        event.sql
        for event in database.events
        if event.action == "execute" and event.role == role
    ]


def _actions(database: _FakeDatabase, role: int) -> list[str]:
    return [event.action for event in database.events if event.role == role]


def _evidence(result: Any) -> EvidenceEntry:
    assert len(result.evidence) == 1
    return result.evidence[0]


@pytest.fixture(scope="module")
def probe_module() -> ModuleType:
    from orchestrator.infrastructure.operational.postgresql import integrity_probe

    return integrity_probe


def test_constructor_requires_all_three_dependencies_without_defaults(
    probe_module: ModuleType,
) -> None:
    parameters = inspect.signature(
        probe_module.PostgreSQLIntegrityProbe.__init__
    ).parameters
    assert list(parameters) == ["self", "connection_factory", "clock", "uuid_factory"]
    assert all(
        parameters[name].default is inspect.Parameter.empty
        for name in ("connection_factory", "clock", "uuid_factory")
    )
    run_parameters = inspect.signature(probe_module.PostgreSQLIntegrityProbe.run)
    assert list(run_parameters.parameters) == [
        "self",
        "worker_id",
        "provider_reference",
    ]
    for name in ("worker_id", "provider_reference"):
        assert (
            run_parameters.parameters[name].kind
            is inspect.Parameter.KEYWORD_ONLY
        )
    for forbidden in ("dsn", "password", "secret", "timeout", "session"):
        assert forbidden not in {name.lower() for name in parameters}
    assert issubclass(probe_module.PostgreSQLIntegrityProbeError, RuntimeError)


def test_pass_returns_pass_result_with_two_clocks_two_uuids_and_private_sentinel(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()

    run = _run_probe(probe_module, database)

    result = run.result
    assert result.outcome is ProbeOutcome.PASS
    assert result.failure_code is None
    assert result.normalized_value == "postgresql-integrity-ok"
    assert result.started_at == NOW
    assert result.completed_at == LATER
    assert result.worker_id == WORKER_ID
    assert result.provider_reference == PROVIDER_REFERENCE
    assert result.probe_result_id == PROBE_RESULT_ID
    assert run.clock.calls == 2
    assert run.uuids.calls == 2
    assert database.primary_writes[0]["sentinel_id"] == result.probe_result_id
    assert database.primary_writes[0]["sentinel_value"] == SENTINEL_VALUE
    assert database.primary_writes[0]["sentinel_value"] != result.probe_result_id
    assert str(SENTINEL_VALUE) not in result.model_dump_json()
    assert run.uuids._values == []


def test_pass_uses_two_fresh_connections_with_exact_statement_order(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()

    _run_probe(probe_module, database)

    assert len(database.connections) == 2
    first, second = database.connections
    assert first is not second
    assert _actions(database, first.role) == [
        "open",
        "begin",
        "execute",
        "execute",
        "execute",
        "rollback",
        "close",
    ]
    assert _actions(database, second.role) == [
        "open",
        "begin",
        "execute",
        "execute",
        "rollback",
        "close",
    ]
    roles = [event.role for event in database.events]
    assert roles == [first.role] * 7 + [second.role] * 6
    primary_executed = _executed_for_role(database, first.role)
    assert primary_executed[0] == TIMEOUT_SQL
    assert primary_executed[1].startswith("INSERT INTO " + TABLE_SQL)
    assert primary_executed[2].startswith("SELECT " + TABLE_SQL + ".SENTINEL_VALUE")
    confirmation_executed = _executed_for_role(database, second.role)
    assert confirmation_executed[0] == TIMEOUT_SQL
    assert confirmation_executed[1].startswith("SELECT 1")


def test_both_transactions_apply_the_ten_second_local_timeout(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()

    _run_probe(probe_module, database)

    executed = _executed(database)
    timeouts = [sql for sql in executed if sql is not None and sql.startswith("SET")]
    assert timeouts == [TIMEOUT_SQL, TIMEOUT_SQL]
    assert [event.action for event in database.events].count("begin") == 2
    assert [event.action for event in database.events].count("rollback") == 2
    assert [event.action for event in database.events].count("close") == 2


def test_insert_targets_only_the_healthcheck_relation_with_both_columns(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()

    _run_probe(probe_module, database)

    executed = _executed(database)
    insert_sql = next(sql for sql in executed if sql.startswith("INSERT"))
    assert insert_sql.startswith("INSERT INTO " + TABLE_SQL + " (")
    assert "SENTINEL_ID" in insert_sql
    assert "SENTINEL_VALUE" in insert_sql
    for sql in executed:
        assert TABLE_SQL in sql or sql == TIMEOUT_SQL


def test_primary_read_selects_sentinel_value_by_primary_key(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()

    _run_probe(probe_module, database)

    read_sql = next(
        sql
        for sql in _executed(database)
        if sql.startswith("SELECT") and "SENTINEL_VALUE" in sql
    )
    assert read_sql.startswith("SELECT " + TABLE_SQL + ".SENTINEL_VALUE")
    assert "FROM " + TABLE_SQL + " WHERE" in read_sql
    assert "INTEGRITY_SENTINELS.SENTINEL_ID =" in read_sql
    assert "SENTINEL_VALUE =" not in read_sql


def test_confirmation_selects_constant_one_by_primary_key_and_requires_zero_rows(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()

    _run_probe(probe_module, database)

    confirmation_sql = next(
        sql for sql in _executed(database) if sql.startswith("SELECT 1")
    )
    assert confirmation_sql.startswith("SELECT 1 FROM " + TABLE_SQL + " WHERE")
    assert "SENTINEL_ID =" in confirmation_sql
    assert "SENTINEL_VALUE" not in confirmation_sql


def test_no_path_commits_deletes_updates_truncates_or_touches_other_tables(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()

    _run_probe(probe_module, database)

    for sql in _executed(database):
        assert sql is not None
        head = sql.split(" ")[0]
        assert head in {"SET", "INSERT", "SELECT"}
        for forbidden in ("COMMIT", "DELETE", "UPDATE", "TRUNCATE", "DROP", "ALTER"):
            assert forbidden not in sql
        if head != "SET":
            assert TABLE_SQL in sql


def test_module_source_contains_only_permitted_sql_and_no_schema_management(
    probe_module: ModuleType,
) -> None:
    source = Path(probe_module.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "commit(",
        "COMMIT",
        "delete(",
        "DELETE",
        "update(",
        "UPDATE",
        "TRUNCATE",
        "truncate",
        "DROP",
        "drop(",
        "ALTER",
        "create_all",
        "create_engine",
        "command.upgrade",
        "alembic",
        "GRANT",
        "password",
        "dsn",
    ):
        assert forbidden not in source
    assert source.count("text(") == 1

    forbidden_heads = (
        "SELECT",
        "INSERT",
        "UPDATE",
        "DELETE",
        "TRUNCATE",
        "CREATE",
        "DROP",
        "ALTER",
        "GRANT",
        "REVOKE",
        "COMMIT",
    )
    set_clauses: list[str] = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        candidate = " ".join(node.value.replace('"', "").split()).upper()
        if candidate.startswith("SET"):
            set_clauses.append(candidate)
        head = candidate.split(" ")[0]
        if head in forbidden_heads and len(candidate) > len(head):
            raise AssertionError(f"forbidden SQL literal in source: {candidate}")
    assert set_clauses == [TIMEOUT_SQL]


@pytest.mark.parametrize(
    ("role", "action", "needle", "error_kind", "outcome", "failure_code", "diagnostic"),
    (
        pytest.param(
            0,
            "begin",
            "",
            "generic",
            ProbeOutcome.ERROR,
            ProbeFailureCode.PROBE_EXECUTION_FAILED,
            DIAG_TRANSACTION,
            id="primary-begin",
        ),
        pytest.param(
            0,
            "execute",
            "SET LOCAL",
            "timeout",
            ProbeOutcome.TIMEOUT,
            ProbeFailureCode.TIMEOUT,
            DIAG_TIMEOUT,
            id="timeout-begin",
        ),
        pytest.param(
            0,
            "execute",
            "SET LOCAL",
            "permission",
            ProbeOutcome.ERROR,
            ProbeFailureCode.PERMISSION_DENIED,
            DIAG_PERMISSION,
            id="permission-begin",
        ),
        pytest.param(
            0,
            "execute",
            "INSERT INTO",
            "generic",
            ProbeOutcome.ERROR,
            ProbeFailureCode.PROBE_EXECUTION_FAILED,
            DIAG_WRITE,
            id="primary-write",
        ),
        pytest.param(
            0,
            "execute",
            "INSERT INTO",
            "timeout",
            ProbeOutcome.TIMEOUT,
            ProbeFailureCode.TIMEOUT,
            DIAG_TIMEOUT,
            id="timeout-write",
        ),
        pytest.param(
            0,
            "execute",
            "INSERT INTO",
            "permission",
            ProbeOutcome.ERROR,
            ProbeFailureCode.PERMISSION_DENIED,
            DIAG_PERMISSION,
            id="permission-write",
        ),
        pytest.param(
            0,
            "execute",
            "SENTINEL_VALUE FROM",
            "generic",
            ProbeOutcome.ERROR,
            ProbeFailureCode.PROBE_EXECUTION_FAILED,
            DIAG_READ,
            id="primary-read",
        ),
        pytest.param(
            0,
            "execute",
            "SENTINEL_VALUE FROM",
            "timeout",
            ProbeOutcome.TIMEOUT,
            ProbeFailureCode.TIMEOUT,
            DIAG_TIMEOUT,
            id="timeout-read",
        ),
        pytest.param(
            0,
            "execute",
            "SENTINEL_VALUE FROM",
            "permission",
            ProbeOutcome.ERROR,
            ProbeFailureCode.PERMISSION_DENIED,
            DIAG_PERMISSION,
            id="permission-read",
        ),
    ),
)
def test_primary_phase_failures_use_the_exact_matrix(
    probe_module: ModuleType,
    role: int,
    action: str,
    needle: str,
    error_kind: str,
    outcome: ProbeOutcome,
    failure_code: ProbeFailureCode,
    diagnostic: str,
) -> None:
    errors = {
        "generic": _db_error,
        "timeout": _timeout_error,
        "permission": _permission_error,
    }
    database = _FakeDatabase()
    database.fail(role, action, needle, errors[error_kind]())

    run = _run_probe(probe_module, database)

    result = run.result
    assert result.outcome is outcome
    assert result.failure_code is failure_code
    assert result.normalized_value is None
    assert _evidence(result).diagnostic_excerpt == diagnostic
    assert run.clock.calls == 2
    assert run.uuids.calls == 2
    assert [event.action for event in database.events].count("close") == 1
    if action == "begin":
        assert [event.action for event in database.events].count("rollback") == 0
    else:
        assert [event.action for event in database.events].count("rollback") == 1


def test_primary_write_failure_still_rolls_back_and_closes(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    database.fail(0, "execute", "INSERT", _db_error())

    _run_probe(probe_module, database)

    assert _actions(database, 0) == [
        "open",
        "begin",
        "execute",
        "execute",
        "rollback",
        "close",
    ]
    assert all(event.role == 0 for event in database.events)


def test_primary_begin_failure_closes_the_primary_connection(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    database.fail(0, "begin", "", _db_error())

    result = _run_probe(probe_module, database).result

    assert _actions(database, 0) == ["open", "begin", "close"]
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert _evidence(result).diagnostic_excerpt == DIAG_TRANSACTION


def test_primary_open_failure_is_classified_and_sanitized(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    database.open_errors[0] = _db_error()

    result = _run_probe(probe_module, database).result

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert _evidence(result).diagnostic_excerpt == DIAG_TRANSACTION
    assert database.connections == []
    assert SECRET_TEXT not in result.model_dump_json()


def test_unexpected_failure_is_sanitized_with_the_generic_diagnostic(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    database.bad_connections[0] = object()

    result = _run_probe(probe_module, database).result

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert _evidence(result).diagnostic_excerpt == DIAG_UNEXPECTED
    assert SECRET_TEXT not in result.model_dump_json()


def test_value_mismatch_is_fail_invalid_output_after_rollback(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase(primary_read_value=OTHER_VALUE)

    run = _run_probe(probe_module, database)

    result = run.result
    assert result.outcome is ProbeOutcome.FAIL
    assert result.failure_code is ProbeFailureCode.INVALID_OUTPUT
    assert result.normalized_value is None
    assert _evidence(result).diagnostic_excerpt == DIAG_VERIFICATION
    assert _actions(database, 0) == [
        "open",
        "begin",
        "execute",
        "execute",
        "execute",
        "rollback",
        "close",
    ]
    assert database.committed == {}
    assert run.clock.calls == 2
    assert run.uuids.calls == 2


def test_missing_primary_row_is_treated_as_value_mismatch(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase(primary_read_value=_MISSING)

    result = _run_probe(probe_module, database).result

    assert result.outcome is ProbeOutcome.FAIL
    assert result.failure_code is ProbeFailureCode.INVALID_OUTPUT
    assert _evidence(result).diagnostic_excerpt == DIAG_VERIFICATION


def test_surviving_sentinel_is_fail_invalid_output_and_is_never_deleted(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase(commit_broken=True)

    result = _run_probe(probe_module, database).result

    assert result.outcome is ProbeOutcome.FAIL
    assert result.failure_code is ProbeFailureCode.INVALID_OUTPUT
    assert result.normalized_value is None
    assert _evidence(result).diagnostic_excerpt == DIAG_CONFIRMATION
    assert database.committed == {PROBE_RESULT_ID: SENTINEL_VALUE}
    for sql in _executed(database):
        assert "DELETE" not in sql
        assert "TRUNCATE" not in sql
        assert "UPDATE" not in sql


def test_value_mismatch_takes_precedence_over_a_surviving_sentinel(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase(commit_broken=True, primary_read_value=OTHER_VALUE)

    result = _run_probe(probe_module, database).result

    assert result.outcome is ProbeOutcome.FAIL
    assert result.failure_code is ProbeFailureCode.INVALID_OUTPUT
    assert _evidence(result).diagnostic_excerpt == DIAG_VERIFICATION
    assert database.committed == {PROBE_RESULT_ID: SENTINEL_VALUE}


@pytest.mark.parametrize(
    ("role", "action", "needle"),
    (
        pytest.param(0, "rollback", "", id="primary-rollback"),
        pytest.param(0, "close", "", id="primary-close"),
        pytest.param(1, "begin", "", id="confirmation-begin"),
        pytest.param(1, "execute", "SET LOCAL", id="confirmation-timeout-statement"),
        pytest.param(1, "execute", "SELECT 1", id="confirmation-read"),
        pytest.param(1, "rollback", "", id="confirmation-rollback"),
        pytest.param(1, "close", "", id="confirmation-close"),
    ),
)
def test_confirmation_and_cleanup_failures_use_the_exact_diagnostics(
    probe_module: ModuleType,
    role: int,
    action: str,
    needle: str,
) -> None:
    database = _FakeDatabase()
    database.fail(role, action, needle, _db_error())

    result = _run_probe(probe_module, database).result

    expected = {
        (0, "rollback"): DIAG_ROLLBACK,
        (0, "close"): DIAG_CLOSE,
        (1, "begin"): DIAG_CONFIRMATION,
        (1, "execute"): DIAG_CONFIRMATION,
        (1, "rollback"): DIAG_CONFIRMATION,
        (1, "close"): DIAG_CLOSE,
    }[(role, action)]
    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert result.normalized_value is None
    assert _evidence(result).diagnostic_excerpt == expected
    assert [event.action for event in database.events].count("close") == 2


def test_confirmation_open_failure_is_classified_as_confirmation(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    database.open_errors[1] = _db_error()

    result = _run_probe(probe_module, database).result

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert _evidence(result).diagnostic_excerpt == DIAG_CONFIRMATION
    assert _actions(database, 0)[-1] == "close"
    assert _actions(database, 1) == ["open"]


def test_primary_rollback_failure_still_runs_independent_confirmation(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    database.fail(0, "rollback", "", _db_error())

    result = _run_probe(probe_module, database).result

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert _evidence(result).diagnostic_excerpt == DIAG_ROLLBACK
    assert _actions(database, 0) == [
        "open",
        "begin",
        "execute",
        "execute",
        "execute",
        "rollback",
        "close",
    ]
    assert _actions(database, 1) == [
        "open",
        "begin",
        "execute",
        "execute",
        "rollback",
        "close",
    ]


def test_primary_close_failure_still_runs_independent_confirmation(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    database.fail(0, "close", "", _db_error())

    result = _run_probe(probe_module, database).result

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert _evidence(result).diagnostic_excerpt == DIAG_CLOSE
    assert _actions(database, 1)[:2] == ["open", "begin"]
    assert any(
        event.sql is not None and event.sql.startswith("SELECT 1")
        for event in database.events
    )


def test_established_primary_failures_are_never_replaced_by_cleanup_failures(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    database.fail(0, "execute", "INSERT", _db_error())
    database.fail(0, "rollback", "", _db_error())
    database.fail(0, "close", "", _db_error())

    result = _run_probe(probe_module, database).result

    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert _evidence(result).diagnostic_excerpt == DIAG_WRITE


def test_primary_rollback_failure_outranks_primary_close_failure(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    database.fail(0, "rollback", "", _db_error())
    database.fail(0, "close", "", _db_error())

    result = _run_probe(probe_module, database).result

    assert _evidence(result).diagnostic_excerpt == DIAG_ROLLBACK


def test_primary_cleanup_failure_outranks_confirmation_findings(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase(commit_broken=True)
    database.fail(0, "rollback", "", _db_error())

    result = _run_probe(probe_module, database).result

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert _evidence(result).diagnostic_excerpt == DIAG_ROLLBACK
    assert database.committed == {PROBE_RESULT_ID: SENTINEL_VALUE}


def test_sqlstate_classification_ignores_exception_text(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    database.fail(
        0,
        "execute",
        "INSERT",
        RuntimeError(f"canceling statement due to timeout at {DSN}"),
    )

    result = _run_probe(probe_module, database).result

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert _evidence(result).diagnostic_excerpt == DIAG_WRITE
    assert "canceling" not in result.model_dump_json()


@pytest.mark.parametrize(
    ("sqlstate", "outcome", "failure_code", "diagnostic"),
    (
        pytest.param(
            "57014",
            ProbeOutcome.TIMEOUT,
            ProbeFailureCode.TIMEOUT,
            DIAG_TIMEOUT,
            id="timeout",
        ),
        pytest.param(
            "42501",
            ProbeOutcome.ERROR,
            ProbeFailureCode.PERMISSION_DENIED,
            DIAG_PERMISSION,
            id="permission-denied",
        ),
    ),
)
@pytest.mark.parametrize(
    "needle",
    ("INSERT INTO", "SENTINEL_VALUE FROM", "SELECT 1", ""),
)
def test_sqlstate_mapping_precedes_the_generic_phase_diagnostic(
    probe_module: ModuleType,
    sqlstate: str,
    outcome: ProbeOutcome,
    failure_code: ProbeFailureCode,
    diagnostic: str,
    needle: str,
) -> None:
    if needle in {"INSERT INTO", "SENTINEL_VALUE FROM"}:
        role, action = 0, "execute"
    elif needle == "SELECT 1":
        role, action = 1, "execute"
    else:
        role, action = 0, "rollback"
    database = _FakeDatabase()
    database.fail(
        role,
        action,
        needle,
        _SqlstateError(sqlstate, f"driver text for {SECRET_TEXT}"),
    )

    result = _run_probe(probe_module, database).result

    assert result.outcome is outcome
    assert result.failure_code is failure_code
    assert result.normalized_value is None
    assert _evidence(result).diagnostic_excerpt == diagnostic


def test_backwards_clock_raises_the_exact_error(
    probe_module: ModuleType,
) -> None:
    database = _FakeDatabase()
    clock = _Sequencer([LATER, NOW])
    uuids = _Sequencer([PROBE_RESULT_ID, SENTINEL_VALUE])
    probe = probe_module.PostgreSQLIntegrityProbe(database.open, clock, uuids)

    with pytest.raises(probe_module.PostgreSQLIntegrityProbeError) as captured:
        probe.run(worker_id=WORKER_ID, provider_reference=PROVIDER_REFERENCE)

    assert str(captured.value) == CLOCK_ERROR
    assert clock.calls == 2
    assert uuids.calls == 2


@pytest.mark.parametrize(
    "scenario",
    ("pass", "write-failure", "read-failure", "survivor", "timeout"),
)
def test_every_result_carries_one_evidence_entry_with_exact_provenance(
    probe_module: ModuleType,
    scenario: str,
) -> None:
    database = _FakeDatabase(commit_broken=scenario == "survivor")
    if scenario == "write-failure":
        database.fail(0, "execute", "INSERT", _db_error())
    elif scenario == "read-failure":
        database.fail(0, "execute", "SENTINEL_VALUE FROM", _db_error())
    elif scenario == "timeout":
        database.fail(0, "execute", "INSERT", _timeout_error())

    result = _run_probe(probe_module, database).result

    entry = _evidence(result)
    assert isinstance(entry, EvidenceEntry)
    assert entry.source == "postgresql_integrity_probe"
    assert entry.key == "postgresql.integrity"
    assert entry.normalized_value == result.normalized_value
    assert entry.output_digest is None
    if result.outcome is ProbeOutcome.PASS:
        assert entry.diagnostic_excerpt is None
    else:
        assert entry.diagnostic_excerpt is not None
    assert entry.observed_at == result.completed_at
    assert [(item.key, item.value) for item in entry.provenance] == [
        ("source", "orchestrator.postgresql_integrity_probe")
    ]
    assert entry.diagnostic_excerpt is None or len(entry.diagnostic_excerpt) <= 512


def test_no_result_leaks_sql_dsn_credentials_or_exception_text(
    probe_module: ModuleType,
) -> None:
    leak_cases = (
        _FakeDatabase(),
        _FakeDatabase(commit_broken=True),
        _FakeDatabase(),
    )
    leak_cases[0].fail(0, "execute", "INSERT", _db_error())
    leak_cases[2].fail(1, "execute", "SELECT 1", _permission_error())

    for database in leak_cases:
        result = _run_probe(probe_module, database).result
        dumped = result.model_dump_json()
        assert str(SENTINEL_VALUE) not in dumped
        assert SECRET_TEXT not in dumped
        assert DSN not in dumped
        assert "driver failure exposing" not in dumped
        assert "SELECT" not in dumped
        assert "INSERT" not in dumped
        assert "statement_timeout" not in dumped
        assert TABLE_SQL not in dumped
        assert set(result.model_dump(mode="json")) == {
            "probe_result_id",
            "probe_id",
            "capability_id",
            "worker_id",
            "provider_reference",
            "started_at",
            "completed_at",
            "outcome",
            "normalized_value",
            "failure_code",
            "evidence",
        }
        for entry in result.evidence:
            assert set(entry.model_dump(mode="json")) == {
                "source",
                "key",
                "normalized_value",
                "output_digest",
                "diagnostic_excerpt",
                "observed_at",
                "provenance",
            }
        for entry in result.evidence:
            assert entry.output_digest is None


def test_two_concurrent_runs_use_distinct_sentinel_ids(
    probe_module: ModuleType,
) -> None:
    barrier = threading.Barrier(2)
    database = _FakeDatabase(barrier=barrier)
    uuids_a = _Sequencer([CONCURRENT_RESULT_A, CONCURRENT_VALUE_A])
    uuids_b = _Sequencer([CONCURRENT_RESULT_B, CONCURRENT_VALUE_B])
    probe_a = probe_module.PostgreSQLIntegrityProbe(
        database.open,
        _Sequencer([NOW, LATER]),
        uuids_a,
    )
    probe_b = probe_module.PostgreSQLIntegrityProbe(
        database.open,
        _Sequencer([NOW, LATER]),
        uuids_b,
    )

    with ThreadPoolExecutor(max_workers=2) as executor:
        future_a = executor.submit(
            probe_a.run,
            worker_id=WORKER_ID,
            provider_reference=PROVIDER_REFERENCE,
        )
        future_b = executor.submit(
            probe_b.run,
            worker_id=WORKER_ID,
            provider_reference=PROVIDER_REFERENCE,
        )
        result_a = future_a.result(timeout=30)
        result_b = future_b.result(timeout=30)

    assert result_a.outcome is ProbeOutcome.PASS
    assert result_b.outcome is ProbeOutcome.PASS
    assert result_a.probe_result_id != result_b.probe_result_id
    assert len(database.connections) == 4
    assert len({id(connection) for connection in database.connections}) == 4
    assert len(database.primary_writes) == 2
    written = {write["sentinel_id"] for write in database.primary_writes}
    assert written == {result_a.probe_result_id, result_b.probe_result_id}
    assert database.committed == {}
    actions = [event.action for event in database.events]
    insert_positions = [
        index
        for index, event in enumerate(database.events)
        if event.sql is not None and event.sql.startswith("INSERT")
    ]
    first_confirmation = next(
        index
        for index, event in enumerate(database.events)
        if event.sql is not None and event.sql.startswith("SELECT 1")
    )
    assert len(insert_positions) == 2
    assert max(insert_positions) < first_confirmation
    assert actions.count("rollback") == 4
    assert actions.count("close") == 4
    assert uuids_a.calls == 2
    assert uuids_b.calls == 2
    assert str(CONCURRENT_VALUE_A) not in result_a.model_dump_json()
    assert str(CONCURRENT_VALUE_B) not in result_b.model_dump_json()
