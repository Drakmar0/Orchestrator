"""Two-Boot integration gate for the V0.1-B local runtime (Task 13).

Boot 1 and Boot 2 reuse the same real persisted state directory
(``system-identity.json`` and ``workers.json``) with deterministic fake
collectors, proving Worker continuity, isolated event causal chains and a
prohibited ``READY`` state across two independent boots.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from orchestrator.config.loader import load_runtime_config
from orchestrator.config.models import DiscoveryConfig
from orchestrator.contracts.capabilities import CapabilityState
from orchestrator.contracts.discovery import (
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
from orchestrator.contracts.events import Event
from orchestrator.contracts.identity import Identity
from orchestrator.contracts.security import TrustState
from orchestrator.contracts.system import SystemState
from orchestrator.discovery.coordinator import DiscoveryCoordinator
from orchestrator.discovery.fingerprint import build_device_fingerprint
from orchestrator.infrastructure.persistence.identity import SystemIdentityRepository
from orchestrator.infrastructure.persistence.workers import LocalWorkerRegistry
from orchestrator.runtime.bootstrap import FoundationRuntime
from orchestrator.runtime.local_runtime import LocalRuntime
from orchestrator.security.context import build_security_context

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


def hardware_snapshot() -> HardwareSnapshot:
    return HardwareSnapshot(
        collected_at=FIXED_TIME,
        manufacturer="Integration",
        model="Harness-01",
        cpu_name="Harness CPU",
        physical_cores=8,
        logical_processors=16,
        memory_bytes=16 * 1024**3,
        storage=(),
        accelerators=(),
        firmware_version="1.0",
        network_interfaces=(),
        power_source="AC",
        evidence=(deterministic_evidence("hardware"),),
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


def runtime_snapshot(docker_available: bool) -> RuntimeSnapshot:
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


class DeterministicCollector:
    def __init__(self, name: str, snapshot) -> None:
        self.name = name
        self._snapshot = snapshot
        self.calls = 0

    def collect(self):
        self.calls += 1
        return self._snapshot


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self._current = start

    def advance(self, seconds: float) -> None:
        self._current = self._current + timedelta(seconds=seconds)

    def __call__(self) -> datetime:
        return self._current


def make_coordinator(clock, *, docker_available: bool = True) -> DiscoveryCoordinator:
    return DiscoveryCoordinator(
        config=DiscoveryConfig(),
        environment=DeterministicCollector("environment", environment_snapshot()),
        hardware=DeterministicCollector("hardware", hardware_snapshot()),
        software=DeterministicCollector("software", software_snapshot()),
        runtime=DeterministicCollector("runtime", runtime_snapshot(docker_available)),
        resources=DeterministicCollector("resources", resource_snapshot()),
        clock=clock,
    )


def make_id_factory():
    ids: list[UUID] = []

    def factory() -> UUID:
        value = uuid4()
        ids.append(value)
        return value

    return factory, ids


class BootHarness:
    def __init__(
        self,
        *,
        foundation: FoundationRuntime,
        runtime: LocalRuntime,
        identity: Identity,
        context,
        display_name: str,
        fingerprint: str,
    ) -> None:
        self.foundation = foundation
        self.runtime = runtime
        self.identity = identity
        self.context = context
        self.display_name = display_name
        self.fingerprint = fingerprint

    @property
    def state(self) -> SystemState:
        return self.foundation.state


def build_boot(
    state_directory,
    clock,
    event_id_factory,
    *,
    identity_integrity: bool = True,
    docker_available: bool = True,
    identity: Identity | None = None,
    context=None,
) -> BootHarness:
    foundation = FoundationRuntime()
    foundation.transition_to(SystemState.INITIALIZING)
    registry = LocalWorkerRegistry(state_directory / "workers.json")
    coordinator = make_coordinator(clock, docker_available=docker_available)
    runtime = LocalRuntime(
        foundation_runtime=foundation,
        worker_registry=registry,
        discovery_factory=lambda worker: coordinator,
        clock=clock,
        event_id_factory=event_id_factory,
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
        identity=identity,
        context=context,
        display_name="Worker-001",
        fingerprint=build_device_fingerprint(stable_signals={"harness": "two-boot"}),
    )


async def capture_events(bus, received: list[Event]) -> None:
    async def capture(event: Event) -> None:
        received.append(event)

    for event_type in ALL_LOCAL_EVENT_TYPES:
        await bus.subscribe(event_type, capture)


def run_boot(harness: BootHarness, received: list[Event]):
    asyncio.run(capture_events(harness.foundation.event_bus, received))
    return asyncio.run(
        harness.runtime.bootstrap(
            system_identity=harness.identity,
            security_context=harness.context,
            worker_display_name=harness.display_name,
            fingerprint=harness.fingerprint,
        )
    )


def test_build_local_runtime_loads_config_and_wires_local_runtime(tmp_path) -> None:
    from orchestrator.runtime.local_runtime import build_local_runtime

    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"state_directory": str(tmp_path)}),
        encoding="utf-8",
    )

    runtime = build_local_runtime(config_path=config_path, environ={}, overrides={})

    identity = SystemIdentityRepository(
        tmp_path / "system-identity.json",
    ).load_or_create("Orchestrator", "local-user")
    arguments = {
        "system_identity": identity,
        "security_context": build_security_context(identity_integrity=False),
        "worker_display_name": "Worker-001",
        "fingerprint": build_device_fingerprint(stable_signals={"harness": "wiring"}),
    }

    result = asyncio.run(runtime.bootstrap(**arguments))

    assert result is None
    with pytest.raises(RuntimeError):
        asyncio.run(runtime.bootstrap(**arguments))


def test_two_boot_integration_shares_persistence_and_isolates_causality(
    tmp_path,
) -> None:
    first_events: list[Event] = []
    second_events: list[Event] = []

    first_id_factory, first_ids = make_id_factory()
    second_id_factory, second_ids = make_id_factory()

    first_harness = build_boot(
        tmp_path,
        FakeClock(FIXED_TIME),
        first_id_factory,
    )
    first = run_boot(first_harness, first_events)
    assert first is not None

    second_harness = build_boot(
        tmp_path,
        FakeClock(FIXED_TIME + timedelta(seconds=5)),
        second_id_factory,
    )
    second = run_boot(second_harness, second_events)
    assert second is not None

    # Persistent identity continuity across boots (real persistence).
    assert second.system_identity.identity_id == first.system_identity.identity_id
    assert second.worker.worker_id == first.worker.worker_id
    assert second.worker.identity.identity_id == first.worker.identity.identity_id

    # Exactly one persisted Worker across both boots.
    persisted = LocalWorkerRegistry(tmp_path / "workers.json").list()
    assert len(persisted) == 1
    assert persisted[0].worker_id == first.worker.worker_id

    # A new correlation id per boot, causal chains fully isolated.
    first_correlation = first_events[0].correlation_id
    second_correlation = second_events[0].correlation_id
    assert first_correlation != second_correlation
    assert first_correlation == first_ids[0]
    assert second_correlation == second_ids[0]
    assert {event.correlation_id for event in first_events} == {first_correlation}
    assert {event.correlation_id for event in second_events} == {second_correlation}

    # Fresh event ids per boot; no shared identifiers at all.
    first_ids_set = {event.event_id for event in first_events}
    second_ids_set = {event.event_id for event in second_events}
    assert not first_ids_set & second_ids_set
    assert not first_ids_set & {second_correlation}
    assert not second_ids_set & {first_correlation}

    # First event of every boot is rooted in its own correlation id.
    assert first_events[0].causation_id == first_correlation
    assert second_events[0].causation_id == second_correlation
    # Causal chains only advance within their own boot.
    assert first_events[1].causation_id == first_events[0].event_id
    assert second_events[1].causation_id == second_events[0].event_id

    # Success keeps INITIALIZING; READY never appears anywhere.
    assert first_harness.state is SystemState.INITIALIZING
    assert second_harness.state is SystemState.INITIALIZING
    assert [event.event_type for event in first_events] == list(SUCCESS_EVENT_TYPES)
    assert [event.event_type for event in second_events] == list(SUCCESS_EVENT_TYPES)

    # Trust is preserved, never elevated, and never VERIFIED automatically.
    assert first.worker.trust_state is TrustState.UNVERIFIED
    assert second.worker.trust_state is TrustState.UNVERIFIED
    assert second.worker.identity.trust_level == first.worker.identity.trust_level
    assert second.worker.identity.trust_level == 25
    reloaded = SystemIdentityRepository(
        tmp_path / "system-identity.json",
    ).load_or_create("Orchestrator", "local-user")
    assert reloaded.identity_id == first.system_identity.identity_id
    assert reloaded.trust_level == 100

    # Snapshots may differ across boots; monotonic observation is required.
    assert second.created_at > first.created_at

    # Observed capability never becomes authorization.
    for observation in second.capabilities:
        assert observation.state in {
            CapabilityState.OBSERVED,
            CapabilityState.UNAVAILABLE,
            CapabilityState.DEGRADED,
            CapabilityState.UNSUPPORTED,
        }