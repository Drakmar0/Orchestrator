"""Schema and transaction boundary for durable local approval state."""

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, DateTime, UniqueConstraint


TABLES = {
    "local_approval_bootstrap",
    "local_approval_actors",
    "local_approval_credentials",
    "local_approval_sessions",
    "local_approval_requests",
    "local_approval_challenges",
}


def _module():
    from orchestrator.infrastructure.approval import postgresql

    return postgresql


def test_local_approval_metadata_owns_exact_six_tables_and_aware_times():
    metadata = _module().LOCAL_APPROVAL_METADATA
    assert set(metadata.tables) == TABLES
    for table in metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, DateTime):
                assert column.type.timezone is True, f"{table.name}.{column.name}"
    assert all(any(isinstance(c.type, DateTime) for c in t.columns) for t in metadata.tables.values())


def test_unique_identity_and_closed_state_constraints():
    module = _module()
    tables = module.LOCAL_APPROVAL_METADATA.tables
    assert tables["local_approval_bootstrap"].primary_key.columns.keys() == ["bootstrap_id"]
    assert tables["local_approval_actors"].primary_key.columns.keys() == ["actor_id"]
    assert tables["local_approval_credentials"].primary_key.columns.keys() == ["credential_id"]
    assert tables["local_approval_sessions"].primary_key.columns.keys() == ["session_id"]
    assert tables["local_approval_challenges"].primary_key.columns.keys() == ["challenge_id"]
    assert tables["local_approval_requests"].primary_key.columns.keys() == ["action_id"]
    expected_unique = {
        "local_approval_bootstrap": {"code_digest"},
        "local_approval_sessions": {"token_digest", "csrf_digest"},
        "local_approval_challenges": {"challenge"},
        "local_approval_requests": {"approval_id"},
    }
    for name, unique_columns in expected_unique.items():
        actual = {
            next(iter(c.columns)).name
            for c in tables[name].constraints
            if isinstance(c, UniqueConstraint) and len(c.columns) == 1
        }
        assert actual == unique_columns, name
    checks = " ".join(
        str(c.sqltext)
        for table in tables.values()
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    )
    assert "WORKER_STATUS_READ" in checks
    assert all(state in checks for state in ("PENDING", "APPROVED", "DENIED", "EXPIRED"))
    assert "expires_at >" in checks


def test_registration_challenge_can_precede_verified_actor():
    challenges = _module().LOCAL_APPROVAL_METADATA.tables["local_approval_challenges"]
    assert not challenges.c.actor_id.foreign_keys


def test_alembic_has_one_new_approval_head():
    config = Config()
    config.set_main_option("script_location", "migrations")
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["0007_v02c1b_local_approval"]
    revision = script.get_revision("0007_v02c1b_local_approval")
    assert revision.down_revision == "0006_v02c_action_grants"


class RecordingSession:
    def __init__(self, *, fail_commit=False):
        self.commits = self.rollbacks = self.closes = 0
        self.fail_commit = fail_commit

    def commit(self):
        self.commits += 1
        if self.fail_commit:
            raise RuntimeError("sensitive DSN should not escape")

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closes += 1


def test_store_owns_short_transactions_without_eager_connection():
    module = _module()
    made = []

    def factory():
        session = RecordingSession()
        made.append(session)
        return session

    store = module.PostgreSQLLocalApprovalStore(factory)
    assert made == []
    assert store._run(lambda session: "done") == "done"
    assert len(made) == 1
    assert (made[0].commits, made[0].rollbacks, made[0].closes) == (1, 0, 1)
    with pytest.raises(module.LocalApprovalPersistenceError, match="local approval persistence failed") as error:
        store._run(lambda session: (_ for _ in ()).throw(RuntimeError("sensitive SQL")))
    assert error.value.__cause__ is None
    assert (made[1].commits, made[1].rollbacks, made[1].closes) == (0, 1, 1)
