"""Failure-injection gate for the V0.1-B local runtime (Task 13).

Real persistence, real foundation state machine and real event bus; collectors
are deterministic doubles except where the injected fault needs the real
adapter wiring (hardware/resources via a failing command runner).
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from orchestrator.config.models import DiscoveryConfig
from orchestrator.contracts.discovery import (
    Accelerator,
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
from orchestrator.contracts.runtime import LocalRuntimeFailureCode
from orchestrator.contracts.security import TrustState
from orchestrator.contracts.system import SystemState
from orchestrator.discovery.coordinator import (
    DiscoveryConfigurationError,
    DiscoveryCoordinator,
)
from orchestrator.discovery.fingerprint import build_device_fingerprint
from orchestrator.discovery.ports import CollectorFailure
from orchestrator.infrastructure.discovery.runner import CommandTimeoutError
from orchestrator.infrastructure.events.bus import EventBus
from orchestrator.infrastructure.persistence.identity import (
    IdentityIntegrityError,
    SystemIdentityRepository,
)
from orchestrator.infrastructure.persistence.workers import LocalWorkerRegistry
from orchestrator.infrastructure.persistence.atomic_json import AtomicJsonStore
from orchestrator.runtime.bootstrap import FoundationRuntime
from orchestrator.runtime.local_runtime import LocalRuntime
from orchestrator.security.context import build_security_context
from orchestrator.workers.health import consolidate_collection_results

FIXED_TIME = datetime(2026, 9, 11, 12, 0, tzinfo=timezone.utc)
SUCCESS_EVENT_TYPES = (
    "runtime.local.bootstrap.started",
    "runtime.local.worker.resolved",
    "runtime.local.discovery.completed",
    "runtime.local.snapshot.created",
    "runtime.local.initialized",
)
ALL_LOCAL_EVENT_TYPES = SUCCESS_EVENT_TYPES + (
    "runtime.local.degraded",
    "runtime.local.locked",
    "runtime.local.failed",
)


def deterministic_evidence(collector: str) -> DiscoveryEvidence:
    return DiscoveryEvidence(
        source=f"{collector}.deterministic",
        collector=collector,
        timestamp=FIXED_TIME,
        method="deterministic-harness",
        confidence=1.0,
        normalized_value="fixed",
    )


def environment_snapshot() -> EnvironmentSnapshot:
    return EnvironmentSnapshot(
        collected_at=FIXED_TIME,
        os_name="Windows",
        os_version="11 Pro",
        architecture="AMD64",
        hostname="integration-host",
        locale="en-US",
        timezone="America/Santiago",
        python_version="3.14.6",
        process_architecture="64bit",
        evidence=(deterministic_evidence("environment"),),
    )


def hardware_snapshot(*, with_gpu: bool = True) -> HardwareSnapshot:
    if with_gpu:
        accelerators = (
            Accelerator(
                name="Harness GPU",
                kind="GPU",
                memory_bytes=8 * 1024**3,
                driver_version="1.0",
            ),
        )
        gpu_evidence = DiscoveryEvidence(
            source="gpu.deterministic",
            collector="hardware",
            timestamp=FIXED_TIME,
            method="deterministic-harness",
            confidence=1.0,
            normalized_value="Harness GPU",
        )
    else:
        accelerators = ()
        gpu_evidence = DiscoveryEvidence(
            source="gpu.deterministic",
            collector="hardware",
            timestamp=FIXED_TIME,
            method="deterministic-harness",
            confidence=0.25,
            normalized_value=None,
        )
    return HardwareSnapshot(
        collected_at=FIXED_TIME,
        manufacturer="Integration",
        model="Harness-01",
        cpu_name="Harness CPU",
        physical_cores=8,
        logical_processors=16,
        memory_bytes=16 * 1024**3,
        storage=(),
        accelerators=accelerators,
        firmware_version="1.0",
        network_interfaces=(),
        power_source="AC",
        evidence=(gpu_evidence,),
    )


def software_snapshot() -> SoftwareSnapshot:
    return SoftwareSnapshot(
        collected_at=FIXED_TIME,
        products=(
            SoftwareProduct(
                name="Git",
                version="2.51.0",
                publisher="Git",
                install_location="C:\\Program Files\\Git",
            ),
        ),
        evidence=(deterministic_evidence("software"),),
    )


def runtime_snapshot(docker_available: bool = True) -> RuntimeSnapshot:
    return RuntimeSnapshot(
        collected_at=FIXED_TIME,
        runtimes=(
            RuntimeObservation(
                name="Git",
                path="C:\\Program Files\\Git\\cmd\\git.exe",
                version="2.51.0",
                architecture="64bit",
                available=True,
                evidence=(deterministic_evidence("runtime"),),
            ),
            RuntimeObservation(
                name="Docker",
                path="C:\\docker\\docker.exe" if docker_available else None,
                version="27.0.0" if docker_available else None,
                architecture=None,
                available=docker_available,
                evidence=(deterministic_evidence("runtime"),),
            ),
        ),
        evidence=(deterministic_evidence("runtime"),),
    )


def resource_snapshot() -> ResourceSnapshot:
    return ResourceSnapshot(
        collected_at=FIXED_TIME,
        metrics=(
            ResourceMetric(
                name="memory.available",
                value=8 * 1024**3,
                unit="bytes",
                available=True,
                evidence=(deterministic_evidence("resources"),),
            ),
        ),
        evidence=(deterministic_evidence("resources"),),
    )


def success_result(collector: str, snapshot) -> CollectionResult:
    return CollectionResult(
        collector=collector,
        status=CollectionStatus.SUCCESS,
        snapshot=snapshot,
        evidence=(deterministic_evidence(collector),),
    )


class SnapshotCollector:
    def __init__(self, name: str, snapshot) -> None:
        self.name = name
        self._snapshot = snapshot
        self.calls = 0

    def collect(self):
        self.calls += 1
        return self._snapshot


class FailingCollector:
    def __init__(self, name: str, error: Exception) -> None:
        self.name = name
        self._error = error
        self.calls = 0

    def collect(self):
        self.calls += 1
        raise self._error


class FailingRunner:
    """Stands in for DiscoveryCommandRunner with an injected fault."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def run(self, command_id, arguments=()):
        raise self._error


class ReportCoordinator:
    """Returns a prebuilt immutable DiscoveryReport."""

    def __init__(self, report: DiscoveryReport) -> None:
        self._report = report
        self.collect_calls = 0

    def collect(self) -> DiscoveryReport:
        self.collect_calls += 1
        return self._report


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self._current = start

    def advance(self, seconds: float) -> None:
        self._current = self._current + timedelta(seconds=seconds)

    def __call__(self) -> datetime:
        return self._current


def duplicate_discovery_report() -> DiscoveryReport:
    environment = success_result("environment", environment_snapshot())
    results = (
        environment,
        environment,
        success_result("hardware", hardware_snapshot()),
        success_result("software", software_snapshot()),
        success_result("runtime", runtime_snapshot()),
        success_result("resources", resource_snapshot()),
    )
    return DiscoveryReport(
        results=results,
        consolidated_results=consolidate_collection_results(results),
        started_at=FIXED_TIME,
        completed_at=FIXED_TIME,
    )


def make_coordinator(clock, *, docker_available: bool = True) -> DiscoveryCoordinator:
    return DiscoveryCoordinator(
        config=DiscoveryConfig(),
        environment=SnapshotCollector("environment", environment_snapshot()),
        hardware=SnapshotCollector("hardware", hardware_snapshot()),
        software=SnapshotCollector("software", software_snapshot()),
        runtime=SnapshotCollector("runtime", runtime_snapshot(docker_available)),
        resources=SnapshotCollector("resources", resource_snapshot()),
        clock=clock,
    )


class BootHarness:
    def __init__(
        self,
        *,
        foundation: FoundationRuntime,
        runtime: LocalRuntime,
        registry: LocalWorkerRegistry,
        identity,
        context,
        display_name: str,
        fingerprint: str,
    ) -> None:
        self.foundation = foundation
        self.runtime = runtime
        self.registry = registry
        self.identity = identity
        self.context = context
        self.display_name = display_name
        self.fingerprint = fingerprint
        self.failing_event_type: str | None = None

    @property
    def state(self) -> SystemState:
        return self.foundation.state


def build_harness(
    state_directory,
    clock,
    *,
    coordinator=None,
    identity=None,
    context=None,
    identity_integrity: bool = True,
    discovery_factory=None,
) -> BootHarness:
    foundation = FoundationRuntime()
    foundation.transition_to(SystemState.INITIALIZING)
    registry = LocalWorkerRegistry(state_directory / "workers.json")
    if coordinator is None:
        coordinator = make_coordinator(clock)
    factory = discovery_factory or (lambda worker: coordinator)
    runtime = LocalRuntime(
        foundation_runtime=foundation,
        worker_registry=registry,
        discovery_factory=factory,
        clock=clock,
        event_id_factory=uuid4,
    )
    if identity is None:
        identity = SystemIdentityRepository(
            state_directory / "system-identity.json",
        ).load_or_create("Orchestrator", "local-user")
    if context is None:
        context = build_security_context(identity_integrity=identity_integrity)
    return BootHarness(
        foundation=foundation,
        runtime=runtime,
        registry=registry,
        identity=identity,
        context=context,
        display_name="Worker-001",
        fingerprint=build_device_fingerprint(
            stable_signals={"harness": "failure-injection"},
        ),
    )


def runtime_factory(case: str, tmp_path) -> BootHarness:
    clock = FakeClock(FIXED_TIME)
    if case == "collector_timeout":
        from orchestrator.infrastructure.discovery.windows.hardware import (
            WindowsHardwareCollector,
        )

        coordinator = DiscoveryCoordinator(
            config=DiscoveryConfig(),
            environment=SnapshotCollector("environment", environment_snapshot()),
            hardware=WindowsHardwareCollector(
                FailingRunner(CommandTimeoutError("windows-hardware")),
                clock=clock,
            ),
            software=SnapshotCollector("software", software_snapshot()),
            runtime=SnapshotCollector("runtime", runtime_snapshot()),
            resources=SnapshotCollector("resources", resource_snapshot()),
            clock=clock,
        )
        return build_harness(tmp_path, clock, coordinator=coordinator)
    if case == "powershell_unavailable":
        from orchestrator.infrastructure.discovery.windows.hardware import (
            WindowsHardwareCollector,
        )

        coordinator = DiscoveryCoordinator(
            config=DiscoveryConfig(),
            environment=SnapshotCollector("environment", environment_snapshot()),
            hardware=WindowsHardwareCollector(
                FailingRunner(FileNotFoundError()),
                clock=clock,
            ),
            software=SnapshotCollector("software", software_snapshot()),
            runtime=SnapshotCollector("runtime", runtime_snapshot()),
            resources=SnapshotCollector("resources", resource_snapshot()),
            clock=clock,
        )
        return build_harness(tmp_path, clock, coordinator=coordinator)
    if case == "resource_failure":
        from orchestrator.infrastructure.discovery.windows.resources import (
            WindowsResourceCollector,
        )

        coordinator = DiscoveryCoordinator(
            config=DiscoveryConfig(),
            environment=SnapshotCollector("environment", environment_snapshot()),
            hardware=SnapshotCollector("hardware", hardware_snapshot()),
            software=SnapshotCollector("software", software_snapshot()),
            runtime=SnapshotCollector("runtime", runtime_snapshot()),
            resources=WindowsResourceCollector(
                FailingRunner(CommandTimeoutError("windows-resources")),
                clock=clock,
            ),
            clock=clock,
        )
        return build_harness(tmp_path, clock, coordinator=coordinator)
    if case == "docker_absent":
        return build_harness(
            tmp_path,
            clock,
            coordinator=make_coordinator(clock, docker_available=False),
        )
    if case == "gpu_partial":
        gpu_coordinator = DiscoveryCoordinator(
            config=DiscoveryConfig(),
            environment=SnapshotCollector("environment", environment_snapshot()),
            hardware=SnapshotCollector("hardware", hardware_snapshot(with_gpu=False)),
            software=SnapshotCollector("software", software_snapshot()),
            runtime=SnapshotCollector("runtime", runtime_snapshot()),
            resources=SnapshotCollector("resources", resource_snapshot()),
            clock=clock,
        )
        return build_harness(tmp_path, clock, coordinator=gpu_coordinator)
    if case == "identity_corrupt":
        identity_path = tmp_path / "system-identity.json"
        identity = SystemIdentityRepository(identity_path).load_or_create(
            "Orchestrator",
            "local-user",
        )
        document = json.loads(identity_path.read_text(encoding="utf-8"))
        document["payload"]["name"] = "Tampered"
        identity_path.write_text(json.dumps(document), encoding="utf-8")
        with pytest.raises(IdentityIntegrityError):
            SystemIdentityRepository(identity_path).load_or_create(
                "Orchestrator",
                "local-user",
            )
        return build_harness(
            tmp_path,
            clock,
            identity=identity,
            context=build_security_context(identity_integrity=False),
        )
    if case == "configuration_invalid":
        invalid_coordinator = DiscoveryCoordinator(
            config=DiscoveryConfig(
                enabled_collectors=("environment", "unknown-collector"),
            ),
            environment=SnapshotCollector("environment", environment_snapshot()),
            hardware=SnapshotCollector("hardware", hardware_snapshot()),
            software=SnapshotCollector("software", software_snapshot()),
            runtime=SnapshotCollector("runtime", runtime_snapshot()),
            resources=SnapshotCollector("resources", resource_snapshot()),
            clock=clock,
        )
        return build_harness(tmp_path, clock, coordinator=invalid_coordinator)
    if case == "duplicate_discovery":
        return build_harness(
            tmp_path,
            clock,
            coordinator=ReportCoordinator(duplicate_discovery_report()),
        )
    if case == "event_delivery_failure":
        harness = build_harness(tmp_path, clock)
        harness.failing_event_type = "runtime.local.worker.resolved"
        return harness
    raise AssertionError(f"unknown injection case: {case}")


async def _subscribe_all(bus, received: list[Event], failing_type: str | None, failing_first: bool, failure_counts: dict) -> None:
    async def capture(event: Event) -> None:
        received.append(event)

    async def failing(event: Event) -> None:
        failure_counts[event.event_type] = failure_counts.get(event.event_type, 0) + 1
        raise RuntimeError(f"synthetic handler failure for {event.event_type}")

    if failing_type is not None and failing_first:
        await bus.subscribe(failing_type, failing)
    for event_type in ALL_LOCAL_EVENT_TYPES:
        await bus.subscribe(event_type, capture)
    if failing_type is not None and not failing_first:
        await bus.subscribe(failing_type, failing)


def run_boot(
    harness: BootHarness,
    received: list[Event],
    *,
    failing_type: str | None = None,
    failing_first: bool = True,
    failure_counts: dict | None = None,
):
    if failing_type is None:
        failing_type = harness.failing_event_type

    async def exercise():
        await _subscribe_all(
            harness.foundation.event_bus,
            received,
            failing_type,
            failing_first,
            failure_counts if failure_counts is not None else {},
        )
        return await harness.runtime.bootstrap(
            system_identity=harness.identity,
            security_context=harness.context,
            worker_display_name=harness.display_name,
            fingerprint=harness.fingerprint,
        )

    return asyncio.run(exercise())


CASES = (
    ("collector_timeout", SystemState.DEGRADED),
    ("powershell_unavailable", SystemState.DEGRADED),
    ("docker_absent", SystemState.INITIALIZING),
    ("gpu_partial", SystemState.INITIALIZING),
    ("identity_corrupt", SystemState.LOCKED),
    ("configuration_invalid", SystemState.FAILED),
    ("resource_failure", SystemState.DEGRADED),
    ("duplicate_discovery", SystemState.INITIALIZING),
    ("event_delivery_failure", SystemState.FAILED),
)

CASE_TERMINAL = {
    "collector_timeout": ("runtime.local.degraded", "DISCOVERY_INCOMPLETE"),
    "powershell_unavailable": ("runtime.local.degraded", "DISCOVERY_INCOMPLETE"),
    "resource_failure": ("runtime.local.degraded", "DISCOVERY_INCOMPLETE"),
    "identity_corrupt": ("runtime.local.locked", "SECURITY_INTEGRITY_FAILED"),
    "configuration_invalid": (
        "runtime.local.failed",
        "DISCOVERY_CONFIGURATION_FAILED",
    ),
    "event_delivery_failure": ("runtime.local.failed", "EVENT_PUBLICATION_FAILED"),
}


@pytest.mark.parametrize(("case", "expected_state"), CASES, ids=[c[0] for c in CASES])
def test_failure_injection_matrix(case, expected_state, tmp_path) -> None:
    harness = runtime_factory(case, tmp_path)
    received: list[Event] = []
    result = run_boot(harness, received)

    assert harness.state is expected_state
    assert harness.state is not SystemState.READY
    expected = CASE_TERMINAL.get(case)
    if expected is None:
        assert result is not None
        assert result.worker.trust_state is TrustState.UNVERIFIED
        assert [event.event_type for event in received] == list(SUCCESS_EVENT_TYPES)
        return
    assert result is None
    terminal = received[-1]
    assert terminal.event_type == expected[0]
    assert terminal.payload["reason_code"] == expected[1]
    if case == "identity_corrupt":
        assert terminal.payload["worker_id"] is None
        persisted = json.loads(
            (tmp_path / "system-identity.json").read_text(encoding="utf-8"),
        )
        assert persisted["payload"]["name"] == "Tampered"
    else:
        registered = harness.registry.list()
        assert len(registered) == 1
        assert terminal.payload["worker_id"] == str(registered[0].worker_id)


def test_worker_continuity_corruption_locks_runtime(tmp_path) -> None:
    registry = LocalWorkerRegistry(tmp_path / "workers.json")
    identity = SystemIdentityRepository(
        tmp_path / "system-identity.json",
    ).load_or_create("Orchestrator", "local-user")
    registry.register(
        system_identity=identity,
        display_name="Worker-001",
        fingerprint="sha256:continuity",
        observed_at=FIXED_TIME,
    )
    workers_path = tmp_path / "workers.json"
    document = json.loads(workers_path.read_text(encoding="utf-8"))
    document["workers"].append({**document["workers"][0], "worker_id": str(uuid4())})
    workers_path.write_text(json.dumps(document), encoding="utf-8")

    harness = build_harness(tmp_path, FakeClock(FIXED_TIME), identity=identity)
    received: list[Event] = []
    result = run_boot(harness, received)

    assert result is None
    assert harness.state is SystemState.LOCKED
    assert harness.state is not SystemState.READY
    terminal = received[-1]
    assert terminal.event_type == "runtime.local.locked"
    assert terminal.payload == {
        "worker_id": None,
        "reason_code": "WORKER_CONTINUITY_FAILED",
    }
    # Fail-closed: the corrupted collection is preserved, never repaired.
    reloaded = json.loads(workers_path.read_text(encoding="utf-8"))
    assert len(reloaded["workers"]) == 2


def test_builder_persistence_failure_fails_runtime(tmp_path, monkeypatch) -> None:
    harness = build_harness(tmp_path, FakeClock(FIXED_TIME))
    original_write = AtomicJsonStore.write
    writes = {"count": 0}

    def flaky_write(self, document):
        writes["count"] += 1
        if writes["count"] == 2:
            raise OSError("injected persistence failure")
        return original_write(self, document)

    monkeypatch.setattr(AtomicJsonStore, "write", flaky_write)

    received: list[Event] = []
    result = run_boot(harness, received)

    assert result is None
    assert harness.state is SystemState.FAILED
    assert harness.state is not SystemState.READY
    terminal = received[-1]
    assert terminal.event_type == "runtime.local.failed"
    registered = harness.registry.list()
    assert len(registered) == 1
    assert terminal.payload == {
        "worker_id": str(registered[0].worker_id),
        "reason_code": "PERSISTENCE_FAILED",
    }
    # Enrollment persisted; the failed observation write leaves no partial state.
    assert registered[0].inventory_reference is None
    assert registered[0].resources_reference is None


def test_zero_delivery_failure_preserves_causality(tmp_path) -> None:
    harness = build_harness(tmp_path, FakeClock(FIXED_TIME))
    received: list[Event] = []
    result = run_boot(
        harness,
        received,
        failing_type="runtime.local.worker.resolved",
        failing_first=True,
    )

    assert result is None
    assert harness.state is SystemState.FAILED
    started = received[0]
    failed = received[-1]
    assert started.event_type == "runtime.local.bootstrap.started"
    assert failed.event_type == "runtime.local.failed"
    assert failed.payload["reason_code"] == "EVENT_PUBLICATION_FAILED"
    # Zero delivered handlers: the causal cause is preserved.
    assert failed.causation_id == started.event_id
    assert len({event.correlation_id for event in received}) == 1
    assert len(harness.registry.list()) == 1


def test_partial_delivery_advances_causality(tmp_path) -> None:
    harness = build_harness(tmp_path, FakeClock(FIXED_TIME))
    received: list[Event] = []
    result = run_boot(
        harness,
        received,
        failing_type="runtime.local.worker.resolved",
        failing_first=False,
    )

    assert result is None
    assert harness.state is SystemState.FAILED
    started, resolved, failed = received
    assert started.event_type == "runtime.local.bootstrap.started"
    assert resolved.event_type == "runtime.local.worker.resolved"
    assert failed.event_type == "runtime.local.failed"
    assert failed.payload["reason_code"] == "EVENT_PUBLICATION_FAILED"
    # The partially delivered event becomes the causal cause of the failure.
    assert failed.causation_id == resolved.event_id
    assert resolved.causation_id == started.event_id


def test_degraded_publication_failure_escalates_once(tmp_path) -> None:
    clock = FakeClock(FIXED_TIME)
    coordinator = DiscoveryCoordinator(
        config=DiscoveryConfig(),
        environment=SnapshotCollector("environment", environment_snapshot()),
        hardware=FailingCollector(
            "hardware",
            CollectorFailure("hardware", "CIM_UNAVAILABLE"),
        ),
        software=SnapshotCollector("software", software_snapshot()),
        runtime=SnapshotCollector("runtime", runtime_snapshot()),
        resources=SnapshotCollector("resources", resource_snapshot()),
        clock=clock,
    )
    harness = build_harness(tmp_path, clock, coordinator=coordinator)
    received: list[Event] = []
    failure_counts: dict = {}
    result = run_boot(
        harness,
        received,
        failing_type="runtime.local.degraded",
        failing_first=True,
        failure_counts=failure_counts,
    )

    assert result is None
    assert harness.state is SystemState.FAILED
    assert [event.event_type for event in received] == [
        "runtime.local.bootstrap.started",
        "runtime.local.worker.resolved",
        "runtime.local.discovery.completed",
        "runtime.local.failed",
    ]
    assert received[-1].payload == {
        "worker_id": str(harness.registry.list()[0].worker_id),
        "reason_code": "EVENT_PUBLICATION_FAILED",
    }
    # Exactly one degraded attempt and exactly one failed attempt.
    assert failure_counts.get("runtime.local.degraded") == 1
    assert failure_counts.get("runtime.local.failed") is None


def test_locked_publication_failure_stays_locked(tmp_path) -> None:
    harness = build_harness(
        tmp_path,
        FakeClock(FIXED_TIME),
        context=build_security_context(identity_integrity=False),
    )
    received: list[Event] = []
    result = run_boot(
        harness,
        received,
        failing_type="runtime.local.locked",
        failing_first=True,
    )

    assert result is None
    assert harness.state is SystemState.LOCKED
    assert harness.state is not SystemState.FAILED
    assert [event.event_type for event in received] == [
        "runtime.local.bootstrap.started",
    ]
    assert not harness.registry.list()


def test_terminal_publication_failure_has_no_third_event(tmp_path) -> None:
    invalid_coordinator = DiscoveryCoordinator(
        config=DiscoveryConfig(enabled_collectors=("environment", "unknown-collector")),
        environment=SnapshotCollector("environment", environment_snapshot()),
        hardware=SnapshotCollector("hardware", hardware_snapshot()),
        software=SnapshotCollector("software", software_snapshot()),
        runtime=SnapshotCollector("runtime", runtime_snapshot()),
        resources=SnapshotCollector("resources", resource_snapshot()),
        clock=FakeClock(FIXED_TIME),
    )
    harness = build_harness(tmp_path, FakeClock(FIXED_TIME), coordinator=invalid_coordinator)
    received: list[Event] = []
    failure_counts: dict = {}
    result = run_boot(
        harness,
        received,
        failing_type="runtime.local.failed",
        failing_first=True,
        failure_counts=failure_counts,
    )

    assert result is None
    assert harness.state is SystemState.FAILED
    assert [event.event_type for event in received] == [
        "runtime.local.bootstrap.started",
        "runtime.local.worker.resolved",
    ]
    # No recursion and no third event: the terminal attempt happens once.
    assert failure_counts.get("runtime.local.failed") == 1


def queued_clock(*values: datetime, default: datetime | None = None):
    queue = list(values)

    def clock() -> datetime:
        if queue:
            return queue.pop(0)
        if default is not None:
            return default
        return FIXED_TIME

    return clock


def test_naive_clock_is_unexpected_runtime_failure(tmp_path) -> None:
    harness = build_harness(
        tmp_path,
        FakeClock(datetime(2026, 9, 11, 12, 0)),
    )
    received: list[Event] = []
    result = run_boot(harness, received)

    assert result is None
    assert harness.state is SystemState.FAILED
    # The broken clock also prevents building any terminal event.
    assert received == []
    assert not harness.registry.list()


def test_non_utc_clock_is_unexpected_runtime_failure(tmp_path) -> None:
    harness = build_harness(
        tmp_path,
        FakeClock(datetime(2026, 9, 11, 15, 0, tzinfo=timezone(timedelta(hours=3)))),
    )
    received: list[Event] = []
    result = run_boot(harness, received)

    assert result is None
    assert harness.state is SystemState.FAILED
    # The broken clock also prevents building any terminal event.
    assert received == []
    assert not harness.registry.list()


def test_invalid_clock_while_locked_preserves_lock(tmp_path) -> None:
    harness = build_harness(
        tmp_path,
        queued_clock(FIXED_TIME, default=datetime(2026, 9, 11, 12, 0)),
        context=build_security_context(identity_integrity=False),
    )
    received: list[Event] = []
    result = run_boot(
        harness,
        received,
        failing_type="runtime.local.locked",
        failing_first=False,
    )

    assert result is None
    assert harness.state is SystemState.LOCKED
    assert [event.event_type for event in received] == [
        "runtime.local.bootstrap.started",
    ]
    assert not harness.registry.list()


def test_unexpected_exception_fails_runtime(tmp_path) -> None:
    def broken_factory(worker):
        raise KeyError("injected wiring failure")

    harness = build_harness(
        tmp_path,
        FakeClock(FIXED_TIME),
        discovery_factory=broken_factory,
    )
    received: list[Event] = []
    result = run_boot(harness, received)

    assert result is None
    assert harness.state is SystemState.FAILED
    assert [event.event_type for event in received] == [
        "runtime.local.bootstrap.started",
        "runtime.local.worker.resolved",
        "runtime.local.failed",
    ]
    registered = harness.registry.list()
    assert len(registered) == 1
    assert received[-1].payload == {
        "worker_id": str(registered[0].worker_id),
        "reason_code": "UNEXPECTED_RUNTIME_FAILURE",
    }


def test_zero_subscribers_publication_continues_bootstrap(tmp_path) -> None:
    harness = build_harness(tmp_path, FakeClock(FIXED_TIME))
    result = asyncio.run(
        harness.runtime.bootstrap(
            system_identity=harness.identity,
            security_context=harness.context,
            worker_display_name=harness.display_name,
            fingerprint=harness.fingerprint,
        )
    )

    assert result is not None
    assert harness.state is SystemState.INITIALIZING
    assert harness.state is not SystemState.READY
    assert result.worker.trust_state is TrustState.UNVERIFIED
    assert len(harness.registry.list()) == 1


def test_failed_publication_preserves_persisted_worker(tmp_path) -> None:
    clock = FakeClock(FIXED_TIME)
    coordinator = make_coordinator(clock)
    harness = build_harness(tmp_path, clock, coordinator=coordinator)
    received: list[Event] = []
    result = run_boot(
        harness,
        received,
        failing_type="runtime.local.snapshot.created",
        failing_first=False,
    )

    assert result is None
    assert harness.state is SystemState.FAILED
    # No destructive rollback and no retry: discovery ran exactly once, the
    # enrolled Worker kept its persisted observation and no snapshot is built.
    assert coordinator._ports["environment"].calls == 1
    persisted = harness.registry.list()
    assert len(persisted) == 1
    assert persisted[0].inventory_reference is not None
    assert persisted[0].resources_reference is not None
    assert [event.event_type for event in received] == [
        "runtime.local.bootstrap.started",
        "runtime.local.worker.resolved",
        "runtime.local.discovery.completed",
        "runtime.local.snapshot.created",
        "runtime.local.failed",
    ]
    assert len({event.correlation_id for event in received}) == 1