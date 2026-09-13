"""Deterministic discovery coordinator behavior."""

from datetime import datetime, timedelta, timezone

import pytest

from orchestrator.contracts.discovery import (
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
from orchestrator.discovery.coordinator import (
    DiscoveryConfigurationError,
    DiscoveryCoordinator,
)
from orchestrator.discovery.ports import CollectorFailure, UnsupportedDiscovery

ALL_COLLECTORS = ("environment", "hardware", "software", "runtime", "resources")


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


def runtime_snapshot() -> RuntimeSnapshot:
    return RuntimeSnapshot(
        collected_at=aware_time(),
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


def _snapshot_for(name: str):
    return {
        "environment": environment_snapshot(),
        "hardware": hardware_snapshot(),
        "software": software_snapshot(),
        "runtime": runtime_snapshot(),
        "resources": resource_snapshot(),
    }[name]


class SequenceClock:
    """Returns injected UTC datetimes once per call."""

    def __init__(self, *times: datetime) -> None:
        self._times = list(times)
        self.calls = 0

    def __call__(self) -> datetime:
        value = self._times[min(self.calls, len(self._times) - 1)]
        self.calls += 1
        return value


class FakeCollector:
    def __init__(self, name: str, outcome, recorded: list[str] | None = None) -> None:
        self.name = name
        self.outcome = outcome
        self._recorded = recorded
        self.calls = 0

    def collect(self):
        self.calls += 1
        if self._recorded is not None:
            self._recorded.append(self.name)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def make_coordinator(
    enabled: tuple[str, ...],
    *,
    ports: dict[str, FakeCollector] | None = None,
    clock: SequenceClock | None = None,
) -> DiscoveryCoordinator:
    from orchestrator.config.models import DiscoveryConfig

    defaults = {
        name: FakeCollector(name, _snapshot_for(name)) for name in ALL_COLLECTORS
    }
    if ports:
        defaults.update(ports)
    return DiscoveryCoordinator(
        config=DiscoveryConfig(enabled_collectors=enabled),
        environment=defaults["environment"],
        hardware=defaults["hardware"],
        software=defaults["software"],
        runtime=defaults["runtime"],
        resources=defaults["resources"],
        clock=clock or SequenceClock(aware_time(), aware_time()),
    )


def test_collects_once_in_configured_order() -> None:
    recorded: list[str] = []
    order = ("software", "environment", "hardware", "runtime", "resources")
    ports = {
        name: FakeCollector(name, _snapshot_for(name), recorded=recorded)
        for name in order
    }
    coordinator = make_coordinator(
        order,
        ports=ports,
        clock=SequenceClock(aware_time(), aware_time()),
    )

    report = coordinator.collect()

    assert recorded == list(order)
    assert all(port.calls == 1 for port in ports.values())
    assert [item.collector for item in report.results] == list(order)


def test_rejects_unknown_enabled_collector_before_any_execution() -> None:
    recorded: list[str] = []
    ports = {
        name: FakeCollector(name, _snapshot_for(name), recorded=recorded)
        for name in ALL_COLLECTORS
    }
    coordinator = make_coordinator(
        ("environment", "mystery"),
        ports=ports,
        clock=SequenceClock(aware_time(), aware_time()),
    )

    with pytest.raises(DiscoveryConfigurationError):
        coordinator.collect()

    assert recorded == []
    assert all(port.calls == 0 for port in ports.values())


def test_rejects_duplicate_enabled_collector_before_any_execution() -> None:
    recorded: list[str] = []
    ports = {
        name: FakeCollector(name, _snapshot_for(name), recorded=recorded)
        for name in ALL_COLLECTORS
    }
    coordinator = make_coordinator(
        ("environment", "environment"),
        ports=ports,
        clock=SequenceClock(aware_time(), aware_time()),
    )

    with pytest.raises(DiscoveryConfigurationError):
        coordinator.collect()

    assert recorded == []
    assert all(port.calls == 0 for port in ports.values())


def test_omitted_required_collectors_remain_absent() -> None:
    coordinator = make_coordinator(
        ("environment", "hardware"),
        clock=SequenceClock(aware_time(), aware_time()),
    )

    report = coordinator.collect()

    assert [item.collector for item in report.results] == ["environment", "hardware"]
    assert report.environment == environment_snapshot()
    assert report.software is None
    assert report.resources is None


def test_consolidates_results_in_deterministic_order() -> None:
    coordinator = make_coordinator(
        ALL_COLLECTORS,
        clock=SequenceClock(aware_time(), aware_time()),
    )

    report = coordinator.collect()

    assert [item.collector for item in report.consolidated_results] == sorted(
        ALL_COLLECTORS
    )
    assert all(
        item.status is CollectionStatus.SUCCESS
        for item in report.consolidated_results
    )
def test_unsupported_discovery_yields_unsupported_result() -> None:
    t0 = aware_time()
    t1 = aware_time() + timedelta(seconds=1)
    t2 = aware_time() + timedelta(seconds=2)
    ports = {
        "environment": FakeCollector("environment", environment_snapshot()),
        "hardware": FakeCollector(
            "hardware",
            UnsupportedDiscovery(collector="someone-else", code="PLATFORM_UNSUPPORTED"),
        ),
    }
    coordinator = make_coordinator(
        ("environment", "hardware"),
        ports=ports,
        clock=SequenceClock(t0, t1, t2),
    )

    report = coordinator.collect()

    [result] = [item for item in report.results if item.collector == "hardware"]
    assert result.status is CollectionStatus.UNSUPPORTED
    assert result.snapshot is None
    assert result.failure_code == "PLATFORM_UNSUPPORTED"
    assert result.failure_message is None
    [item] = result.evidence
    assert item.source == "discovery.coordinator"
    assert item.collector == "hardware"
    assert item.timestamp == t1
    assert item.method == "collector-exception"
    assert item.confidence == 1.0
    assert item.normalized_value == "PLATFORM_UNSUPPORTED"
    assert item.raw_reference is None
    assert report.hardware is None
    assert report.failures[0].collector == "hardware"
    assert report.started_at == t0
    assert report.completed_at == t2


def test_collector_failure_yields_failed_result() -> None:
    t0 = aware_time()
    t1 = aware_time() + timedelta(seconds=1)
    t2 = aware_time() + timedelta(seconds=2)
    ports = {
        "resources": FakeCollector(
            "resources",
            CollectorFailure(collector="somewhere-else", code="TIMEOUT"),
        ),
    }
    coordinator = make_coordinator(
        ("resources",),
        ports=ports,
        clock=SequenceClock(t0, t1, t2),
    )

    report = coordinator.collect()

    [result] = report.results
    assert result.collector == "resources"
    assert result.status is CollectionStatus.FAILED
    assert result.snapshot is None
    assert result.failure_code == "TIMEOUT"
    assert result.failure_message is None
    [item] = result.evidence
    assert item.source == "discovery.coordinator"
    assert item.collector == "resources"
    assert item.timestamp == t1
    assert item.method == "collector-exception"
    assert item.confidence == 1.0
    assert item.normalized_value == "TIMEOUT"
    assert item.raw_reference is None
    assert report.failures[0].collector == "resources"
    assert report.started_at == t0
    assert report.completed_at == t2


def test_wrong_snapshot_type_yields_failed_result() -> None:
    ports = {
        "environment": FakeCollector("environment", hardware_snapshot()),
    }
    coordinator = make_coordinator(
        ("environment",),
        ports=ports,
        clock=SequenceClock(aware_time(), aware_time(), aware_time()),
    )

    report = coordinator.collect()

    [result] = report.results
    assert result.collector == "environment"
    assert result.status is CollectionStatus.FAILED
    assert result.snapshot is None
    assert result.failure_code == "snapshot-type-mismatch"
    assert result.failure_message is None
    [item] = result.evidence
    assert item.source == "discovery.coordinator"
    assert item.collector == "environment"
    assert item.method == "collector-contract-validation"
    assert item.confidence == 1.0
    assert item.normalized_value == "snapshot-type-mismatch"
    assert item.raw_reference is None


def test_arbitrary_exception_text_is_absent() -> None:
    ports = {
        "resources": FakeCollector(
            "resources",
            CollectorFailure(collector="corrupted-handler", code="COLLECTOR_FAILED"),
        ),
    }
    coordinator = make_coordinator(
        ("resources",),
        ports=ports,
        clock=SequenceClock(aware_time(), aware_time(), aware_time()),
    )

    report = coordinator.collect()

    assert all(result.failure_message is None for result in report.results)
    assert "corrupted-handler" not in report.model_dump_json()


def test_all_coordinator_timestamps_come_from_injected_clock() -> None:
    t0 = aware_time()
    t1 = aware_time() + timedelta(seconds=1)
    coordinator = make_coordinator(
        ALL_COLLECTORS,
        clock=SequenceClock(t0, t1),
    )

    report = coordinator.collect()

    assert report.started_at == t0
    assert report.completed_at == t1


def test_report_has_no_health_or_capabilities() -> None:
    coordinator = make_coordinator(
        ALL_COLLECTORS,
        clock=SequenceClock(aware_time(), aware_time()),
    )

    report = coordinator.collect()

    assert not hasattr(report, "health")
    assert not hasattr(report, "capabilities")


def test_coordinator_accepts_no_identity_or_security() -> None:
    with pytest.raises(TypeError):
        make_coordinator(
            ALL_COLLECTORS,
            identity_ok=True,  # type: ignore[call-arg]
        )


def test_success_result_preserves_snapshot_evidence() -> None:
    snapshot = environment_snapshot()
    coordinator = make_coordinator(
        ("environment",),
        ports={"environment": FakeCollector("environment", snapshot)},
        clock=SequenceClock(aware_time(), aware_time()),
    )

    [result] = coordinator.collect().results

    assert result.evidence == snapshot.evidence


def test_snapshot_subclass_is_rejected_as_type_mismatch() -> None:
    class DerivedEnvironmentSnapshot(EnvironmentSnapshot):
        pass

    derived = DerivedEnvironmentSnapshot.model_validate(
        environment_snapshot().model_dump(),
    )
    coordinator = make_coordinator(
        ("environment",),
        ports={"environment": FakeCollector("environment", derived)},
        clock=SequenceClock(aware_time(), aware_time(), aware_time()),
    )

    [result] = coordinator.collect().results

    assert result.status is CollectionStatus.FAILED
    assert result.snapshot is None
    assert result.failure_code == "snapshot-type-mismatch"


def test_failure_evidence_rejects_non_utc_clock_value() -> None:
    non_utc = aware_time().astimezone(timezone(timedelta(hours=2)))
    coordinator = make_coordinator(
        ("resources",),
        ports={
            "resources": FakeCollector(
                "resources",
                CollectorFailure("resources", "TIMEOUT"),
            ),
        },
        clock=SequenceClock(aware_time(), non_utc, aware_time()),
    )

    with pytest.raises(ValueError, match="UTC"):
        coordinator.collect()
