"""Real PostgreSQL gate for one-use, serialized local authorization."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from orchestrator.authorization.contracts import (
    ActionGrant, ActionLocality, ActionOperation, ActionProposal,
    AuthorizationError, AuthorizationReason, VerifiedActorContext,
)

pytestmark = pytest.mark.postgres_integration
NOW = datetime(2026, 10, 2, 12, tzinfo=timezone.utc)


def case():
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


def store(db):
    from orchestrator.infrastructure.authorization.postgresql import (
        PostgreSQLAuthorizationStore,
    )
    return PostgreSQLAuthorizationStore(sessionmaker(bind=db.engine))


def test_migrated_schema_and_exact_revision(isolated_v02c_database):
    from orchestrator.infrastructure.authorization.postgresql import (
        authorization_events, authorization_grants,
    )
    db = isolated_v02c_database
    assert db.current_revision() == ("0006_v02c_action_grants",)
    with db.connect() as connection:
        tables = {
            row[0] for row in connection.exec_driver_sql(
                "SELECT tablename FROM pg_tables WHERE schemaname='public'"
            )
        }
    assert {authorization_grants.name, authorization_events.name} <= tables


def test_issue_consume_and_unique_approval(isolated_v02c_database):
    from orchestrator.infrastructure.authorization.postgresql import (
        authorization_events, authorization_grants,
    )
    db = isolated_v02c_database
    actor, proposal, grant = case()
    s = store(db)
    s.issue(grant)
    assert s.consume(grant.grant_id, actor, proposal, NOW).authorized
    second = s.consume(grant.grant_id, actor, proposal, NOW)
    assert not second.authorized and second.reason is AuthorizationReason.CONSUMED
    with pytest.raises(AuthorizationError):
        s.issue(grant.model_copy(update={
            "grant_id": uuid4(), "action_id": uuid4(),
        }))
    with db.connect() as connection:
        row = connection.execute(
            select(authorization_grants).where(
                authorization_grants.c.grant_id == grant.grant_id,
            )
        ).mappings().one()
        events = connection.execute(
            select(authorization_events.c.kind).where(
                authorization_events.c.action_id == proposal.action_id,
            ).order_by(authorization_events.c.sequence)
        ).scalars().all()
    assert row["consumed_at"] == NOW
    assert events == ["GRANTED", "AUTHORIZED", "DENIED"]


def test_expiry_equality_and_revocation(isolated_v02c_database):
    db = isolated_v02c_database
    s = store(db)
    actor, proposal, grant = case()
    s.issue(grant)
    at_expiry = s.consume(grant.grant_id, actor, proposal, grant.expires_at)
    assert not at_expiry.authorized
    assert at_expiry.reason is AuthorizationReason.EXPIRED
    actor2, proposal2, grant2 = case()
    s.issue(grant2)
    assert s.revoke(grant2.grant_id, actor2, NOW + timedelta(seconds=1))
    denied = s.consume(grant2.grant_id, actor2, proposal2, NOW + timedelta(seconds=2))
    assert denied.reason is AuthorizationReason.REVOKED


def test_two_concurrent_consumers_authorize_only_one(isolated_v02c_database):
    db = isolated_v02c_database
    s = store(db)
    actor, proposal, grant = case()
    s.issue(grant)
    start = Barrier(2)

    def attempt():
        start.wait(timeout=10)
        return s.consume(grant.grant_id, actor, proposal, NOW)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt) for _ in range(2)]
        results = [future.result(timeout=15) for future in futures]
    assert sorted(decision.authorized for decision in results) == [False, True]
    assert {d.reason for d in results if not d.authorized} == {
        AuthorizationReason.CONSUMED,
    }
