"""LocalRuntime bootstrap unit tests (Task 12 Phase D).

These tests pin the approved Phase B boundaries: LocalRuntime receives no
external EventBus, uses only ``foundation_runtime.event_bus``, never writes
``foundation_runtime._state``, never reaches READY and never elevates trust.
"""

import asyncio
import inspect
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from orchestrator.contracts.discovery import (
    CollectionResult,
    CollectionStatus,
    DiscoveryEvidence,
    DiscoveryReport,
    EnvironmentSnapshot,
    HardwareSnapshot,
    ResourceMetric,
    ResourceSnapshot,
    RuntimeObservation,
    RuntimeSnapshot,
    SoftwareProduct,
    SoftwareSnapshot,
)
from orchestrator.contracts.events import Event
from orchestrator.contracts.identity import Identity, IdentityType
from orchestrator.contracts.runtime import LocalRuntimeSnapshot
from orchestrator.contracts.security import (
    IdentitySnapshot,
    ProvenanceEntry,
    SecurityContext,
    TrustState,
)
from orchestrator.contracts.system import HealthState, SystemState
from orchestrator.contracts.workers import Worker, WorkerStatus, WorkerType
from orchestrator.workers.health import consolidate_collection_results

LOCAL_EVENT_TYPES = (
    "runtime.local.bootstrap.started",
    "runtime.local.worker.resolved",
    "runtime.local.discovery.completed",
    "runtime.local.snapshot.created",
    "runtime.local.initialized",
    "runtime.local.degraded",
    "runtime.local.locked",
    "runtime.local.failed",
)


def aware_time() -> datetime:
    return datetime(2026, 9, 11, 12, 0, tzinfo=timezone.utc)


def naive_time() -> datetime:
    return datetime(2026, 9, 11, 12, 0)


def non_utc_time() -> datetime:
    return datetime(2026, 9, 11, 12, 0, tzinfo=timezone(timedelta(hours=3)))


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
                install_location="C:\\\\Program Files\\\\Git",
            ),
        ),
        evidence=(evidence(),),
    )


def runtime_snapshot() -> RuntimeSnapshot:
    return RuntimeSnapshot(
        collected_at=aware_time(),
        runtimes=(
            RuntimeObservation(
                name="Git",
                path="C:\\\\Program Files\\\\Git\\\\cmd\\\\git.exe",
                version="2.51.0",
                architecture="64bit",
                available=True,
                evidence=(evidence(),),
            ),
        ),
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


def system_identity() -> Identity:
    return Identity(
        identity_type=IdentityType.SYSTEM,
        name="Orchestrator",
        owner="local-user",
        origin="local",
        trust_level=50,
        status="ACTIVE",
        provenance={"source": "test"},
    )


def security_context(*, identity_integrity: bool = True) -> SecurityContext:
    return SecurityContext(
        trust_state=TrustState.UNVERIFIED,
        identity_integrity=identity_integrity,
        provenance=(ProvenanceEntry(key="source", value="test"),),
    )


def enrolled_worker(
    system_identity_id: UUID,
    observed_at: datetime | None = None,
) -> Worker:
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
        observed_at=observed_at or aware_time(),
        provenance=(ProvenanceEntry(key="source", value="local-enrollment"),),
    )


def complete_report() -> DiscoveryReport:
    results = (
        CollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=environment_snapshot(),
            evidence=(evidence(),),
        ),
        CollectionResult(
            collector="hardware",
            status=CollectionStatus.SUCCESS,
            snapshot=hardware_snapshot(),
            evidence=(evidence(),),
        ),
        CollectionResult(
            collector="software",
            status=CollectionStatus.SUCCESS,
            snapshot=software_snapshot(),
            evidence=(evidence(),),
        ),
        CollectionResult(
            collector="runtime",
            status=CollectionStatus.SUCCESS,
            snapshot=runtime_snapshot(),
            evidence=(evidence(),),
        ),
        CollectionResult(
            collector="resources",
            status=CollectionStatus.SUCCESS,
            snapshot=resource_snapshot(),
            evidence=(evidence(),),
        ),
    )
    return DiscoveryReport(
        results=results,
        consolidated_results=consolidate_collection_results(results),
        started_at=aware_time(),
        completed_at=aware_time(),
    )


def incomplete_report() -> DiscoveryReport:
    """Report missing the ``resources`` collector entirely."""
    results = (
        CollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=environment_snapshot(),
            evidence=(evidence(),),
        ),
        CollectionResult(
            collector="hardware",
            status=CollectionStatus.SUCCESS,
            snapshot=hardware_snapshot(),
            evidence=(evidence(),),
        ),
        CollectionResult(
            collector="software",
            status=CollectionStatus.SUCCESS,
            snapshot=software_snapshot(),
            evidence=(evidence(),),
        ),
        CollectionResult(
            collector="runtime",
            status=CollectionStatus.SUCCESS,
            snapshot=runtime_snapshot(),
            evidence=(evidence(),),
        ),
    )
    return DiscoveryReport(
        results=results,
        consolidated_results=consolidate_collection_results(results),
        started_at=aware_time(),
        completed_at=aware_time(),
    )


class FakeWorkerRegistry:
    """Deterministic in-memory WorkerRegistry double with shared persistence."""

    def __init__(self) -> None:
        self.register_calls: list[dict[str, object]] = []
        self.workers: dict[UUID, Worker] = {}
        self.update_calls: list[Worker] = []
        self.registered: Worker | None = None
        self.register_error: Exception | None = None
        self.update_error: Exception | None = None

    def register(
        self,
        *,
        system_identity: Identity,
        display_name: str,
        fingerprint: str,
        observed_at: datetime,
    ) -> Worker:
        self.register_calls.append(
            {
                "system_identity": system_identity,
                "display_name": display_name,
                "fingerprint": fingerprint,
                "observed_at": observed_at,
            }
        )
        if self.register_error is not None:
            raise self.register_error
        existing = self.resolve_local_worker(system_identity.identity_id)
        if existing is not None:
            self.registered = existing
            return existing
        worker = enrolled_worker(system_identity.identity_id, observed_at)
        self.workers[worker.worker_id] = worker
        self.registered = worker
        return worker

    def get(self, worker_id: UUID) -> Worker | None:
        return self.workers.get(worker_id)

    def list(self) -> tuple[Worker, ...]:
        return tuple(self.workers.values())

    def update_observation(self, worker: Worker) -> Worker:
        self.update_calls.append(worker)
        if self.update_error is not None:
            raise self.update_error
        self.workers[worker.worker_id] = worker
        return worker

    def resolve_local_worker(self, system_identity_id: UUID) -> Worker | None:
        for worker in self.workers.values():
            if worker.system_identity_id == system_identity_id:
                return worker
        return None


class StubCoordinator:
    """DiscoveryCoordinator double returning a fixed report or error."""

    def __init__(
        self,
        report: DiscoveryReport | None = None,
        error: Exception | None = None,
    ) -> None:
        self._report = report
        self._error = error
        self.collect_calls = 0

    def collect(self) -> DiscoveryReport:
        self.collect_calls += 1
        if self._error is not None:
            raise self._error
        if self._report is None:
            raise AssertionError("StubCoordinator configured without a report")
        return self._report


class FakeCollector:
    def __init__(
        self,
        name: str,
        snapshot: object | None = None,
        error: Exception | None = None,
    ) -> None:
        self.name = name
        self._snapshot = snapshot
        self._error = error

    def collect(self):
        if self._error is not None:
            raise self._error
        if self._snapshot is None:
            raise AssertionError(f"FakeCollector {self.name} has no snapshot")
        return self._snapshot


def make_clock(*values: datetime, default: datetime | None = None):
    queue = list(values)

    def clock() -> datetime:
        if queue:
            return queue.pop(0)
        if default is not None:
            return default
        return aware_time()

    return clock


def make_id_factory():
    ids: list[UUID] = []

    def factory() -> UUID:
        value = uuid4()
        ids.append(value)
        return value

    return factory, ids


def make_factory(coordinator: StubCoordinator):
    state = {"calls": 0, "worker_arg": None}

    def factory(worker: Worker) -> StubCoordinator:
        state["calls"] += 1
        state["worker_arg"] = worker
        return coordinator

    return factory, state


def _real_coordinator(
    *,
    environment: FakeCollector | None = None,
    hardware: FakeCollector | None = None,
    software: FakeCollector | None = None,
    runtime: FakeCollector | None = None,
    resources: FakeCollector | None = None,
):
    from orchestrator.config.models import DiscoveryConfig
    from orchestrator.discovery.coordinator import DiscoveryCoordinator

    return DiscoveryCoordinator(
        config=DiscoveryConfig(),
        environment=environment
        or FakeCollector("environment", environment_snapshot()),
        hardware=hardware or FakeCollector("hardware", hardware_snapshot()),
        software=software or FakeCollector("software", software_snapshot()),
        runtime=runtime or FakeCollector("runtime", runtime_snapshot()),
        resources=resources or FakeCollector("resources", resource_snapshot()),
        clock=make_clock(),
    )


def runtime_in_state(state: SystemState):
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = FoundationRuntime()
    if state is SystemState.CREATED:
        return runtime
    runtime.transition_to(SystemState.INITIALIZING)
    if state is SystemState.INITIALIZING:
        return runtime
    runtime.transition_to(state)
    return runtime


def make_local_runtime(
    foundation,
    registry: FakeWorkerRegistry,
    discovery_factory,
    clock,
    event_id_factory,
):
    from orchestrator.runtime.local_runtime import LocalRuntime

    return LocalRuntime(
        foundation_runtime=foundation,
        worker_registry=registry,
        discovery_factory=discovery_factory,
        clock=clock,
        event_id_factory=event_id_factory,
    )


async def run_bootstrap(
    runtime,
    *,
    identity: Identity,
    security: SecurityContext,
    display_name: str = "Worker-001",
    fingerprint: str = "sha256:abc123",
):
    return await runtime.bootstrap(
        system_identity=identity,
        security_context=security,
        worker_display_name=display_name,
        fingerprint=fingerprint,
    )


async def capture_events(bus, received: list[Event], types=LOCAL_EVENT_TYPES) -> None:
    async def capture(event: Event) -> None:
        received.append(event)

    for event_type in types:
        await bus.subscribe(event_type, capture)


async def subscribe_failing(bus, event_type: str) -> None:
    async def failing(event: Event) -> None:
        raise RuntimeError(f"synthetic handler failure for {event.event_type}")

    await bus.subscribe(event_type, failing)


def test_constructor_signature_has_no_external_event_bus() -> None:
    from orchestrator.runtime.local_runtime import LocalRuntime

    parameters = list(inspect.signature(LocalRuntime.__init__).parameters)
    assert parameters == [
        "self",
        "foundation_runtime",
        "worker_registry",
        "discovery_factory",
        "clock",
        "event_id_factory",
        "operational_runtime_factory",
    ]
    assert "event_bus" not in parameters


def test_operational_runtime_is_injected_and_runs_only_after_successful_bootstrap() -> None:
    from orchestrator.runtime.local_runtime import LocalRuntime

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    discovery_factory, _ = make_factory(coordinator)
    event_id_factory, _ = make_id_factory()
    calls = []
    expected_report = object()

    class OperationalRuntime:
        def evaluate(self, snapshot):
            calls.append(("evaluate", snapshot))
            return expected_report

    def runtime_factory(received_foundation):
        assert received_foundation is foundation
        calls.append(("factory", received_foundation))
        return OperationalRuntime()

    runtime = LocalRuntime(
        foundation_runtime=foundation,
        worker_registry=registry,
        discovery_factory=discovery_factory,
        clock=make_clock(),
        event_id_factory=event_id_factory,
        operational_runtime_factory=runtime_factory,
    )

    snapshot = asyncio.run(run_bootstrap(
        runtime,
        identity=system_identity(),
        security=security_context(),
    ))

    assert snapshot is not None
    assert calls == []
    assert runtime.evaluate_operational_readiness(snapshot) is expected_report
    assert calls == [("factory", foundation), ("evaluate", snapshot)]


def test_bootstrap_signature_exact() -> None:
    from orchestrator.runtime.local_runtime import LocalRuntime

    assert inspect.iscoroutinefunction(LocalRuntime.bootstrap)
    parameters = list(inspect.signature(LocalRuntime.bootstrap).parameters)
    assert parameters == [
        "self",
        "system_identity",
        "security_context",
        "worker_display_name",
        "fingerprint",
    ]


def test_local_runtime_failure_code_members_exact() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    assert [member.value for member in LocalRuntimeFailureCode] == [
        "SECURITY_INTEGRITY_FAILED",
        "WORKER_CONTINUITY_FAILED",
        "DISCOVERY_INCOMPLETE",
        "DISCOVERY_CONFIGURATION_FAILED",
        "EVENT_PUBLICATION_FAILED",
        "PERSISTENCE_FAILED",
        "UNEXPECTED_RUNTIME_FAILURE",
    ]


@pytest.mark.parametrize(
    "state",
    [
        SystemState.CREATED,
        SystemState.DEGRADED,
        SystemState.LOCKED,
        SystemState.FAILED,
    ],
)


def test_precondition_invalid_from_non_initializing(state: SystemState) -> None:
    from orchestrator.runtime.local_runtime import LocalRuntime

    foundation = runtime_in_state(state)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, factory_state = make_factory(coordinator)
    id_factory, ids = make_id_factory()
    clock_calls: list[datetime] = []
    received: list[Event] = []

    def clock() -> datetime:
        clock_calls.append(aware_time())
        return aware_time()

    runtime = LocalRuntime(
        foundation_runtime=foundation,
        worker_registry=registry,
        discovery_factory=factory,
        clock=clock,
        event_id_factory=id_factory,
    )

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        with pytest.raises(RuntimeError):
            await run_bootstrap(
                runtime,
                identity=system_identity(),
                security=security_context(),
            )

    asyncio.run(exercise())

    assert foundation.state is state
    assert ids == []
    assert clock_calls == []
    assert received == []
    assert registry.register_calls == []
    assert factory_state["calls"] == 0
    assert coordinator.collect_calls == 0


def test_identity_converted_exactly_once(monkeypatch) -> None:
    from orchestrator.runtime import local_runtime as lr

    real_conversion = lr.identity_to_snapshot
    calls: list[Identity] = []

    def recording(identity: Identity) -> IdentitySnapshot:
        calls.append(identity)
        return real_conversion(identity)

    monkeypatch.setattr(lr, "identity_to_snapshot", recording)

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    identity = system_identity()

    result = asyncio.run(
        run_bootstrap(runtime, identity=identity, security=security_context())
    )

    assert isinstance(result, LocalRuntimeSnapshot)
    assert len(calls) == 1
    assert calls[0] is identity


def test_original_identity_delivered_to_register() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    identity = system_identity()

    result = asyncio.run(
        run_bootstrap(runtime, identity=identity, security=security_context())
    )

    assert isinstance(result, LocalRuntimeSnapshot)
    assert len(registry.register_calls) == 1
    assert registry.register_calls[0]["system_identity"] is identity
    assert registry.register_calls[0]["display_name"] == "Worker-001"
    assert registry.register_calls[0]["fingerprint"] == "sha256:abc123"
    assert registry.register_calls[0]["observed_at"].tzinfo is not None


def test_register_exactly_once_before_discovery() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, factory_state = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )

    result = asyncio.run(
        run_bootstrap(runtime, identity=system_identity(), security=security_context())
    )

    assert isinstance(result, LocalRuntimeSnapshot)
    assert len(registry.register_calls) == 1
    assert factory_state["calls"] == 1
    assert coordinator.collect_calls == 1
    assert factory_state["worker_arg"] is registry.registered


def test_success_order_complete() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert isinstance(result, LocalRuntimeSnapshot)
    assert [event.event_type for event in received] == [
        "runtime.local.bootstrap.started",
        "runtime.local.worker.resolved",
        "runtime.local.discovery.completed",
        "runtime.local.snapshot.created",
        "runtime.local.initialized",
    ]


def test_event_payloads_exact() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []
    identity = system_identity()

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=identity, security=security_context()
        )

    result = asyncio.run(exercise())

    assert isinstance(result, LocalRuntimeSnapshot)
    by_type = {event.event_type: event for event in received}
    assert by_type["runtime.local.bootstrap.started"].payload == {
        "system_identity_id": str(identity.identity_id),
    }
    assert by_type["runtime.local.worker.resolved"].payload == {
        "system_identity_id": str(identity.identity_id),
        "worker_id": str(result.worker.worker_id),
    }
    assert by_type["runtime.local.discovery.completed"].payload == {
        "worker_id": str(result.worker.worker_id),
        "complete": True,
        "failure_count": 0,
    }
    assert by_type["runtime.local.snapshot.created"].payload == {
        "worker_id": str(result.worker.worker_id),
        "inventory_reference": result.worker.inventory_reference,
        "resources_reference": result.worker.resources_reference,
    }
    assert by_type["runtime.local.initialized"].payload == {
        "worker_id": str(result.worker.worker_id),
    }
    assert isinstance(result.worker.inventory_reference, str)
    assert isinstance(result.worker.resources_reference, str)


def test_event_source_provenance_priority_and_utc() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    asyncio.run(exercise())

    assert received
    for event in received:
        assert event.source == "orchestrator.runtime.local"
        assert event.provenance == {"component": "local_runtime"}
        assert event.priority == 100
        assert event.timestamp.tzinfo is not None
        assert event.timestamp.utcoffset() == timedelta(0)


def test_fresh_provenance_dict_per_event() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    asyncio.run(exercise())

    for index, event in enumerate(received):
        for other in received[index + 1 :]:
            assert event.provenance is not other.provenance


def test_event_id_factory_exact_order() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, ids = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    asyncio.run(exercise())

    assert len(ids) == 1 + len(received)
    assert ids[0] == received[0].correlation_id
    assert [event.event_id for event in received] == ids[1:]


def test_first_causation_equals_correlation() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    asyncio.run(exercise())

    assert received[0].causation_id == received[0].correlation_id


def test_causal_chain_with_effective_delivery() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    asyncio.run(exercise())

    correlation_id = received[0].correlation_id
    for previous, current in zip(received, received[1:]):
        assert current.causation_id == previous.event_id
        assert current.correlation_id == correlation_id


def test_zero_subscribers_do_not_advance_cause() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        # No subscriber for runtime.local.discovery.completed.
        await capture_events(
            foundation.event_bus,
            received,
            types=(
                "runtime.local.bootstrap.started",
                "runtime.local.worker.resolved",
                "runtime.local.snapshot.created",
                "runtime.local.initialized",
            ),
        )
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    asyncio.run(exercise())

    events = {event.event_type: event for event in received}
    worker_resolved = events["runtime.local.worker.resolved"]
    snapshot_created = events["runtime.local.snapshot.created"]
    # discovery.completed had zero subscribers, so it did not advance the chain.
    assert snapshot_created.causation_id == worker_resolved.event_id
    assert events["runtime.local.initialized"].causation_id == (
        snapshot_created.event_id
    )


def test_partial_delivery_advances_cause() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        # discovery.completed: capture succeeds, then failing handler (partial).
        await subscribe_failing(
            foundation.event_bus, "runtime.local.discovery.completed"
        )
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    events = {event.event_type: event for event in received}
    discovery_completed = events["runtime.local.discovery.completed"]
    failed = events["runtime.local.failed"]
    assert failed.payload["reason_code"] == (
        LocalRuntimeFailureCode.EVENT_PUBLICATION_FAILED.value
    )
    # Partial delivery advanced the cause to discovery.completed.
    assert failed.causation_id == discovery_completed.event_id


def test_zero_delivery_failure_preserves_cause() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        # Failing handler first: discovery.completed has zero effective delivery.
        await subscribe_failing(
            foundation.event_bus, "runtime.local.discovery.completed"
        )
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    events = {event.event_type: event for event in received}
    worker_resolved = events["runtime.local.worker.resolved"]
    failed = events["runtime.local.failed"]
    assert failed.payload["reason_code"] == (
        LocalRuntimeFailureCode.EVENT_PUBLICATION_FAILED.value
    )
    assert "runtime.local.discovery.completed" not in events
    # Zero delivery preserved the previous effective cause (worker.resolved).
    assert failed.causation_id == worker_resolved.event_id


def test_success_returns_snapshot_and_keeps_initializing() -> None:
    from orchestrator.runtime.local_runtime import LocalRuntime

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )

    result = asyncio.run(
        run_bootstrap(runtime, identity=system_identity(), security=security_context())
    )

    assert isinstance(result, LocalRuntimeSnapshot)
    assert foundation.state is SystemState.INITIALIZING
    assert isinstance(runtime, LocalRuntime)


def test_never_ready() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert isinstance(result, LocalRuntimeSnapshot)
    assert foundation.state is not SystemState.READY
    assert all(event.event_type != "runtime.local.ready" for event in received)


def test_trust_not_elevated() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )

    result = asyncio.run(
        run_bootstrap(runtime, identity=system_identity(), security=security_context())
    )

    assert isinstance(result, LocalRuntimeSnapshot)
    assert result.worker.trust_state is TrustState.UNVERIFIED
    assert result.worker.identity.trust_level == 25


def test_security_integrity_false_locks_runtime() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, factory_state = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime,
            identity=system_identity(),
            security=security_context(identity_integrity=False),
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.LOCKED
    assert registry.register_calls == []
    assert factory_state["calls"] == 0
    events = {event.event_type: event for event in received}
    assert events["runtime.local.locked"].payload == {
        "worker_id": None,
        "reason_code": LocalRuntimeFailureCode.SECURITY_INTEGRITY_FAILED.value,
    }
    assert "runtime.local.failed" not in events


def test_worker_continuity_error_locks_runtime() -> None:
    from orchestrator.workers.registry import WorkerContinuityError

    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    registry.register_error = WorkerContinuityError("identity mismatch")
    coordinator = StubCoordinator(report=complete_report())
    factory, factory_state = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.LOCKED
    assert factory_state["calls"] == 0
    events = {event.event_type: event for event in received}
    assert events["runtime.local.locked"].payload == {
        "worker_id": None,
        "reason_code": LocalRuntimeFailureCode.WORKER_CONTINUITY_FAILED.value,
    }
    assert "runtime.local.failed" not in events


def test_discovery_configuration_error_fails_runtime() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode
    from orchestrator.discovery.coordinator import DiscoveryConfigurationError

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(
        error=DiscoveryConfigurationError("unknown enabled collectors: ['x']"),
    )
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    events = {event.event_type: event for event in received}
    worker_id = registry.registered.worker_id
    assert events["runtime.local.failed"].payload == {
        "worker_id": str(worker_id),
        "reason_code": LocalRuntimeFailureCode.DISCOVERY_CONFIGURATION_FAILED.value,
    }
    assert coordinator.collect_calls == 1


def test_incomplete_discovery_degrades_runtime() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=incomplete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.DEGRADED
    assert registry.update_calls == []
    events = {event.event_type: event for event in received}
    worker_id = registry.registered.worker_id
    assert events["runtime.local.discovery.completed"].payload == {
        "worker_id": str(worker_id),
        "complete": False,
        "failure_count": 1,
    }
    assert events["runtime.local.degraded"].payload == {
        "worker_id": str(worker_id),
        "reason_code": LocalRuntimeFailureCode.DISCOVERY_INCOMPLETE.value,
    }
    assert "runtime.local.failed" not in events


def test_required_collector_unsupported_degrades_runtime() -> None:
    from orchestrator.discovery.ports import UnsupportedDiscovery

    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = _real_coordinator(
        resources=FakeCollector(
            "resources",
            error=UnsupportedDiscovery("resources", "NOT_SUPPORTED"),
        ),
    )
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.DEGRADED
    events = {event.event_type: event for event in received}
    worker_id = registry.registered.worker_id
    assert events["runtime.local.discovery.completed"].payload == {
        "worker_id": str(worker_id),
        "complete": False,
        "failure_count": 1,
    }
    assert events["runtime.local.degraded"].payload == {
        "worker_id": str(worker_id),
        "reason_code": LocalRuntimeFailureCode.DISCOVERY_INCOMPLETE.value,
    }


def test_required_collector_failed_degrades_runtime() -> None:
    from orchestrator.discovery.ports import CollectorFailure

    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = _real_coordinator(
        resources=FakeCollector(
            "resources",
            error=CollectorFailure("resources", "RESOURCE_COLLECTOR_FAILED"),
        ),
    )
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.DEGRADED
    events = {event.event_type: event for event in received}
    worker_id = registry.registered.worker_id
    assert events["runtime.local.discovery.completed"].payload == {
        "worker_id": str(worker_id),
        "complete": False,
        "failure_count": 1,
    }
    assert events["runtime.local.degraded"].payload == {
        "worker_id": str(worker_id),
        "reason_code": LocalRuntimeFailureCode.DISCOVERY_INCOMPLETE.value,
    }


def test_builder_persistence_io_fails_runtime() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    registry.update_error = OSError("disk write failed")
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    events = {event.event_type: event for event in received}
    worker_id = registry.registered.worker_id
    assert events["runtime.local.failed"].payload == {
        "worker_id": str(worker_id),
        "reason_code": LocalRuntimeFailureCode.PERSISTENCE_FAILED.value,
    }


def test_bootstrap_started_publication_failure_fails_runtime() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, factory_state = make_factory(coordinator)
    id_factory, ids = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await subscribe_failing(
            foundation.event_bus, "runtime.local.bootstrap.started"
        )
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    assert registry.register_calls == []
    assert factory_state["calls"] == 0
    events = {event.event_type: event for event in received}
    assert events["runtime.local.failed"].payload == {
        "worker_id": None,
        "reason_code": LocalRuntimeFailureCode.EVENT_PUBLICATION_FAILED.value,
    }
    assert events["runtime.local.failed"].causation_id == ids[0]


def test_publication_failure_after_worker_resolved_fails_runtime() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, factory_state = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        await subscribe_failing(
            foundation.event_bus, "runtime.local.worker.resolved"
        )
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    assert len(registry.register_calls) == 1
    assert factory_state["calls"] == 0
    events = {event.event_type: event for event in received}
    worker_id = registry.registered.worker_id
    assert events["runtime.local.failed"].payload == {
        "worker_id": str(worker_id),
        "reason_code": LocalRuntimeFailureCode.EVENT_PUBLICATION_FAILED.value,
    }


def test_degraded_publication_failure_escalates_to_failed() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=incomplete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await subscribe_failing(foundation.event_bus, "runtime.local.degraded")
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    events = {event.event_type: event for event in received}
    worker_id = registry.registered.worker_id
    assert events["runtime.local.failed"].payload == {
        "worker_id": str(worker_id),
        "reason_code": LocalRuntimeFailureCode.EVENT_PUBLICATION_FAILED.value,
    }
    assert "runtime.local.degraded" not in events


def test_locked_publication_failure_preserves_locked() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await subscribe_failing(foundation.event_bus, "runtime.local.locked")
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime,
            identity=system_identity(),
            security=security_context(identity_integrity=False),
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.LOCKED
    assert "runtime.local.locked" not in received
    assert "runtime.local.failed" not in received


def test_failed_publication_failure_preserves_failed_no_third_attempt() -> None:
    from orchestrator.discovery.coordinator import DiscoveryConfigurationError

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(
        error=DiscoveryConfigurationError("duplicate enabled collectors"),
    )
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await subscribe_failing(foundation.event_bus, "runtime.local.failed")
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    event_types = [event.event_type for event in received]
    assert "runtime.local.failed" not in event_types
    # No third terminal attempt after the failed event itself failed.
    assert event_types == [
        "runtime.local.bootstrap.started",
        "runtime.local.worker.resolved",
    ]


def test_unexpected_exception_fails_runtime() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(error=RuntimeError("synthetic boom"))
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    events = {event.event_type: event for event in received}
    worker_id = registry.registered.worker_id
    assert events["runtime.local.failed"].payload == {
        "worker_id": str(worker_id),
        "reason_code": LocalRuntimeFailureCode.UNEXPECTED_RUNTIME_FAILURE.value,
    }


def test_naive_clock_is_unexpected_failure() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, factory_state = make_factory(coordinator)
    id_factory, ids = make_id_factory()
    # First read is naive, later reads valid so the terminal event can be built.
    runtime = make_local_runtime(
        foundation,
        registry,
        factory,
        make_clock(naive_time(), default=aware_time()),
        id_factory,
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    assert registry.register_calls == []
    assert factory_state["calls"] == 0
    events = {event.event_type: event for event in received}
    assert "runtime.local.bootstrap.started" not in events
    assert events["runtime.local.failed"].payload == {
        "worker_id": None,
        "reason_code": LocalRuntimeFailureCode.UNEXPECTED_RUNTIME_FAILURE.value,
    }
    assert events["runtime.local.failed"].causation_id == ids[0]


def test_non_utc_clock_is_unexpected_failure() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, factory_state = make_factory(coordinator)
    id_factory, ids = make_id_factory()
    runtime = make_local_runtime(
        foundation,
        registry,
        factory,
        make_clock(non_utc_time(), default=aware_time()),
        id_factory,
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    assert registry.register_calls == []
    assert factory_state["calls"] == 0
    events = {event.event_type: event for event in received}
    assert "runtime.local.bootstrap.started" not in events
    assert events["runtime.local.failed"].payload == {
        "worker_id": None,
        "reason_code": LocalRuntimeFailureCode.UNEXPECTED_RUNTIME_FAILURE.value,
    }
    assert events["runtime.local.failed"].causation_id == ids[0]


def test_invalid_clock_while_building_degraded_event_is_unexpected_failure() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=incomplete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation,
        registry,
        factory,
        make_clock(
            aware_time(),
            aware_time(),
            aware_time(),
            aware_time(),
            aware_time(),
            naive_time(),
            default=aware_time(),
        ),
        id_factory,
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        return await run_bootstrap(
            runtime,
            identity=system_identity(),
            security=security_context(),
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    events = {event.event_type: event for event in received}
    assert "runtime.local.degraded" not in events
    assert events["runtime.local.failed"].payload == {
        "worker_id": str(registry.registered.worker_id),
        "reason_code": LocalRuntimeFailureCode.UNEXPECTED_RUNTIME_FAILURE.value,
    }


def test_zero_subscribers_allow_complete_bootstrap() -> None:
    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, _ = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )

    result = asyncio.run(
        run_bootstrap(runtime, identity=system_identity(), security=security_context())
    )

    assert isinstance(result, LocalRuntimeSnapshot)
    assert foundation.state is SystemState.INITIALIZING
    assert coordinator.collect_calls == 1


def test_no_rollback_or_retry_after_persistent_effects() -> None:
    from orchestrator.contracts.runtime import LocalRuntimeFailureCode

    foundation = runtime_in_state(SystemState.INITIALIZING)
    registry = FakeWorkerRegistry()
    coordinator = StubCoordinator(report=complete_report())
    factory, factory_state = make_factory(coordinator)
    id_factory, _ = make_id_factory()
    runtime = make_local_runtime(
        foundation, registry, factory, make_clock(), id_factory
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_events(foundation.event_bus, received)
        await subscribe_failing(foundation.event_bus, "runtime.local.initialized")
        return await run_bootstrap(
            runtime, identity=system_identity(), security=security_context()
        )

    result = asyncio.run(exercise())

    assert result is None
    assert foundation.state is SystemState.FAILED
    # Persistent effects are kept and never repeated.
    assert len(registry.register_calls) == 1
    assert len(registry.update_calls) == 1
    assert factory_state["calls"] == 1
    assert coordinator.collect_calls == 1
    assert len(registry.list()) == 1
    events = {event.event_type: event for event in received}
    assert events["runtime.local.failed"].payload["reason_code"] == (
        LocalRuntimeFailureCode.EVENT_PUBLICATION_FAILED.value
    )


def test_two_boot_unit_shared_persistence() -> None:
    shared_registry = FakeWorkerRegistry()
    identity = system_identity()
    security = security_context()
    boot_one_events: list[Event] = []
    boot_two_events: list[Event] = []

    foundation_one = runtime_in_state(SystemState.INITIALIZING)
    coordinator_one = StubCoordinator(report=complete_report())
    factory_one, _ = make_factory(coordinator_one)
    id_factory_one, _ = make_id_factory()
    runtime_one = make_local_runtime(
        foundation_one, shared_registry, factory_one, make_clock(), id_factory_one
    )

    async def first_boot() -> None:
        await capture_events(foundation_one.event_bus, boot_one_events)
        return await run_bootstrap(
            runtime_one, identity=identity, security=security
        )

    snapshot_one = asyncio.run(first_boot())

    foundation_two = runtime_in_state(SystemState.INITIALIZING)
    coordinator_two = StubCoordinator(report=complete_report())
    factory_two, _ = make_factory(coordinator_two)
    id_factory_two, _ = make_id_factory()
    runtime_two = make_local_runtime(
        foundation_two, shared_registry, factory_two, make_clock(), id_factory_two
    )

    async def second_boot() -> None:
        await capture_events(foundation_two.event_bus, boot_two_events)
        return await run_bootstrap(
            runtime_two, identity=identity, security=security
        )

    snapshot_two = asyncio.run(second_boot())

    assert isinstance(snapshot_one, LocalRuntimeSnapshot)
    assert isinstance(snapshot_two, LocalRuntimeSnapshot)
    assert snapshot_one.worker.worker_id == snapshot_two.worker.worker_id
    assert (
        snapshot_one.worker.identity.identity_id
        == snapshot_two.worker.identity.identity_id
    )
    assert len(shared_registry.list()) == 1

    correlation_one = boot_one_events[0].correlation_id
    correlation_two = boot_two_events[0].correlation_id
    assert correlation_one != correlation_two
    boot_one_ids = {event.event_id for event in boot_one_events}
    boot_two_ids = {event.event_id for event in boot_two_events}
    assert not boot_one_ids.intersection(boot_two_ids)

    # Each boot keeps an isolated causal chain starting at its own correlation.
    assert boot_one_events[0].causation_id == correlation_one
    assert boot_two_events[0].causation_id == correlation_two
    for previous, current in zip(boot_two_events, boot_two_events[1:]):
        assert current.causation_id == previous.event_id
        assert current.correlation_id == correlation_two

    assert foundation_one.state is SystemState.INITIALIZING
    assert foundation_two.state is SystemState.INITIALIZING
    assert foundation_one.state is not SystemState.READY
    assert foundation_two.state is not SystemState.READY
