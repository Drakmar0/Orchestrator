"""Blocking TrustedApprovalPort backed by one durable local request."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from threading import Event, Lock
from time import monotonic
from uuid import UUID

from orchestrator.authorization.contracts import (
    ActionLocality, ActionOperation, ActionProposal, ApprovalProof,
    VerifiedActorContext,
)
from orchestrator.infrastructure.approval.postgresql import PostgreSQLLocalApprovalStore


class LocalPasskeyApprovalPort:
    def __init__(
        self, store: PostgreSQLLocalApprovalStore,
        clock: Callable[[], datetime],
    ) -> None:
        self._store = store
        self._clock = clock
        self._lock = Lock()
        self._wakeups: dict[UUID, Event] = {}

    def _now(self) -> datetime:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("invalid clock")
        return value.astimezone(timezone.utc)

    def notify(self, action_id: UUID) -> None:
        with self._lock:
            wakeup = self._wakeups.get(action_id)
        if wakeup is not None:
            wakeup.set()

    def confirm(
        self, actor: VerifiedActorContext, proposal: ActionProposal,
    ) -> ApprovalProof | None:
        if not isinstance(actor, VerifiedActorContext) or not isinstance(proposal, ActionProposal):
            return None
        if proposal.operation is not ActionOperation.WORKER_STATUS_READ or proposal.locality is not ActionLocality.LOCAL:
            return None
        wakeup = Event()
        with self._lock:
            if proposal.action_id in self._wakeups:
                return None
            self._wakeups[proposal.action_id] = wakeup
        try:
            now = self._now()
            deadline = now + timedelta(seconds=60)
            created = self._store.create_request(
                action_id=proposal.action_id,
                actor_id=actor.actor_id, session_id=actor.session_id,
                operation=proposal.operation.value,
                worker_id=proposal.resource_id,
                now=now, expires_at=deadline,
            )
            if not created:
                return None
            monotonic_deadline = monotonic() + 60.0
            while True:
                now = self._now()
                if now >= deadline or monotonic() >= monotonic_deadline:
                    self._store.request_for_actor(
                        action_id=proposal.action_id, actor_id=actor.actor_id,
                        session_id=actor.session_id, now=max(now, deadline),
                    )
                    return None
                row = self._store.request_for_actor(
                    action_id=proposal.action_id, actor_id=actor.actor_id,
                    session_id=actor.session_id, now=now,
                )
                if row is None:
                    return None
                if row["state"] == "APPROVED":
                    resolved_at = row["resolved_at"]
                    if resolved_at is None or resolved_at > now or row["approval_id"] is None:
                        return None
                    return ApprovalProof(
                        approval_id=row["approval_id"], actor_id=actor.actor_id,
                        session_id=actor.session_id, action_id=proposal.action_id,
                        operation=proposal.operation, resource_id=proposal.resource_id,
                        occurred_at=resolved_at,
                    )
                if row["state"] != "PENDING":
                    return None
                wakeup.wait(timeout=min(0.2, max(0.0, monotonic_deadline - monotonic())))
                wakeup.clear()
        except Exception:
            return None
        finally:
            with self._lock:
                self._wakeups.pop(proposal.action_id, None)
