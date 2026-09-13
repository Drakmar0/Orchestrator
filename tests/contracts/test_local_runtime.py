from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, get_args, get_origin
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.capabilities import (
    CapabilityObservation,
    CapabilityState,
)
from orchestrator.contracts.discovery import (
    Accelerator,
    CollectionDiagnosticCode,
    CollectionResult,
    CollectionStatus,
    ConsolidatedCollectionResult,
    DiscoveryEvidence,
    EnvironmentSnapshot,
    HardwareSnapshot,
    ResourceMetric,
    ResourceSnapshot,
    RuntimeObservation,
    RuntimeSnapshot,
    SoftwareProduct,
    SoftwareSnapshot,
    StorageDevice,
)
from orchestrator.contracts.identity import Identity, IdentityType
from orchestrator.contracts.runtime import LocalRuntimeSnapshot
from orchestrator.contracts.security import (
    IdentitySnapshot,
    ProvenanceEntry,
    SecurityContext,
    TrustState,
    identity_to_snapshot,
)
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import Worker, WorkerStatus, WorkerType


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


def identity_snapshot(identity_type: IdentityType) -> IdentitySnapshot:
    return IdentitySnapshot(
        identity_id=uuid4(),
        identity_type=identity_type,
        name=(
            "Orchestrator"
            if identity_type is IdentityType.SYSTEM
            else "Worker-001"
        ),
        owner="local-user",
        origin="local",
        trust_level=50,
        status="ACTIVE",
        provenance=(ProvenanceEntry(key="source", value="test"),),
    )


def environment_snapshot(
    collected_at: datetime | None = None,
) -> EnvironmentSnapshot:
    return EnvironmentSnapshot(
        collected_at=collected_at or aware_time(),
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


def hardware_snapshot(
    collected_at: datetime | None = None,
) -> HardwareSnapshot:
    return HardwareSnapshot(
        collected_at=collected_at or aware_time(),
        manufacturer="ASUS",
        model="ROG Flow X13",
        cpu_name="AMD Ryzen",
        physical_cores=8,
        logical_processors=16,
        memory_bytes=16 * 1024**3,
        storage=(
            StorageDevice(
                identifier="disk-0",
                name="NVMe",
                mount_point="C:\\",
                media_type="SSD",
                total_bytes=1024**4,
            ),
        ),
        accelerators=(
            Accelerator(
                name="AMD Radeon 780M",
                kind="GPU",
                memory_bytes=None,
                driver_version=None,
            ),
        ),
        firmware_version="1.0",
        network_interfaces=("Ethernet", "Wi-Fi"),
        power_source="AC",
        evidence=(evidence(),),
    )


def software_snapshot(
    collected_at: datetime | None = None,
) -> SoftwareSnapshot:
    return SoftwareSnapshot(
        collected_at=collected_at or aware_time(),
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


def runtime_snapshot(
    collected_at: datetime | None = None,
) -> RuntimeSnapshot:
    return RuntimeSnapshot(
        collected_at=collected_at or aware_time(),
        runtimes=(
            RuntimeObservation(
                name="Git",
                path="C:\\Program Files\\Git\\cmd\\git.exe",
                version="2.51.0",
                architecture="64bit",
                available=True,
                evidence=(evidence(),),
            ),
        ),
        evidence=(evidence(),),
    )


def resource_snapshot(
    collected_at: datetime | None = None,
) -> ResourceSnapshot:
    return ResourceSnapshot(
        collected_at=collected_at or aware_time(),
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


def capability(observed_at: datetime | None = None) -> CapabilityObservation:
    return CapabilityObservation(
        capability="version_control",
        state=CapabilityState.OBSERVED,
        observed_at=observed_at or aware_time(),
        evidence=(evidence(),),
    )


def worker(
    system_identity: IdentitySnapshot,
    observed_at: datetime | None = None,
) -> Worker:
    worker_identity = identity_snapshot(IdentityType.WORKER)
    return Worker(
        worker_id=uuid4(),
        system_identity_id=system_identity.identity_id,
        identity=worker_identity,
        worker_type=WorkerType.LOCAL_MACHINE,
        status=WorkerStatus.ACTIVE,
        trust_state=TrustState.UNVERIFIED,
        health=HealthState.HEALTHY,
        fingerprint="sha256:abc",
        inventory_reference="snapshot:inventory",
        resources_reference="snapshot:resources",
        capability_observations=(capability(),),
        observed_at=observed_at or aware_time(),
        provenance=(ProvenanceEntry(key="source", value="test"),),
    )


def complete_snapshot(
    created_at: datetime | None = None,
) -> LocalRuntimeSnapshot:
    system_identity = identity_snapshot(IdentityType.SYSTEM)
    observed_capability = capability()
    return LocalRuntimeSnapshot(
        system_identity=system_identity,
        worker=worker(system_identity),
        environment=environment_snapshot(),
        hardware=hardware_snapshot(),
        software=software_snapshot(),
        runtimes=runtime_snapshot(),
        resources=resource_snapshot(),
        security_context=SecurityContext(
            trust_state=TrustState.VERIFIED,
            identity_integrity=True,
            provenance=(ProvenanceEntry(key="source", value="test"),),
        ),
        health=HealthState.HEALTHY,
        capabilities=(observed_capability,),
        evidence=(evidence(),),
        created_at=created_at or aware_time(),
    )


def test_identity_conversion_copies_sorted_scalar_provenance() -> None:
    identity = Identity(
        identity_type=IdentityType.SYSTEM,
        name="Orchestrator",
        owner="local-user",
        origin="local",
        trust_level=75,
        status="ACTIVE",
        provenance={"zeta": 2, "source": "bootstrap"},
    )

    snapshot = identity_to_snapshot(identity)
    identity.provenance["source"] = "mutated"

    assert snapshot.identity_id == identity.identity_id
    assert snapshot.identity_type is IdentityType.SYSTEM
    assert snapshot.provenance == (
        ProvenanceEntry(key="source", value="bootstrap"),
        ProvenanceEntry(key="zeta", value=2),
    )


def test_identity_conversion_rejects_mutable_legacy_provenance() -> None:
    identity = Identity(
        identity_type=IdentityType.SYSTEM,
        name="Orchestrator",
        owner="local-user",
        origin="local",
        trust_level=75,
        status="ACTIVE",
        provenance={"nested": {"unsafe": True}},
    )

    with pytest.raises(ValueError, match="must be scalar"):
        identity_to_snapshot(identity)


def test_capability_state_cannot_express_authorization() -> None:
    assert set(CapabilityState) == {
        CapabilityState.OBSERVED,
        CapabilityState.UNAVAILABLE,
        CapabilityState.DEGRADED,
        CapabilityState.UNSUPPORTED,
    }


@pytest.mark.parametrize(
    ("status", "has_snapshot", "failure_code", "valid"),
    (
        (CollectionStatus.SUCCESS, True, None, True),
        (CollectionStatus.SUCCESS, False, None, False),
        (CollectionStatus.SUCCESS, True, "FAILED", False),
        (CollectionStatus.PARTIAL, True, "PARTIAL_DATA", True),
        (CollectionStatus.PARTIAL, True, None, False),
        (CollectionStatus.UNSUPPORTED, False, "UNSUPPORTED", True),
        (CollectionStatus.UNSUPPORTED, True, "UNSUPPORTED", False),
        (CollectionStatus.FAILED, False, "COLLECTOR_FAILED", True),
        (CollectionStatus.FAILED, True, "COLLECTOR_FAILED", False),
    ),
)
def test_collection_result_status_invariants(
    status: CollectionStatus,
    has_snapshot: bool,
    failure_code: str | None,
    valid: bool,
) -> None:
    values = {
        "collector": "environment",
        "status": status,
        "snapshot": environment_snapshot() if has_snapshot else None,
        "evidence": (evidence(),),
        "failure_code": failure_code,
    }

    if valid:
        CollectionResult(**values)
    else:
        with pytest.raises(ValidationError):
            CollectionResult(**values)


def test_consolidated_collection_result_is_deeply_immutable() -> None:
    result = ConsolidatedCollectionResult(
        collector="environment",
        status=CollectionStatus.SUCCESS,
        snapshot=environment_snapshot(),
        evidence=(evidence(),),
        diagnostics=(CollectionDiagnosticCode.DUPLICATE_EQUIVALENT,),
    )

    assert_value_is_deeply_immutable(result)
    with pytest.raises(ValidationError):
        result.collector = "hardware"


def test_consolidated_collection_result_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        ConsolidatedCollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=environment_snapshot(),
            evidence=(evidence(),),
            diagnostics=(),
            surprise=True,
        )


def test_consolidated_partial_accepts_none_snapshot() -> None:
    result = ConsolidatedCollectionResult(
        collector="environment",
        status=CollectionStatus.PARTIAL,
        snapshot=None,
        evidence=(evidence(),),
        diagnostics=(CollectionDiagnosticCode.CONFLICTING_PAYLOADS,),
    )
    assert result.status is CollectionStatus.PARTIAL
    assert result.snapshot is None


def test_collection_result_retains_original_invariants() -> None:
    with pytest.raises(ValidationError):
        CollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=None,
            evidence=(evidence(),),
        )
    with pytest.raises(ValidationError):
        CollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=environment_snapshot(),
            evidence=(evidence(),),
            failure_code="FAILED",
        )
    with pytest.raises(ValidationError):
        CollectionResult(
            collector="environment",
            status=CollectionStatus.PARTIAL,
            snapshot=environment_snapshot(),
            evidence=(evidence(),),
        )
    with pytest.raises(ValidationError):
        CollectionResult(
            collector="environment",
            status=CollectionStatus.UNSUPPORTED,
            snapshot=environment_snapshot(),
            evidence=(evidence(),),
            failure_code="UNSUPPORTED",
        )
    with pytest.raises(ValidationError):
        CollectionResult(
            collector="environment",
            status=CollectionStatus.FAILED,
            snapshot=None,
            evidence=(evidence(),),
        )


def test_collection_diagnostic_code_has_exactly_three_values() -> None:
    assert set(CollectionDiagnosticCode) == {
        CollectionDiagnosticCode.DUPLICATE_EQUIVALENT,
        CollectionDiagnosticCode.CONFLICTING_PAYLOADS,
        CollectionDiagnosticCode.MIXED_STATUSES,
    }


@pytest.mark.parametrize(
    "factory",
    (
        lambda: DiscoveryEvidence(
            source="test",
            collector="test",
            timestamp=datetime.now(),
            method="test",
            confidence=1.0,
            normalized_value="value",
        ),
        lambda: environment_snapshot(datetime.now()),
        lambda: hardware_snapshot(datetime.now()),
        lambda: software_snapshot(datetime.now()),
        lambda: runtime_snapshot(datetime.now()),
        lambda: resource_snapshot(datetime.now()),
        lambda: capability(datetime.now()),
        lambda: worker(identity_snapshot(IdentityType.SYSTEM), datetime.now()),
        lambda: complete_snapshot(datetime.now()),
    ),
)
def test_all_contract_timestamps_require_timezone(
    factory: Callable[[], ContractModel],
) -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        factory()


@pytest.mark.parametrize(
    "factory",
    (
        lambda: DiscoveryEvidence(
            source="test",
            collector="test",
            timestamp=aware_time(),
            method="test",
            confidence=1.1,
            normalized_value="value",
        ),
        lambda: StorageDevice(
            identifier="disk",
            name="disk",
            total_bytes=-1,
        ),
        lambda: Accelerator(name="gpu", kind="GPU", memory_bytes=-1),
        lambda: HardwareSnapshot(
            **{
                **hardware_snapshot().model_dump(),
                "physical_cores": -1,
            },
        ),
    ),
)
def test_numeric_contract_bounds(factory: Callable[[], ContractModel]) -> None:
    with pytest.raises(ValidationError):
        factory()


def test_worker_and_system_identities_are_distinct() -> None:
    system_identity = identity_snapshot(IdentityType.SYSTEM)
    local_worker = worker(system_identity)

    assert local_worker.identity.identity_id != system_identity.identity_id
    assert local_worker.identity.identity_type is IdentityType.WORKER
    assert local_worker.system_identity_id == system_identity.identity_id

    with pytest.raises(ValidationError):
        Worker(
            **{
                **local_worker.model_dump(),
                "identity": system_identity,
            },
        )


def test_local_snapshot_rejects_inconsistent_system_identity() -> None:
    snapshot = complete_snapshot()
    another_system = identity_snapshot(IdentityType.SYSTEM)

    with pytest.raises(ValidationError):
        LocalRuntimeSnapshot(
            **{
                **snapshot.model_dump(),
                "system_identity": another_system,
            },
        )


FORBIDDEN_ANNOTATIONS = {Any, object, dict, list, set}
V01B_MODELS = (
    ProvenanceEntry,
    IdentitySnapshot,
    SecurityContext,
    DiscoveryEvidence,
    StorageDevice,
    Accelerator,
    SoftwareProduct,
    RuntimeObservation,
    ResourceMetric,
    EnvironmentSnapshot,
    HardwareSnapshot,
    SoftwareSnapshot,
    RuntimeSnapshot,
    ResourceSnapshot,
    CollectionResult,
    ConsolidatedCollectionResult,
    CapabilityObservation,
    Worker,
    LocalRuntimeSnapshot,
)


def assert_annotation_is_deeply_immutable(annotation: object) -> None:
    origin = get_origin(annotation)
    assert annotation not in FORBIDDEN_ANNOTATIONS
    assert origin not in FORBIDDEN_ANNOTATIONS
    for argument in get_args(annotation):
        if argument is not type(None):
            assert_annotation_is_deeply_immutable(argument)


def assert_value_is_deeply_immutable(value: object) -> None:
    assert not isinstance(value, (dict, list, set))
    if isinstance(value, BaseModel):
        for field_name in type(value).model_fields:
            assert_value_is_deeply_immutable(getattr(value, field_name))
    elif isinstance(value, tuple):
        for item in value:
            assert_value_is_deeply_immutable(item)


def test_v01b_annotations_prohibit_open_and_mutable_types() -> None:
    for model in V01B_MODELS:
        for field in model.model_fields.values():
            assert_annotation_is_deeply_immutable(field.annotation)


def test_complete_snapshot_is_deeply_immutable() -> None:
    snapshot = complete_snapshot()

    assert_value_is_deeply_immutable(snapshot)
    with pytest.raises(ValidationError):
        snapshot.health = HealthState.CRITICAL
