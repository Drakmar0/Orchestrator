"""Strict local runtime snapshot construction."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from orchestrator.capabilities.discovery import observe_capabilities
from orchestrator.contracts.discovery import (
    CollectionResult,
    CollectionStatus,
    DiscoveryEvidence,
    EnvironmentSnapshot,
    HardwareSnapshot,
    ResourceMetric,
    ResourceSnapshot,
    RuntimeObservation,
    RuntimeSnapshot,
    SoftwareProduct,
    SoftwareSnapshot,
)
from orchestrator.contracts.identity import IdentityType
from orchestrator.contracts.runtime import LocalRuntimeSnapshot
from orchestrator.contracts.security import (
    IdentitySnapshot,
    ProvenanceEntry,
    SecurityContext,
    TrustState,
)
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import Worker, WorkerStatus, WorkerType
from orchestrator.runtime.local_snapshot import (
    IncompleteDiscoveryError,
    _worker_status,
    build_local_runtime_snapshot,
)


def aware_time() -> datetime:
    return datetime(2026, 9, 11, 12, 0, tzinfo=timezone.utc)


def evidence() -> DiscoveryEvidence:
    return DiscoveryEvidence(
        source="platform.system",
        collector="environment",
        timestamp=aware_time(),
        method="stdlib",
        confidence=1.0,
        normalized_value="Windows",
    )


def environment_snapshot() -> EnvironmentSnapshot:
    return EnvironmentSnapshot(
        collected_at=aware_time(),
        os_name="Windows",
        os_version="11",
        architecture="AMD64",
        hostname="ROGFLOWX13",
        locale="es-CL",
        timezone="America/Santiago",
        python_version="3.14.6",
        process_architecture="64bit",
        evidence=(evidence(),),
    )


def hardware_snapshot() -> HardwareSnapshot:
    return HardwareSnapshot(
        collected_at=aware_time(),
        manufacturer="ASUS",
        model="ROG Flow X13",
        cpu_name="AMD Ryzen",
        physical_cores=8,
        logical_processors=16,
        memory_bytes=16 * 1024**3,
        storage=(),
        accelerators=(),
        firmware_version="1.0",
        network_interfaces=(),
        power_source="AC",
        evidence=(evidence(),),
    )


def software_snapshot() -> SoftwareSnapshot:
    return SoftwareSnapshot(
        collected_at=aware_time(),
        products=(
            SoftwareProduct(
                name="Git",
                version="2.51.0",
                publisher="Git",
                install_location="C:\\Program Files\\Git",
            ),
        ),
        evidence=(evidence(),),
    )


def runtime_snapshot(*, docker_available: bool = False) -> RuntimeSnapshot:
    runtimes: tuple[RuntimeObservation, ...] = ()
    if docker_available:
        runtimes = (
            RuntimeObservation(
                name="Docker",
                path="C:\\docker.exe",
                version="28.0.0",
                architecture="64bit",
                available=True,
                evidence=(evidence(),),
            ),
        )
    return RuntimeSnapshot(
        collected_at=aware_time(),
        runtimes=runtimes,
        evidence=(evidence(),),
    )


def resource_snapshot() -> ResourceSnapshot:
    return ResourceSnapshot(
        collected_at=aware_time(),
        metrics=(
            ResourceMetric(
                name="memory.available",
                value=8 * 1024**3,
                unit="bytes",
                available=True,
                evidence=(evidence(),),
            ),
        ),
        evidence=(evidence(),),
    )


def system_identity() -> IdentitySnapshot:
    return IdentitySnapshot(
        identity_id=uuid4(),
        identity_type=IdentityType.SYSTEM,
        name="Orchestrator",
        owner="local-user",
        origin="local",
        trust_level=50,
        status="ACTIVE",
        provenance=(ProvenanceEntry(key="source", value="test"),),
    )


def enrolled_worker(system_identity_id: UUID) -> Worker:
    return Worker(
        worker_id=uuid4(),
        system_identity_id=system_identity_id,
        identity=IdentitySnapshot(
            identity_id=uuid4(),
            identity_type=IdentityType.WORKER,
            name="Worker-001",
            owner="local-user",
            origin="local",
            trust_level=25,
            status="ACTIVE",
            provenance=(ProvenanceEntry(key="source", value="local-enrollment"),),
        ),
        worker_type=WorkerType.LOCAL_MACHINE,
        status=WorkerStatus.ACTIVE,
        trust_state=TrustState.UNVERIFIED,
        health=HealthState.HEALTHY,
        fingerprint="sha256:abc123",
        inventory_reference="snapshot:inventory",
        resources_reference="snapshot:resources",
        capability_observations=(),
        observed_at=aware_time(),
        provenance=(ProvenanceEntry(key="source", value="local-enrollment"),),
    )


def security_context(*, identity_integrity: bool = True) -> SecurityContext:
    return SecurityContext(
        trust_state=TrustState.UNVERIFIED,
        identity_integrity=identity_integrity,
        provenance=(ProvenanceEntry(key="source", value="test"),),
    )


class RecordingRegistry:
    def __init__(self) -> None:
        self.updated: list[Worker] = []

    def update_observation(self, worker: Worker) -> Worker:
        self.updated.append(worker)
        return worker


def _success(collector: str, snapshot) -> CollectionResult:
    return CollectionResult(
        collector=collector,
        status=CollectionStatus.SUCCESS,
        snapshot=snapshot,
        evidence=(evidence(),),
    )


def _failed(collector: str) -> CollectionResult:
    return CollectionResult(
        collector=collector,
        status=CollectionStatus.FAILED,
        snapshot=None,
        evidence=(evidence(),),
        failure_code="COLLECTOR_FAILED",
    )


def _make_report(results: tuple[CollectionResult, ...]):
    from orchestrator.contracts.discovery import DiscoveryReport
    from orchestrator.workers.health import consolidate_collection_results

    return DiscoveryReport(
        results=results,
        consolidated_results=consolidate_collection_results(results),
        started_at=aware_time(),
        completed_at=aware_time(),
    )


def complete_report(*, docker_available: bool = True):
    return _make_report(
        (
            _success("environment", environment_snapshot()),
            _success("hardware", hardware_snapshot()),
            _success("software", software_snapshot()),
            _success("runtime", runtime_snapshot(docker_available=docker_available)),
            _success("resources", resource_snapshot()),
        )
    )


def _expected_content_reference(snapshot) -> str:
    canonical = json.dumps(
        snapshot.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _canonical_evidence_key(item) -> str:
    return json.dumps(
        item.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
def test_complete_report_builds_deeply_immutable_snapshot() -> None:
    identity = system_identity()
    worker = enrolled_worker(identity.identity_id)
    created_at = aware_time() + timedelta(minutes=5)
    report = complete_report(docker_available=True)

    snapshot = build_local_runtime_snapshot(
        report=report,
        system_identity=identity,
        worker=worker,
        security_context=security_context(identity_integrity=True),
        worker_registry=RecordingRegistry(),
        created_at=created_at,
    )

    assert isinstance(snapshot, LocalRuntimeSnapshot)
    assert snapshot.system_identity == identity
    assert snapshot.environment == environment_snapshot()
    assert snapshot.hardware == hardware_snapshot()
    assert snapshot.software == software_snapshot()
    assert snapshot.runtimes == runtime_snapshot(docker_available=True)
    assert snapshot.resources == resource_snapshot()
    assert snapshot.created_at == created_at
    with pytest.raises(ValueError):
        snapshot.health = HealthState.CRITICAL


def test_rejects_naive_created_at() -> None:
    report = complete_report()

    with pytest.raises(ValueError, match="timezone-aware"):
        build_local_runtime_snapshot(
            report=report,
            system_identity=system_identity(),
            worker=enrolled_worker(uuid4()),
            security_context=security_context(),
            worker_registry=RecordingRegistry(),
            created_at=datetime(2026, 9, 11, 12, 0),
        )


def test_rejects_non_utc_created_at() -> None:
    report = complete_report()
    offset = datetime(2026, 9, 11, 12, 0, tzinfo=timezone(timedelta(hours=2)))

    with pytest.raises(ValueError, match="UTC"):
        build_local_runtime_snapshot(
            report=report,
            system_identity=system_identity(),
            worker=enrolled_worker(uuid4()),
            security_context=security_context(),
            worker_registry=RecordingRegistry(),
            created_at=offset,
        )


def test_incomplete_report_raises_with_stable_missing_names() -> None:
    report = _make_report(
        (
            _success("environment", environment_snapshot()),
            _success("hardware", hardware_snapshot()),
            _failed("software"),
            _success("runtime", runtime_snapshot()),
            _failed("resources"),
        )
    )
    registry = RecordingRegistry()

    with pytest.raises(IncompleteDiscoveryError) as excinfo:
        build_local_runtime_snapshot(
            report=report,
            system_identity=system_identity(),
            worker=enrolled_worker(uuid4()),
            security_context=security_context(),
            worker_registry=registry,
            created_at=aware_time(),
        )

    assert excinfo.value.missing_collectors == ("software", "resources")
    assert registry.updated == []


def test_partial_report_is_incomplete_and_does_not_persist() -> None:
    report = _make_report(
        (
            _success("environment", environment_snapshot()),
            _success("hardware", hardware_snapshot()),
            _success("software", software_snapshot()),
            CollectionResult(
                collector="runtime",
                status=CollectionStatus.PARTIAL,
                snapshot=runtime_snapshot(),
                evidence=(evidence(),),
                failure_code="PARTIAL_DATA",
            ),
            _success("resources", resource_snapshot()),
        )
    )
    registry = RecordingRegistry()

    with pytest.raises(IncompleteDiscoveryError) as excinfo:
        build_local_runtime_snapshot(
            report=report,
            system_identity=system_identity(),
            worker=enrolled_worker(uuid4()),
            security_context=security_context(),
            worker_registry=registry,
            created_at=aware_time(),
        )

    assert excinfo.value.missing_collectors == ("runtime",)
    assert registry.updated == []


def test_computes_health_exactly_once(monkeypatch) -> None:
    import orchestrator.runtime.local_snapshot as module
    from orchestrator.workers.health import evaluate_worker_health as real_health

    calls: list[dict] = []
    health_report_state = []

    def recording(**kwargs):
        calls.append(kwargs)
        result = real_health(**kwargs)
        health_report_state.append(result)
        return result

    monkeypatch.setattr(module, "evaluate_worker_health", recording)

    identity = system_identity()
    report = complete_report(docker_available=True)
    snapshot = build_local_runtime_snapshot(
        report=report,
        system_identity=identity,
        worker=enrolled_worker(identity.identity_id),
        security_context=security_context(identity_integrity=True),
        worker_registry=RecordingRegistry(),
        created_at=aware_time(),
    )

    assert len(calls) == 1
    assert calls[0]["identity_ok"] is True
    assert calls[0]["security_ok"] is True
    assert calls[0]["collection_results"] == report.results
    assert calls[0]["runtimes"] == report.runtimes
    assert snapshot.health is HealthState.HEALTHY


def test_healthy_status_maps_to_active_in_snapshot() -> None:
    identity = system_identity()
    snapshot = build_local_runtime_snapshot(
        report=complete_report(docker_available=True),
        system_identity=identity,
        worker=enrolled_worker(identity.identity_id),
        security_context=security_context(identity_integrity=True),
        worker_registry=RecordingRegistry(),
        created_at=aware_time(),
    )

    assert snapshot.health is HealthState.HEALTHY
    assert snapshot.worker.status is WorkerStatus.ACTIVE


def test_warning_status_maps_to_active_in_snapshot() -> None:
    identity = system_identity()
    snapshot = build_local_runtime_snapshot(
        report=complete_report(docker_available=False),
        system_identity=identity,
        worker=enrolled_worker(identity.identity_id),
        security_context=security_context(identity_integrity=True),
        worker_registry=RecordingRegistry(),
        created_at=aware_time(),
    )

    assert snapshot.health is HealthState.WARNING
    assert snapshot.worker.status is WorkerStatus.ACTIVE


def test_critical_status_maps_to_locked_in_snapshot() -> None:
    identity = system_identity()
    snapshot = build_local_runtime_snapshot(
        report=complete_report(docker_available=True),
        system_identity=identity,
        worker=enrolled_worker(identity.identity_id),
        security_context=security_context(identity_integrity=False),
        worker_registry=RecordingRegistry(),
        created_at=aware_time(),
    )

    assert snapshot.health is HealthState.CRITICAL
    assert snapshot.worker.status is WorkerStatus.LOCKED


def test_degraded_status_maps_to_degraded() -> None:
    assert _worker_status(HealthState.DEGRADED) is WorkerStatus.DEGRADED
    assert _worker_status(HealthState.HEALTHY) is WorkerStatus.ACTIVE
    assert _worker_status(HealthState.WARNING) is WorkerStatus.ACTIVE
    assert _worker_status(HealthState.CRITICAL) is WorkerStatus.LOCKED


def test_preserves_worker_and_identity_fields() -> None:
    identity = system_identity()
    worker = enrolled_worker(identity.identity_id)
    created_at = aware_time() + timedelta(minutes=3)

    snapshot = build_local_runtime_snapshot(
        report=complete_report(docker_available=True),
        system_identity=identity,
        worker=worker,
        security_context=security_context(identity_integrity=True),
        worker_registry=RecordingRegistry(),
        created_at=created_at,
    )

    assert snapshot.worker.worker_id == worker.worker_id
    assert snapshot.worker.system_identity_id == worker.system_identity_id
    assert snapshot.worker.identity == worker.identity
    assert snapshot.worker.worker_type == worker.worker_type
    assert snapshot.worker.fingerprint == worker.fingerprint


def test_sets_observed_at_and_content_references() -> None:
    identity = system_identity()
    created_at = aware_time() + timedelta(minutes=4)

    snapshot = build_local_runtime_snapshot(
        report=complete_report(docker_available=True),
        system_identity=identity,
        worker=enrolled_worker(identity.identity_id),
        security_context=security_context(identity_integrity=True),
        worker_registry=RecordingRegistry(),
        created_at=created_at,
    )

    assert snapshot.worker.observed_at == created_at
    assert snapshot.worker.inventory_reference == _expected_content_reference(
        hardware_snapshot()
    )
    assert snapshot.worker.resources_reference == _expected_content_reference(
        resource_snapshot()
    )


def test_derives_capabilities_from_runtime_snapshot() -> None:
    identity = system_identity()

    snapshot = build_local_runtime_snapshot(
        report=complete_report(docker_available=True),
        system_identity=identity,
        worker=enrolled_worker(identity.identity_id),
        security_context=security_context(identity_integrity=True),
        worker_registry=RecordingRegistry(),
        created_at=aware_time(),
    )

    assert snapshot.capabilities == observe_capabilities(
        runtime_snapshot(docker_available=True)
    )
    assert any(
        observation.capability == "container_runtime"
        for observation in snapshot.capabilities
    )


def test_final_evidence_is_deduplicated_and_canonically_ordered() -> None:
    identity = system_identity()

    snapshot = build_local_runtime_snapshot(
        report=complete_report(docker_available=True),
        system_identity=identity,
        worker=enrolled_worker(identity.identity_id),
        security_context=security_context(identity_integrity=True),
        worker_registry=RecordingRegistry(),
        created_at=aware_time(),
    )

    expected = tuple(sorted({evidence()}, key=_canonical_evidence_key))
    assert snapshot.evidence == expected
    assert len(snapshot.evidence) == 1


def test_does_not_elevate_trust_or_add_provenance() -> None:
    identity = system_identity()
    worker = enrolled_worker(identity.identity_id)
    context = security_context(identity_integrity=True)

    snapshot = build_local_runtime_snapshot(
        report=complete_report(docker_available=True),
        system_identity=identity,
        worker=worker,
        security_context=context,
        worker_registry=RecordingRegistry(),
        created_at=aware_time(),
    )

    assert snapshot.worker.trust_state == worker.trust_state
    assert snapshot.worker.identity.trust_level == worker.identity.trust_level
    assert snapshot.worker.provenance == worker.provenance


def test_incomplete_report_does_not_calculate_health_or_persist(monkeypatch) -> None:
    import orchestrator.runtime.local_snapshot as module
    from orchestrator.workers.health import evaluate_worker_health as real_health

    calls: list[dict] = []

    def recording(**kwargs):
        calls.append(kwargs)
        return real_health(**kwargs)

    monkeypatch.setattr(module, "evaluate_worker_health", recording)

    report = _make_report(
        (
            _success("environment", environment_snapshot()),
            _success("hardware", hardware_snapshot()),
            _failed("software"),
            _success("runtime", runtime_snapshot()),
            _success("resources", resource_snapshot()),
        )
    )
    registry = RecordingRegistry()

    with pytest.raises(IncompleteDiscoveryError):
        build_local_runtime_snapshot(
            report=report,
            system_identity=system_identity(),
            worker=enrolled_worker(uuid4()),
            security_context=security_context(),
            worker_registry=registry,
            created_at=aware_time(),
        )

    assert calls == []
    assert registry.updated == []


def test_incomplete_discovery_error_is_a_runtime_error() -> None:
    assert issubclass(IncompleteDiscoveryError, RuntimeError)


def test_builder_rejects_snapshot_subclass_as_incomplete() -> None:
    class DerivedEnvironmentSnapshot(EnvironmentSnapshot):
        pass

    derived = DerivedEnvironmentSnapshot.model_validate(
        environment_snapshot().model_dump(),
    )
    results = (
        _success("environment", derived),
        _success("hardware", hardware_snapshot()),
        _success("software", software_snapshot()),
        _success("runtime", runtime_snapshot()),
        _success("resources", resource_snapshot()),
    )
    registry = RecordingRegistry()
    identity = system_identity()

    with pytest.raises(IncompleteDiscoveryError) as excinfo:
        build_local_runtime_snapshot(
            report=_make_report(results),
            system_identity=identity,
            worker=enrolled_worker(identity.identity_id),
            security_context=security_context(),
            worker_registry=registry,
            created_at=aware_time(),
        )

    assert excinfo.value.missing_collectors == ("environment",)
    assert registry.updated == []


def test_final_evidence_uses_unescaped_canonical_unicode_order() -> None:
    identity = system_identity()
    zulu = DiscoveryEvidence(
        source="same-source",
        collector="environment",
        timestamp=aware_time(),
        method="test",
        confidence=1.0,
        normalized_value="z",
    )
    accented = DiscoveryEvidence(
        source="same-source",
        collector="environment",
        timestamp=aware_time(),
        method="test",
        confidence=1.0,
        normalized_value="é",
    )
    results = (
        CollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=environment_snapshot(),
            evidence=(accented, zulu),
        ),
        _success("hardware", hardware_snapshot()),
        _success("software", software_snapshot()),
        _success("runtime", runtime_snapshot()),
        _success("resources", resource_snapshot()),
    )

    snapshot = build_local_runtime_snapshot(
        report=_make_report(results),
        system_identity=identity,
        worker=enrolled_worker(identity.identity_id),
        security_context=security_context(),
        worker_registry=RecordingRegistry(),
        created_at=aware_time(),
    )

    ordered_values = tuple(item.normalized_value for item in snapshot.evidence)
    assert ordered_values.index("z") < ordered_values.index("é")
