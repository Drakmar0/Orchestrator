"""Atomic local Worker enrollment and stable identity continuity."""
import json
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from orchestrator.contracts.identity import Identity, IdentityType
from orchestrator.contracts.security import IdentitySnapshot, ProvenanceEntry, TrustState
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import Worker, WorkerStatus, WorkerType
from orchestrator.infrastructure.persistence.atomic_json import AtomicJsonStore
from orchestrator.workers.registry import WorkerContinuityError


class LocalWorkerRegistry:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._store = AtomicJsonStore(path)

    def list(self) -> tuple[Worker, ...]:
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ()
        except UnicodeError as exc:
            raise WorkerContinuityError("invalid persisted Worker encoding") from exc
        try:
            document = json.loads(text)
            if not isinstance(document, dict) or set(document) != {"workers"}:
                raise ValueError("invalid worker collection")
            if not isinstance(document["workers"], list):
                raise ValueError("workers must be a collection")
            workers = tuple(Worker.model_validate(item) for item in document["workers"])
            for key in (
                lambda worker: worker.worker_id,
                lambda worker: worker.system_identity_id,
                lambda worker: worker.identity.identity_id,
            ):
                if len({key(worker) for worker in workers}) != len(workers):
                    raise ValueError("duplicate Worker identity")
            return tuple(sorted(workers, key=lambda worker: str(worker.worker_id)))
        except (ValueError, TypeError) as exc:
            raise WorkerContinuityError("invalid persisted Worker continuity") from exc

    def get(self, worker_id: UUID) -> Worker | None:
        return next((worker for worker in self.list() if worker.worker_id == worker_id), None)

    def resolve_local_worker(self, system_identity_id: UUID) -> Worker | None:
        return next(
            (worker for worker in self.list()
             if worker.system_identity_id == system_identity_id), None,
        )

    def _write(self, workers: tuple[Worker, ...]) -> None:
        self._store.write({"workers": [
            worker.model_dump(mode="json")
            for worker in sorted(workers, key=lambda worker: str(worker.worker_id))
        ]})

    def register(
        self, *, system_identity: Identity, display_name: str,
        fingerprint: str, observed_at: datetime,
    ) -> Worker:
        if system_identity.identity_type is not IdentityType.SYSTEM:
            raise WorkerContinuityError("enrollment requires a SYSTEM identity")
        workers = self.list()
        existing = next(
            (worker for worker in workers
             if worker.system_identity_id == system_identity.identity_id), None,
        )
        if existing is not None:
            data = existing.model_dump()
            data["identity"]["name"] = display_name
            data.update(fingerprint=fingerprint, observed_at=observed_at)
            updated = Worker.model_validate(data)
            self._write(tuple(updated if w.worker_id == updated.worker_id else w for w in workers))
            return updated

        provenance = (ProvenanceEntry(key="source", value="local-enrollment"),)
        identity = IdentitySnapshot(
            identity_id=uuid4(), identity_type=IdentityType.WORKER,
            name=display_name, owner=system_identity.owner, origin=system_identity.origin,
            trust_level=25, status="ACTIVE", provenance=provenance,
        )
        worker = Worker(
            worker_id=uuid4(), system_identity_id=system_identity.identity_id,
            identity=identity, worker_type=WorkerType.LOCAL_MACHINE,
            status=WorkerStatus.ACTIVE, trust_state=TrustState.UNVERIFIED,
            health=HealthState.DEGRADED, fingerprint=fingerprint,
            inventory_reference=None, resources_reference=None,
            capability_observations=(), observed_at=observed_at, provenance=provenance,
        )
        self._write((*workers, worker))
        return worker

    def update_observation(self, worker: Worker) -> Worker:
        workers = self.list()
        existing = next((w for w in workers if w.worker_id == worker.worker_id), None)
        if (
            existing is None
            or existing.system_identity_id != worker.system_identity_id
            or existing.identity.identity_id != worker.identity.identity_id
        ):
            raise WorkerContinuityError("observation cannot change Worker identity")
        validated = Worker.model_validate(worker.model_dump())
        self._write(tuple(validated if w.worker_id == worker.worker_id else w for w in workers))
        return validated
