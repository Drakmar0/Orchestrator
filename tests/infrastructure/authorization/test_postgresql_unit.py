from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from orchestrator.authorization.contracts import (
    ActionGrant, ActionLocality, ActionOperation, ActionProposal,
    AuthorizationError, AuthorizationErrorCode, AuthorizationReason,
    VerifiedActorContext,
)

NOW = datetime(2026, 10, 2, 12, tzinfo=timezone.utc)


def module():
    from orchestrator.infrastructure.authorization import postgresql as m
    return m


def identity():
    actor = VerifiedActorContext(actor_id=uuid4(), session_id=uuid4())
    proposal = ActionProposal(
        action_id=uuid4(), operation=ActionOperation.WORKER_STATUS_READ,
        resource_id=uuid4(), locality=ActionLocality.LOCAL,
    )
    grant = ActionGrant(
        grant_id=uuid4(), approval_id=uuid4(), actor_id=actor.actor_id,
        session_id=actor.session_id, action_id=proposal.action_id,
        operation=proposal.operation, resource_id=proposal.resource_id,
        locality=proposal.locality, issued_at=NOW,
        expires_at=NOW + timedelta(minutes=10),
        consumed_at=None, revoked_at=None,
    )
    return actor, proposal, grant


class Result:
    def __init__(self, value):
        self.value = value

    def mappings(self):
        return self

    def first(self):
        return self.value

    def scalar_one_or_none(self):
        return self.value


class RecordingSession:
    def __init__(self, results=(), fail_on=None):
        self.results = list(results)
        self.fail_on = fail_on
        self.statements = []
        self.commits = self.rollbacks = self.closes = 0

    def execute(self, statement):
        self.statements.append(statement)
        if self.fail_on == len(self.statements):
            raise RuntimeError("password=secret; INSERT raw")
        return Result(self.results.pop(0) if self.results else None)

    def commit(self):
        self.commits += 1
        if self.fail_on == "commit":
            raise RuntimeError("password=secret; commit")

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closes += 1


def compiled(statement):
    return str(statement.compile(dialect=postgresql.dialect()))


def test_schema_is_metadata_only_and_closed():
    m = module()
    assert set(m.AUTHORIZATION_METADATA.tables) == {
        "authorization_grants", "authorization_events",
    }
    grant = m.authorization_grants
    event = m.authorization_events
    assert {c.name for c in grant.primary_key.columns} == {"grant_id"}
    assert {c.name for c in event.primary_key.columns} == {"action_id", "sequence"}
    assert {"approval_id", "action_id", "revoked_by"} <= set(grant.c.keys())
    forbidden = {"prompt", "response", "fingerprint", "credential", "image", "proof"}
    assert not forbidden.intersection(set(grant.c.keys()) | set(event.c.keys()))


def test_issue_inserts_grant_and_granted_event_in_one_commit():
    m = module()
    actor, proposal, grant = identity()
    session = RecordingSession()
    m.PostgreSQLAuthorizationStore(lambda: session).issue(grant)
    assert len(session.statements) == 2
    assert compiled(session.statements[0]).startswith("INSERT INTO authorization_grants")
    assert compiled(session.statements[1]).startswith("INSERT INTO authorization_events")
    assert (session.commits, session.rollbacks, session.closes) == (1, 0, 1)


def test_consume_locks_then_updates_then_audits_before_commit():
    m = module()
    actor, proposal, grant = identity()
    session = RecordingSession([grant.model_dump(), 0])
    decision = m.PostgreSQLAuthorizationStore(lambda: session).consume(
        grant.grant_id, actor, proposal, NOW + timedelta(seconds=1),
    )
    assert decision.authorized and decision.reason is None
    assert "FOR UPDATE" in compiled(session.statements[0])
    assert compiled(session.statements[1]).startswith("SELECT authorization_events.sequence")
    assert compiled(session.statements[2]).startswith("UPDATE authorization_grants")
    assert compiled(session.statements[3]).startswith("INSERT INTO authorization_events")
    assert (session.commits, session.rollbacks, session.closes) == (1, 0, 1)


@pytest.mark.parametrize("change, reason", [
    ({"expires_at": NOW}, AuthorizationReason.EXPIRED),
    ({"revoked_at": NOW}, AuthorizationReason.REVOKED),
    ({"consumed_at": NOW}, AuthorizationReason.CONSUMED),
    ({"resource_id": uuid4()}, AuthorizationReason.SCOPE_MISMATCH),
])
def test_consume_denial_is_durable_and_never_updates(change, reason):
    m = module()
    actor, proposal, grant = identity()
    row = {**grant.model_dump(), **change}
    session = RecordingSession([row, 0])
    decision = m.PostgreSQLAuthorizationStore(lambda: session).consume(
        grant.grant_id, actor, proposal, NOW,
    )
    assert not decision.authorized and decision.reason is reason
    assert all("UPDATE authorization_grants" not in compiled(s) for s in session.statements)
    assert (session.commits, session.rollbacks, session.closes) == (1, 0, 1)


def test_audit_insert_failure_blocks_authorization_and_is_sanitized():
    m = module()
    actor, proposal, grant = identity()
    session = RecordingSession([grant.model_dump(), 0], fail_on=4)
    with pytest.raises(AuthorizationError) as caught:
        m.PostgreSQLAuthorizationStore(lambda: session).consume(
            grant.grant_id, actor, proposal, NOW,
        )
    assert caught.value.code is AuthorizationErrorCode.AUDIT_FAILURE
    assert "secret" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert (session.commits, session.rollbacks, session.closes) == (0, 1, 1)


def test_record_denied_without_grant_is_event_only():
    m = module()
    actor, proposal, _ = identity()
    session = RecordingSession([None])
    m.PostgreSQLAuthorizationStore(lambda: session).record_denied(
        proposal, actor, NOW, AuthorizationReason.NO_APPROVAL,
    )
    assert len(session.statements) == 2
    assert compiled(session.statements[-1]).startswith("INSERT INTO authorization_events")
    assert session.commits == 1


def test_grant_cannot_be_consumed_before_issue_time():
    m = module()
    actor, proposal, grant = identity()
    row = grant.model_dump()
    row["issued_at"] = NOW + timedelta(seconds=5)
    row["expires_at"] = NOW + timedelta(minutes=10)
    session = RecordingSession([row, 0])
    decision = m.PostgreSQLAuthorizationStore(lambda: session).consume(
        grant.grant_id, actor, proposal, NOW,
    )
    assert decision.reason is AuthorizationReason.EXPIRED
    assert all("UPDATE authorization_grants" not in compiled(s) for s in session.statements)
