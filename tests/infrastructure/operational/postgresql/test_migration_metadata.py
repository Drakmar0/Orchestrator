"""Alembic schema metadata tests for the V0.1-C operational core.

The initial revision still describes its original ten tables; the forward
readiness claim-lock revision adds one infrastructure table. Every assertion
runs on in-memory structures:
the migration is executed against a record-only ``op`` replacement, so no
database connection is ever opened here.
"""

from __future__ import annotations

import ast
import configparser
import importlib.util
import re
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKeyConstraint,
    MetaData,
    Table,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql

from orchestrator.infrastructure.operational.postgresql.models import Base

ROOT = Path(__file__).resolve().parents[4]
MIGRATIONS_DIR = ROOT / "migrations"
ALEMBIC_INI_PATH = ROOT / "alembic.ini"
ENV_PATH = MIGRATIONS_DIR / "env.py"
MAKO_PATH = MIGRATIONS_DIR / "script.py.mako"
MIGRATION_PATH = MIGRATIONS_DIR / "versions" / "0001_v01c_operational_core.py"
READINESS_LOCK_MIGRATION_PATH = (
    MIGRATIONS_DIR / "versions" / "0002_v01c_readiness_claim_locks.py"
)
HEALTHCHECK_MIGRATION_PATH = (
    MIGRATIONS_DIR / "versions" / "0003_v01c_operational_healthcheck.py"
)

SRC_DIR = ROOT / "src" / "orchestrator"

EXPECTED_OPERATIONAL_TABLES = {
    "capability_records",
    "capability_assessments",
    "qualification_runs",
    "probe_results",
    "readiness_evaluations",
    "readiness_reports",
    "readiness_checks",
    "ready_gate_decisions",
    "ready_transition_records",
    "operational_audit_records",
}

# Creation order of the initial revision: authority-list order; the only
# foreign key (readiness_checks.report_id) points backwards in this order.
AUTHORITY_TABLE_ORDER = (
    "capability_records",
    "capability_assessments",
    "qualification_runs",
    "probe_results",
    "readiness_evaluations",
    "readiness_reports",
    "readiness_checks",
    "ready_gate_decisions",
    "ready_transition_records",
    "operational_audit_records",
)

UPGRADE_HELPER_ORDER = (
    "create_capability_tables",
    "create_qualification_tables",
    "create_readiness_tables",
    "create_ready_gate_tables",
    "create_audit_tables",
)

EXPECTED_PRIMARY_KEYS = {
    "capability_records": ("worker_id", "capability_id", "provider_reference"),
    "capability_assessments": ("assessment_id",),
    "qualification_runs": ("qualification_run_id",),
    "probe_results": ("probe_result_id",),
    "readiness_evaluations": ("readiness_run_id",),
    "readiness_reports": ("report_id",),
    "readiness_checks": ("report_id", "check_id"),
    "ready_gate_decisions": ("decision_id",),
    "ready_transition_records": ("transition_id",),
    "operational_audit_records": ("audit_id",),
}

EXPECTED_FOREIGN_KEYS = {
    "readiness_checks": (("report_id",), "readiness_reports.report_id"),
}

EXPECTED_REVISION_CHECKS = {
    "capability_records": "ck_capability_records_revision_non_negative",
    "qualification_runs": "ck_qualification_runs_revision_non_negative",
    "readiness_evaluations": "ck_readiness_evaluations_revision_non_negative",
    "ready_transition_records": "ck_ready_transition_records_revision_non_negative",
}

# The two claim authorities own the fixed 120-second leases; their expiry
# columns are the only secondary indexes of the schema (unique=False).
EXPECTED_LEASE_INDEXES = {
    "ix_qualification_runs_lease_expires_at": (
        "qualification_runs",
        ("lease_expires_at",),
        False,
    ),
    "ix_readiness_evaluations_lease_expires_at": (
        "readiness_evaluations",
        ("lease_expires_at",),
        False,
    ),
}

EXPECTED_JSON_COLUMNS = {
    "capability_records": {"evidence", "provenance"},
    "capability_assessments": {"evidence", "provenance", "probe_result_ids"},
    "qualification_runs": {"probe_result_ids"},
    "probe_results": {"evidence", "normalized_value"},
    "readiness_evaluations": set(),
    "readiness_reports": {"evidence", "blockers", "warnings"},
    "readiness_checks": {"evidence"},
    "ready_gate_decisions": {"reason_codes", "provenance"},
    "ready_transition_records": {"provenance"},
    "operational_audit_records": {"provenance"},
}

_DSN_PATTERNS = (
    r"(?i)\bpostgresql(?:\+[a-z0-9_]+)?://\S+",
    r"(?i)\bpostgres://\S+",
    r"(?i)://[^\s/:]+:[^\s@]+@",
    r"(?i)\bpassword\b",
    r"(?i)\bsecret\b",
)


class _OpRecorder:
    """Record-only stand-in for Alembic's ``op`` proxy; never touches a DB."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def create_table(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("create_table", args, kwargs))

    def create_index(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("create_index", args, kwargs))

    def drop_table(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("drop_table", args, kwargs))

    def drop_index(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("drop_index", args, kwargs))

    def execute(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("execute", args, kwargs))



def _load_migration_module():
    """Import the revision file; ``None`` only while the file is absent."""
    if not MIGRATION_PATH.exists():
        return None
    spec = importlib.util.spec_from_file_location(
        "v01c_operational_core_revision", MIGRATION_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_PG_DIALECT = postgresql.dialect()



def _record_ops(
    module, entrypoint: str
) -> list[tuple[str, tuple[object, ...], dict[str, object]]]:
    recorder = _OpRecorder()
    original = module.op
    module.op = recorder
    try:
        getattr(module, entrypoint)()
    finally:
        module.op = original
    return recorder.calls


def _rebuild_tables(
    calls: list[tuple[str, tuple[object, ...], dict[str, object]]],
) -> dict[str, Table]:
    """Re-bind every ``create_table`` argument set into one in-memory schema.

    Schema-qualified creations land under their ``schema.name`` key so the
    healthcheck relation keeps its exact qualified identity.
    """
    metadata = MetaData()
    tables: dict[str, Table] = {}
    for kind, args, kwargs in calls:
        if kind != "create_table":
            continue
        name = str(args[0])
        schema = kwargs.get("schema")
        full_name = f"{schema}.{name}" if schema else name
        assert full_name not in tables
        tables[full_name] = Table(name, metadata, *args[1:], schema=schema)
    return tables


class MigrationCapture:
    """Migration module plus the operations its entrypoints recorded."""

    def __init__(
        self,
        module,
        upgrade_calls: list[tuple[str, tuple[object, ...], dict[str, object]]],
        downgrade_calls: list[tuple[str, tuple[object, ...], dict[str, object]]],
        tables: dict[str, Table],
    ) -> None:
        self.module = module
        self.upgrade_calls = upgrade_calls
        self.downgrade_calls = downgrade_calls
        self.tables = tables


_CAPTURE: MigrationCapture | None = None


def capture() -> MigrationCapture:
    """Load and record the migration once; empty capture while files are absent."""
    global _CAPTURE
    if _CAPTURE is None:
        module = _load_migration_module()
        if module is None:
            _CAPTURE = MigrationCapture(None, [], [], {})
        else:
            upgrade_calls = _record_ops(module, "upgrade")
            downgrade_calls = _record_ops(module, "downgrade")
            _CAPTURE = MigrationCapture(
                module, upgrade_calls, downgrade_calls, _rebuild_tables(upgrade_calls)
            )
    return _CAPTURE


def _require_capture() -> MigrationCapture:
    data = capture()
    assert data.module is not None, (
        "migrations/versions/0001_v01c_operational_core.py is absent; "
        "the exact initial revision must be created first"
    )
    return data


def _created_tables(calls) -> list[str]:
    return [str(args[0]) for kind, args, _ in calls if kind == "create_table"]


def _dropped_tables(calls) -> list[str]:
    return [str(args[0]) for kind, args, _ in calls if kind == "drop_table"]


def _created_indexes(calls) -> dict[str, tuple[str, tuple[str, ...], bool]]:
    specs: dict[str, tuple[str, tuple[str, ...], bool]] = {}
    for kind, args, kwargs in calls:
        if kind != "create_index":
            continue
        name = str(args[0])
        assert name not in specs
        specs[name] = (
            str(args[1]),
            tuple(str(column) for column in args[2]),
            bool(kwargs.get("unique", False)),
        )
    return specs


def _dropped_indexes(calls) -> dict[str, object]:
    return {
        str(args[0]): kwargs.get("table_name")
        for kind, args, kwargs in calls
        if kind == "drop_index"
    }


def _column_specs(table: Table) -> list[tuple[str, bool, str]]:
    return [
        (column.name, column.nullable, column.type.compile(dialect=_PG_DIALECT))
        for column in table.columns
    ]


def _primary_key(table: Table) -> tuple[str, ...]:
    return tuple(column.name for column in table.primary_key.columns)


def _foreign_keys(table: Table) -> set[tuple[tuple[str, ...], str]]:
    found: set[tuple[tuple[str, ...], str]] = set()
    for constraint in table.constraints:
        if isinstance(constraint, ForeignKeyConstraint):
            found.add((
                tuple(element.parent.name for element in constraint.elements),
                constraint.elements[0].target_fullname,
            ))
    return found


def _checks(table: Table) -> set[tuple[str | None, str]]:
    return {
        (constraint.name, str(constraint.sqltext))
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }


def _unique_constraints(table: Table) -> set[str]:
    return {
        constraint.name or ""
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }


def _json_columns(table: Table) -> set[str]:
    return {column.name for column in table.columns if isinstance(column.type, JSON)}



def _executed_statements(calls) -> list[str]:
    return [str(args[0]) for kind, args, _ in calls if kind == "execute"]


def _created_table_schemas(calls) -> list[str]:
    return [
        str(kwargs.get("schema"))
        for kind, _args, kwargs in calls
        if kind == "create_table" and kwargs.get("schema")
    ]


def _dropped_table_schemas(calls) -> list[str]:
    return [
        str(kwargs.get("schema"))
        for kind, _args, kwargs in calls
        if kind == "drop_table" and kwargs.get("schema")
    ]




def _enum_classes(table: Table) -> dict[str, object]:
    return {
        column.name: column.type.enum_class
        for column in table.columns
        if isinstance(column.type, SAEnum)
    }


def test_readiness_claim_lock_model_contains_only_composite_uuid_key() -> None:
    table = Base.metadata.tables.get("readiness_claim_locks")
    assert table is not None
    assert tuple(table.columns.keys()) == ("system_identity_id", "worker_id")
    assert _primary_key(table) == ("system_identity_id", "worker_id")
    assert all(not column.nullable for column in table.columns)
    assert all(
        column.type.compile(dialect=_PG_DIALECT) == "UUID"
        for column in table.columns
    )
    assert _foreign_keys(table) == set()
    assert _checks(table) == set()


def test_forward_readiness_lock_revision_creates_and_drops_only_the_key_table() -> None:
    assert READINESS_LOCK_MIGRATION_PATH.exists()
    spec = importlib.util.spec_from_file_location(
        "v01c_readiness_claim_locks_revision", READINESS_LOCK_MIGRATION_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "0002_v01c_readiness_claim_locks"
    assert module.down_revision == "0001_v01c_operational_core"
    upgrade = _record_ops(module, "upgrade")
    downgrade = _record_ops(module, "downgrade")
    assert _created_tables(upgrade) == ["readiness_claim_locks"]
    assert _dropped_tables(downgrade) == ["readiness_claim_locks"]
    assert len(upgrade) == len(downgrade) == 1
    migrated = _rebuild_tables(upgrade)["readiness_claim_locks"]
    model = Base.metadata.tables["readiness_claim_locks"]
    assert _column_specs(migrated) == _column_specs(model)
    assert _primary_key(migrated) == _primary_key(model)

def test_healthcheck_model_is_an_unmapped_core_table_with_two_uuid_columns() -> None:
    table = Base.metadata.tables.get("orchestrator_healthcheck.integrity_sentinels")
    assert table is not None
    assert table.schema == "orchestrator_healthcheck"
    assert table.name == "integrity_sentinels"
    assert tuple(table.columns.keys()) == ("sentinel_id", "sentinel_value")
    assert _primary_key(table) == ("sentinel_id",)
    assert all(not column.nullable for column in table.columns)
    assert all(
        column.type.compile(dialect=_PG_DIALECT) == "UUID"
        for column in table.columns
    )
    assert _foreign_keys(table) == set()
    assert _checks(table) == set()
    assert _unique_constraints(table) == set()
    assert table.indexes == set()
    assert _json_columns(table) == set()
    assert _enum_classes(table) == {}
    assert table not in {mapper.local_table for mapper in Base.registry.mappers}


def test_forward_healthcheck_revision_creates_schema_then_table() -> None:
    assert HEALTHCHECK_MIGRATION_PATH.exists()
    spec = importlib.util.spec_from_file_location(
        "v01c_operational_healthcheck_revision", HEALTHCHECK_MIGRATION_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "0003_v01c_operational_healthcheck"
    assert module.down_revision == "0002_v01c_readiness_claim_locks"
    assert module.branch_labels is None
    assert module.depends_on is None

    upgrade = _record_ops(module, "upgrade")
    downgrade = _record_ops(module, "downgrade")
    kinds = [kind for kind, _args, _kwargs in upgrade]
    assert kinds == ["execute", "execute", "create_table"]
    assert _executed_statements(upgrade) == [
        "ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(64)",
        "CREATE SCHEMA orchestrator_healthcheck",
    ]
    # Schema creation lands before the table creation.
    assert upgrade[0][0] == "execute"
    assert upgrade[1][0] == "execute"
    assert upgrade[2][0] == "create_table"
    assert _created_tables(upgrade) == ["integrity_sentinels"]
    assert _created_table_schemas(upgrade) == ["orchestrator_healthcheck"]

    downgrade_kinds = [kind for kind, _args, _kwargs in downgrade]
    assert downgrade_kinds == ["drop_table", "execute"]
    assert _dropped_tables(downgrade) == ["integrity_sentinels"]
    assert _dropped_table_schemas(downgrade) == ["orchestrator_healthcheck"]
    assert _executed_statements(downgrade) == ["DROP SCHEMA orchestrator_healthcheck"]
    assert len(upgrade) == 3
    assert len(downgrade) == 2

    migrated = _rebuild_tables(upgrade)["orchestrator_healthcheck.integrity_sentinels"]
    assert migrated.schema == "orchestrator_healthcheck"
    assert migrated.name == "integrity_sentinels"
    model = Base.metadata.tables["orchestrator_healthcheck.integrity_sentinels"]
    assert set(migrated.columns.keys()) == {"sentinel_id", "sentinel_value"}
    assert _column_specs(migrated) == _column_specs(model)
    assert _primary_key(migrated) == ("sentinel_id",) == _primary_key(model)
    assert _foreign_keys(migrated) == set()
    assert _checks(migrated) == set()
    assert _unique_constraints(migrated) == set()
    assert migrated.indexes == set()
    for text in (*_executed_statements(upgrade), *_executed_statements(downgrade)):
        assert "GRANT" not in text.upper()




def test_all_authorized_alembic_files_exist() -> None:
    missing = [
        str(path.relative_to(ROOT))
        for path in (
            ALEMBIC_INI_PATH, ENV_PATH, MAKO_PATH,
            MIGRATION_PATH, READINESS_LOCK_MIGRATION_PATH,
            HEALTHCHECK_MIGRATION_PATH,
        )
        if not path.exists()
    ]
    assert missing == [], f"required Alembic files are missing: {missing}"


def test_initial_revision_and_model_metadata_cover_same_tables() -> None:
    module = _require_capture().module
    assert module is not None
    assert module.revision == "0001_v01c_operational_core"
    assert set(Base.metadata.tables) == EXPECTED_OPERATIONAL_TABLES | {
        "readiness_claim_locks",
        "orchestrator_healthcheck.integrity_sentinels",
    }


def test_alembic_script_directory_head_is_the_exact_revision() -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    script = ScriptDirectory.from_config(config)
    assert len(list(script.walk_revisions())) == 3
    assert script.get_current_head() == "0003_v01c_operational_healthcheck"


def test_down_revision_is_none() -> None:
    module = _require_capture().module
    assert module is not None
    assert module.down_revision is None


def test_migration_tables_and_columns_match_model_metadata() -> None:
    data = _require_capture()
    assert set(data.tables) == EXPECTED_OPERATIONAL_TABLES
    assert set(Base.metadata.tables) == EXPECTED_OPERATIONAL_TABLES | {
        "readiness_claim_locks",
        "orchestrator_healthcheck.integrity_sentinels",
    }
    for name in EXPECTED_OPERATIONAL_TABLES:
        assert _column_specs(data.tables[name]) == _column_specs(Base.metadata.tables[name]), (
            f"{name}: column names, order, nullability, or types diverge"
        )


def test_enum_columns_use_the_same_contract_enums() -> None:
    data = _require_capture()
    for name in EXPECTED_OPERATIONAL_TABLES:
        assert _enum_classes(data.tables[name]) == _enum_classes(Base.metadata.tables[name]), (
            f"{name}: enum columns must reuse the Task 9 contract enums"
        )


def test_primary_keys_match_model_metadata() -> None:
    data = _require_capture()
    for name, expected in EXPECTED_PRIMARY_KEYS.items():
        assert _primary_key(data.tables[name]) == expected, name
        assert _primary_key(Base.metadata.tables[name]) == expected, name


def test_foreign_keys_match_model_metadata() -> None:
    data = _require_capture()
    for name in EXPECTED_OPERATIONAL_TABLES:
        assert _foreign_keys(data.tables[name]) == _foreign_keys(Base.metadata.tables[name]), name
    assert _foreign_keys(data.tables["readiness_checks"]) == {
        (("report_id",), "readiness_reports.report_id")
    }


def test_neither_side_declares_extra_unique_constraints() -> None:
    data = _require_capture()
    for name in EXPECTED_OPERATIONAL_TABLES:
        assert _unique_constraints(data.tables[name]) == set(), name
        assert _unique_constraints(Base.metadata.tables[name]) == set(), name


def test_revision_checks_match_model_metadata() -> None:
    data = _require_capture()
    for name in EXPECTED_OPERATIONAL_TABLES:
        assert _checks(data.tables[name]) == _checks(Base.metadata.tables[name]), name
    for name, check_name in EXPECTED_REVISION_CHECKS.items():
        revision_check = (check_name, "revision >= 1")
        assert revision_check in _checks(data.tables[name]), name
        assert revision_check in _checks(Base.metadata.tables[name]), name


def test_all_timestamp_columns_are_timezone_aware_in_both_schemas() -> None:
    data = _require_capture()
    timestamp_columns = 0
    for name in EXPECTED_OPERATIONAL_TABLES:
        for side in (Base.metadata.tables[name], data.tables[name]):
            for column in side.columns:
                if isinstance(column.type, DateTime):
                    assert column.type.timezone is True, (
                        f"{name}.{column.name} must be TIMESTAMPTZ"
                    )
                    timestamp_columns += 1
    assert timestamp_columns > 0


def test_lease_indexes_match_the_metadata_lease_columns() -> None:
    data = _require_capture()
    assert _created_indexes(data.upgrade_calls) == EXPECTED_LEASE_INDEXES
    # The metadata itself declares no secondary indexes: the lease columns it
    # defines are exactly the ones the migration indexes, nothing more.
    assert not any(table.indexes for table in Base.metadata.tables.values())
    lease_tables = {
        name
        for name, table in Base.metadata.tables.items()
        if "lease_expires_at" in table.columns
    }
    assert lease_tables == {table for table, _columns, _unique in EXPECTED_LEASE_INDEXES.values()}


def test_json_columns_match_model_metadata() -> None:
    data = _require_capture()
    for name, expected in EXPECTED_JSON_COLUMNS.items():
        assert _json_columns(data.tables[name]) == expected, name
        assert _json_columns(Base.metadata.tables[name]) == expected, name


def test_upgrade_calls_helpers_in_authority_order() -> None:
    data = _require_capture()
    assert data.module is not None
    tree = ast.parse(MIGRATION_PATH.read_text(encoding="utf-8"), filename=str(MIGRATION_PATH))
    upgrade_body = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade"
    ]
    assert len(upgrade_body) == 1
    helper_calls = [
        node.value.func.id
        for node in upgrade_body[0].body
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
    ]
    assert helper_calls == list(UPGRADE_HELPER_ORDER)
    assert _created_tables(data.upgrade_calls) == list(AUTHORITY_TABLE_ORDER)
    positions = {
        (kind, str(args[0])): position
        for position, (kind, args, _kwargs) in enumerate(data.upgrade_calls)
    }
    for name, (table, _columns, _unique) in EXPECTED_LEASE_INDEXES.items():
        assert positions[("create_table", table)] < positions[("create_index", name)]


def test_downgrade_drops_indexes_then_tables_in_reverse_order() -> None:
    data = _require_capture()
    assert _dropped_tables(data.downgrade_calls) == list(reversed(AUTHORITY_TABLE_ORDER))
    assert _dropped_indexes(data.downgrade_calls) == {
        name: table for name, (table, _columns, _unique) in EXPECTED_LEASE_INDEXES.items()
    }
    positions = {
        (kind, str(args[0])): position
        for position, (kind, args, _kwargs) in enumerate(data.downgrade_calls)
    }
    for name, (table, _columns, _unique) in EXPECTED_LEASE_INDEXES.items():
        assert positions[("drop_index", name)] < positions[("drop_table", table)]
    assert len(data.upgrade_calls) == len(data.downgrade_calls)


def test_no_runtime_schema_auto_creation_is_referenced() -> None:
    auto_create = "create" + "_all"
    scanned = [
        ALEMBIC_INI_PATH,
        ENV_PATH,
        MAKO_PATH,
        MIGRATION_PATH,
        READINESS_LOCK_MIGRATION_PATH,
        *sorted(SRC_DIR.rglob("*.py")),
    ]
    for path in scanned:
        assert path.exists(), f"{path} must exist"
        assert auto_create not in path.read_text(encoding="utf-8"), (
            f"{path} must not reference {auto_create}; the revision is explicit"
        )


def test_startup_code_contains_no_alembic_upgrade_call() -> None:
    for path in SRC_DIR.rglob("*.py"):
        assert "command.upgrade" not in path.read_text(encoding="utf-8"), (
            f"{path} must never trigger Alembic upgrades"
        )
    assert ENV_PATH.exists()
    assert "command.upgrade" not in ENV_PATH.read_text(encoding="utf-8"), (
        "env.py is administrative tooling only; startup wiring stays out of src/"
    )


def test_alembic_files_carry_no_dsn_or_credentials() -> None:
    for path in (
        ALEMBIC_INI_PATH, ENV_PATH, MAKO_PATH,
        MIGRATION_PATH, READINESS_LOCK_MIGRATION_PATH,
    ):
        assert path.exists(), f"{path} must exist"
        text = path.read_text(encoding="utf-8")
        for pattern in _DSN_PATTERNS:
            assert re.search(pattern, text) is None, (
                f"{path} must not embed credentials (pattern {pattern})"
            )
    parser = configparser.ConfigParser()
    parser.read(ALEMBIC_INI_PATH, encoding="utf-8")
    assert parser.get("alembic", "sqlalchemy.url", fallback="") == "", (
        "alembic.ini must not store a DSN; the URL is provided administratively"
    )
    env_text = ENV_PATH.read_text(encoding="utf-8")
    assert "sqlalchemy.url" in env_text, "env.py must resolve the URL from configuration"
    assert "Base.metadata" in env_text, "env.py must consume the Task 9 metadata"
