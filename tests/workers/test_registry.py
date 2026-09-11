"""Persistent enrollment and observation boundaries."""
import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from orchestrator.contracts.identity import Identity, IdentityType
from orchestrator.contracts.security import TrustState
from orchestrator.contracts.system import HealthState


@pytest.fixture
def registry_type():
    from orchestrator.infrastructure.persistence.workers import LocalWorkerRegistry
    return LocalWorkerRegistry


@pytest.fixture
def system():
    return Identity(identity_type=IdentityType.SYSTEM, name="System", owner="local",
                    origin="local", trust_level=100, status="ACTIVE",
                    provenance={"source": "bootstrap"})


def enroll(registry, system, day=1, name="Worker-001", fingerprint="sha256:first"):
    return registry.register(system_identity=system, display_name=name,
                             fingerprint=fingerprint,
                             observed_at=datetime(2026, 9, day, tzinfo=timezone.utc))


def test_enrollment_starts_conservative_and_separates_identity(tmp_path, system, registry_type):
    worker = enroll(registry_type(tmp_path / "workers.json"), system)
    assert worker.identity.identity_id != system.identity_id
    assert worker.identity.identity_type is IdentityType.WORKER
    assert worker.system_identity_id == system.identity_id
    assert worker.identity.name == "Worker-001"
    assert (worker.identity.owner, worker.identity.origin) == ("local", "local")
    assert (worker.trust_state, worker.identity.trust_level) == (TrustState.UNVERIFIED, 25)
    assert worker.health is HealthState.DEGRADED
    assert worker.inventory_reference is None
    assert worker.resources_reference is None
    assert worker.capability_observations == ()
    assert worker.provenance and isinstance(worker.provenance, tuple)


def test_register_preserves_ids_and_updates_hardware_without_trust_promotion(
    tmp_path, system, registry_type
):
    path = tmp_path / "workers.json"
    first = enroll(registry_type(path), system)
    second = enroll(registry_type(path), system, 2, "Renamed", "sha256:changed")
    assert second.worker_id == first.worker_id
    assert second.identity.identity_id == first.identity.identity_id
    assert second.identity.name == "Renamed"
    assert second.fingerprint == "sha256:changed"
    assert second.observed_at > first.observed_at
    assert second.trust_state is TrustState.UNVERIFIED
    assert second.identity.trust_level == 25
    assert registry_type(path).list() == (second,)


def test_lookup_and_empty_registry(tmp_path, system, registry_type):
    registry = registry_type(tmp_path / "workers.json")
    assert registry.list() == ()
    assert registry.get(uuid4()) is None
    assert registry.resolve_local_worker(system.identity_id) is None
    worker = enroll(registry, system)
    assert registry.get(worker.worker_id) == worker
    assert registry.resolve_local_worker(system.identity_id) == worker


def test_update_observation_persists_and_register_preserves_observed_state(
    tmp_path, system, registry_type
):
    path = tmp_path / "workers.json"
    registry = registry_type(path)
    worker = enroll(registry, system)
    observed = worker.model_copy(update={
        "health": HealthState.HEALTHY, "trust_state": TrustState.VERIFIED,
        "identity": worker.identity.model_copy(update={"trust_level": 75}),
        "inventory_reference": "snapshot:inventory-real",
        "resources_reference": "snapshot:resources-real",
    })
    assert registry.update_observation(observed) == observed
    assert registry_type(path).get(worker.worker_id) == observed
    repeated = enroll(registry_type(path), system, 2)
    assert repeated.trust_state is TrustState.VERIFIED
    assert repeated.identity.trust_level == 75
    assert repeated.inventory_reference == "snapshot:inventory-real"


@pytest.mark.parametrize("field", ["worker_id", "system_identity_id", "identity"])
def test_update_rejects_identity_changes_without_writing(tmp_path, system, registry_type, field):
    from orchestrator.workers.registry import WorkerContinuityError
    path = tmp_path / "workers.json"
    registry = registry_type(path)
    worker = enroll(registry, system)
    original = path.read_bytes()
    value = (worker.identity.model_copy(update={"identity_id": uuid4()})
             if field == "identity" else uuid4())
    with pytest.raises(WorkerContinuityError):
        registry.update_observation(worker.model_copy(update={field: value}))
    assert path.read_bytes() == original


def test_duplicate_continuity_is_rejected_without_repair(tmp_path, system, registry_type):
    from orchestrator.workers.registry import WorkerContinuityError
    path = tmp_path / "workers.json"
    worker = enroll(registry_type(path), system)
    duplicate = worker.model_copy(update={"worker_id": uuid4()})
    path.write_text(json.dumps({"workers": [
        worker.model_dump(mode="json"), duplicate.model_dump(mode="json")
    ]}), encoding="utf-8")
    original = path.read_bytes()
    with pytest.raises(WorkerContinuityError):
        registry_type(path).list()
    assert path.read_bytes() == original


@pytest.mark.parametrize("document", ["not-json", "[]", '{"workers":[{}]}'])
def test_invalid_persistence_is_not_overwritten(tmp_path, system, registry_type, document):
    from orchestrator.workers.registry import WorkerContinuityError
    path = tmp_path / "workers.json"
    path.write_text(document, encoding="utf-8")
    with pytest.raises(WorkerContinuityError):
        enroll(registry_type(path), system)
    assert path.read_text(encoding="utf-8") == document


def test_persistence_is_sorted_by_worker_id(tmp_path, system, registry_type):
    path = tmp_path / "workers.json"
    registry = registry_type(path)
    for _ in range(4):
        enroll(registry, system.model_copy(update={"identity_id": uuid4()}))
    ids = [item["worker_id"] for item in json.loads(path.read_text())["workers"]]
    assert ids == sorted(ids)
    assert len(ids) == 4


def test_invalid_encoding_is_a_continuity_failure(tmp_path, system, registry_type):
    from orchestrator.workers.registry import WorkerContinuityError
    path = tmp_path / "workers.json"
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(WorkerContinuityError):
        enroll(registry_type(path), system)
    assert path.read_bytes() == b"\xff\xfe"


def test_failed_atomic_replace_preserves_previous_worker(tmp_path, system, registry_type, monkeypatch):
    path = tmp_path / "workers.json"
    registry = registry_type(path)
    enroll(registry, system)
    original = path.read_bytes()
    def fail_replace(*args):
        raise OSError("injected replace failure")
    monkeypatch.setattr("orchestrator.infrastructure.persistence.atomic_json.os.replace", fail_replace)
    with pytest.raises(OSError):
        enroll(registry, system, 2)
    assert path.read_bytes() == original
    assert not tuple(tmp_path.glob("*.tmp"))
