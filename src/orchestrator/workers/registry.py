"""Domain port for persistent Worker continuity."""
from datetime import datetime
from typing import Protocol
from uuid import UUID

from orchestrator.contracts.identity import Identity
from orchestrator.contracts.workers import Worker


class WorkerContinuityError(ValueError):
    """Persisted or proposed Worker identity violates continuity."""


class WorkerRegistry(Protocol):
    def register(
        self, *, system_identity: Identity, display_name: str,
        fingerprint: str, observed_at: datetime,
    ) -> Worker:
        raise NotImplementedError

    def get(self, worker_id: UUID) -> Worker | None:
        raise NotImplementedError

    def list(self) -> tuple[Worker, ...]:
        raise NotImplementedError

    def update_observation(self, worker: Worker) -> Worker:
        raise NotImplementedError

    def resolve_local_worker(self, system_identity_id: UUID) -> Worker | None:
        raise NotImplementedError
