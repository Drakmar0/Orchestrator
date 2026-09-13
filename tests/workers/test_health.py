"""Deterministic worker health evaluation."""
from datetime import datetime, timezone

import pytest

from orchestrator.contracts.discovery import (
    CollectionDiagnosticCode,
    CollectionResult,
    CollectionStatus,
    ConsolidatedCollectionResult,
    DiscoveryEvidence,
    EnvironmentSnapshot,
    HardwareSnapshot,
    ResourceSnapshot,
    RuntimeObservation,
    RuntimeSnapshot,
    SoftwareSnapshot,
)
from orchestrator.contracts.system import HealthState
from orchestrator.observability.health import HealthReport


def collected_at() -> datetime:
    return datetime(2026, 9, 11, 12, 30, tzinfo=timezone.utc)


def evidence() -> DiscoveryEvidence:
    return DiscoveryEvidence(
        source="test.source",
        collector="test",
        timestamp=collected_at(),
        method="test",
        confidence=1.0,
        normalized_value=True,
    )


def evidence_with(source: str) -> DiscoveryEvidence:
    return DiscoveryEvidence(
        source=source,
        collector="test",
        timestamp=collected_at(),
        method="test",
        confidence=1.0,
        normalized_value=True,
    )


def success_collection(collector: str, snapshot) -> CollectionResult:
    return CollectionResult(
        collector=collector,
        status=CollectionStatus.SUCCESS,
        snapshot=snapshot,
        evidence=(evidence(),),
    )


def failed_collection(collector: str) -> CollectionResult:
    return CollectionResult(
        collector=collector,
        status=CollectionStatus.FAILED,
        snapshot=None,
        evidence=(evidence(),),
        failure_code="COLLECTOR_FAILED",
        failure_message="injected failure",
    )


def environment_snapshot(*, hostname: str = "host") -> EnvironmentSnapshot:
    return EnvironmentSnapshot(
        collected_at=collected_at(),
        os_name="Windows",
        os_version="10.0",
        architecture="AMD64",
        hostname=hostname,
        locale="en-US",
        timezone="UTC",
        python_version="3.14.6",
        process_architecture="64bit",
        evidence=(evidence(),),
    )


def hardware_snapshot() -> HardwareSnapshot:
    return HardwareSnapshot(
        collected_at=collected_at(),
        manufacturer="Example",
        model="X1",
        cpu_name="CPU",
        physical_cores=4,
        logical_processors=8,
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
        collected_at=collected_at(),
        products=(),
        evidence=(evidence(),),
    )


def resources_snapshot() -> ResourceSnapshot:
    return ResourceSnapshot(
        collected_at=collected_at(),
        metrics=(),
        evidence=(evidence(),),
    )


def docker_runtime(*, available: bool) -> RuntimeObservation:
    return RuntimeObservation(
        name="Docker",
        path="C:/docker.exe" if available else None,
        version="28.0.0" if available else None,
        architecture=None,
        available=available,
        evidence=(evidence(),),
    )


def runtime_snapshot(docker_available: bool) -> RuntimeSnapshot:
    return RuntimeSnapshot(
        collected_at=collected_at(),
        runtimes=(docker_runtime(available=docker_available),),
        evidence=(evidence(),),
    )


def healthy_results(runtimes: RuntimeSnapshot) -> tuple[CollectionResult, ...]:
    return (
        success_collection("environment", environment_snapshot()),
        success_collection("hardware", hardware_snapshot()),
        success_collection("software", software_snapshot()),
        success_collection("runtime", runtimes),
        success_collection("resources", resources_snapshot()),
    )


def test_healthy_identity_security_and_required_collectors_yield_healthy() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(runtimes),
        runtimes=runtimes,
    )

    assert isinstance(report, HealthReport)
    assert report.state is HealthState.HEALTHY
    assert report.checks
    assert all(check.state is HealthState.HEALTHY for check in report.checks)


def test_absent_docker_is_an_optional_warning() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = RuntimeSnapshot(
        collected_at=collected_at(),
        runtimes=(),
        evidence=(evidence(),),
    )
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(runtimes),
        runtimes=runtimes,
    )

    assert report.state is HealthState.WARNING
    docker = next(check for check in report.checks if check.component == "docker")
    assert docker.state is HealthState.WARNING
    identity = next(check for check in report.checks if check.component == "identity")
    assert identity.state is HealthState.HEALTHY


def test_missing_runtime_snapshot_warns_for_absent_docker() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    discovered_runtimes = runtime_snapshot(docker_available=True)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(discovered_runtimes),
        runtimes=None,
    )

    docker = next(check for check in report.checks if check.component == "docker")
    assert docker.state is HealthState.WARNING
    assert report.state is HealthState.WARNING


def test_resource_collector_failure_is_degraded() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    results = healthy_results(runtimes)[:4] + (failed_collection("resources"),)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=results,
        runtimes=runtimes,
    )

    assert report.state is HealthState.DEGRADED
    resources = next(check for check in report.checks if check.component == "resources")
    assert resources.state is HealthState.DEGRADED


@pytest.mark.parametrize(
    ("identity_ok", "security_ok", "component"),
    [
        (False, True, "identity"),
        (True, False, "security"),
    ],
)
def test_identity_or_security_failure_is_critical(
    identity_ok: bool,
    security_ok: bool,
    component: str,
) -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    report = evaluate_worker_health(
        identity_ok=identity_ok,
        security_ok=security_ok,
        collection_results=healthy_results(runtimes),
        runtimes=runtimes,
    )

    assert report.state is HealthState.CRITICAL
    check = next(item for item in report.checks if item.component == component)
    assert check.state is HealthState.CRITICAL


def test_unsupported_required_collector_yields_degraded() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    unsupported = CollectionResult(
        collector="resources",
        status=CollectionStatus.UNSUPPORTED,
        snapshot=None,
        evidence=(evidence(),),
        failure_code="UNSUPPORTED",
        failure_message="platform unsupported",
    )
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(runtimes)[:4] + (unsupported,),
        runtimes=runtimes,
    )

    assert report.state is HealthState.DEGRADED
    resources = next(check for check in report.checks if check.component == "resources")
    assert resources.state is HealthState.DEGRADED


def test_missing_required_collector_degrades_instead_of_healthy() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(runtimes)[:4],
        runtimes=runtimes,
    )

    assert report.state is HealthState.DEGRADED
    resources = next(check for check in report.checks if check.component == "resources")
    assert resources.state is HealthState.DEGRADED


def test_checks_are_sorted_by_component_name() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=False)
    results = healthy_results(runtimes)[:4] + (failed_collection("resources"),)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=False,
        collection_results=results,
        runtimes=runtimes,
    )

    components = [check.component for check in report.checks]
    assert components == sorted(components)
def test_equivalent_duplicates_keep_status_snapshot_and_union_evidence() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    snapshot = environment_snapshot()
    results = (
        success_collection("environment", snapshot),
        CollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=snapshot,
            evidence=(evidence_with("alpha"),),
        ),
    )
    [consolidated] = consolidate_collection_results(results)
    assert isinstance(consolidated, ConsolidatedCollectionResult)
    assert consolidated.status is CollectionStatus.SUCCESS
    assert consolidated.snapshot == snapshot
    assert consolidated.diagnostics == (
        CollectionDiagnosticCode.DUPLICATE_EQUIVALENT,
    )
    assert consolidated.evidence == (evidence_with("alpha"), evidence())


def test_conflicting_success_snapshots_yield_partial_without_snapshot() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    results = (
        success_collection("environment", environment_snapshot()),
        success_collection(
            "environment",
            environment_snapshot(hostname="other-host"),
        ),
    )
    [consolidated] = consolidate_collection_results(results)
    assert consolidated.status is CollectionStatus.PARTIAL
    assert consolidated.snapshot is None
    assert consolidated.diagnostics == (
        CollectionDiagnosticCode.CONFLICTING_PAYLOADS,
    )
    assert consolidated.evidence == (evidence(),)


def test_success_plus_failed_yields_partial_keeping_success_snapshot() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    snapshot = environment_snapshot()
    consolidated = consolidate_collection_results(
        (failed_collection("environment"), success_collection("environment", snapshot))
    )
    assert len(consolidated) == 1
    assert consolidated[0].status is CollectionStatus.PARTIAL
    assert consolidated[0].snapshot == snapshot
    assert consolidated[0].diagnostics == (CollectionDiagnosticCode.MIXED_STATUSES,)


def test_success_plus_partial_yields_partial_using_success_snapshot() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    snapshot = environment_snapshot()
    partial = CollectionResult(
        collector="environment",
        status=CollectionStatus.PARTIAL,
        snapshot=environment_snapshot(hostname="partial-host"),
        evidence=(evidence_with("beta"),),
        failure_code="PARTIAL_DATA",
        failure_message="partial data",
    )
    [consolidated] = consolidate_collection_results(
        (success_collection("environment", snapshot), partial)
    )
    assert consolidated.status is CollectionStatus.PARTIAL
    assert consolidated.snapshot == snapshot
    assert consolidated.diagnostics == (CollectionDiagnosticCode.MIXED_STATUSES,)


def test_no_success_failed_dominates_partial_without_snapshot() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    partial = CollectionResult(
        collector="environment",
        status=CollectionStatus.PARTIAL,
        snapshot=environment_snapshot(),
        evidence=(evidence_with("beta"),),
        failure_code="PARTIAL_DATA",
        failure_message="partial data",
    )
    [consolidated] = consolidate_collection_results(
        (failed_collection("environment"), partial)
    )
    assert consolidated.status is CollectionStatus.FAILED
    assert consolidated.snapshot is None
    assert consolidated.diagnostics == ()
    assert consolidated.evidence == (evidence_with("beta"), evidence())


def test_no_success_partial_beats_unsupported_and_keeps_snapshot() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    snapshot = environment_snapshot()
    partial = CollectionResult(
        collector="environment",
        status=CollectionStatus.PARTIAL,
        snapshot=snapshot,
        evidence=(evidence_with("gamma"),),
        failure_code="PARTIAL_DATA",
        failure_message="partial data",
    )
    unsupported = CollectionResult(
        collector="environment",
        status=CollectionStatus.UNSUPPORTED,
        snapshot=None,
        evidence=(evidence_with("alpha"),),
        failure_code="UNSUPPORTED",
        failure_message="platform unsupported",
    )
    [consolidated] = consolidate_collection_results((unsupported, partial))
    assert consolidated.status is CollectionStatus.PARTIAL
    assert consolidated.snapshot == snapshot
    assert consolidated.diagnostics == ()


def test_exact_duplicate_evidence_is_deduplicated() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    snapshot = environment_snapshot()
    duplicates = (
        success_collection("environment", snapshot),
        success_collection("environment", snapshot),
    )
    [consolidated] = consolidate_collection_results(duplicates)
    assert consolidated.status is CollectionStatus.SUCCESS
    assert consolidated.evidence == (evidence(),)
    assert consolidated.diagnostics == (
        CollectionDiagnosticCode.DUPLICATE_EQUIVALENT,
    )


def test_distinct_or_contradictory_evidence_is_preserved() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    positive = evidence()
    negative = DiscoveryEvidence(
        source="test.source",
        collector="test",
        timestamp=collected_at(),
        method="test",
        confidence=0.5,
        normalized_value=False,
    )
    results = (
        CollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=environment_snapshot(),
            evidence=(positive,),
        ),
        CollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=environment_snapshot(hostname="other-host"),
            evidence=(negative,),
        ),
    )
    [consolidated] = consolidate_collection_results(results)
    assert consolidated.status is CollectionStatus.PARTIAL
    assert consolidated.snapshot is None
    assert len(consolidated.evidence) == 2
    assert set(consolidated.evidence) == {positive, negative}


def test_evidence_is_ordered_canonically_independently_of_input_order() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    snapshot = environment_snapshot()
    alpha = evidence_with("alpha")
    beta = evidence_with("beta")
    results = (
        CollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=snapshot,
            evidence=(beta,),
        ),
        CollectionResult(
            collector="environment",
            status=CollectionStatus.SUCCESS,
            snapshot=snapshot,
            evidence=(alpha,),
        ),
    )
    [forward] = consolidate_collection_results(results)
    [backward] = consolidate_collection_results(tuple(reversed(results)))
    assert forward.evidence == (alpha, beta)
    assert backward.evidence == forward.evidence


def test_consolidation_is_permutation_invariant() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    results = (
        success_collection("environment", environment_snapshot()),
        success_collection("environment", environment_snapshot(hostname="other-host")),
        success_collection("hardware", hardware_snapshot()),
        failed_collection("software"),
    )
    forward = consolidate_collection_results(results)
    backward = consolidate_collection_results(tuple(reversed(results)))
    assert forward == backward


def test_consolidated_output_is_sorted_by_collector() -> None:
    from orchestrator.workers.health import consolidate_collection_results

    results = (
        success_collection("resources", resources_snapshot()),
        success_collection("environment", environment_snapshot()),
        success_collection("hardware", hardware_snapshot()),
    )
    consolidated = consolidate_collection_results(results)
    assert [item.collector for item in consolidated] == [
        "environment",
        "hardware",
        "resources",
    ]



def test_five_required_collectors_participate_in_health() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(runtimes),
        runtimes=runtimes,
    )
    components = {check.component for check in report.checks}
    assert {
        "environment",
        "hardware",
        "software",
        "runtime",
        "resources",
    } <= components
    assert report.state is HealthState.HEALTHY


def test_partial_required_collector_degrades() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    partial = CollectionResult(
        collector="resources",
        status=CollectionStatus.PARTIAL,
        snapshot=resources_snapshot(),
        evidence=(evidence(),),
        failure_code="PARTIAL_DATA",
        failure_message="partial data",
    )
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(runtimes)[:4] + (partial,),
        runtimes=runtimes,
    )
    assert report.state is HealthState.DEGRADED
    resources = next(check for check in report.checks if check.component == "resources")
    assert resources.state is HealthState.DEGRADED


def test_unknown_collector_is_consolidated_but_creates_no_health_check() -> None:
    from orchestrator.workers.health import (
        consolidate_collection_results,
        evaluate_worker_health,
    )

    runtimes = runtime_snapshot(docker_available=True)
    mystery = success_collection("mystery", environment_snapshot())
    results = healthy_results(runtimes) + (mystery,)
    consolidated = consolidate_collection_results(results)
    assert any(item.collector == "mystery" for item in consolidated)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=results,
        runtimes=runtimes,
    )
    assert all(check.component != "mystery" for check in report.checks)
    assert report.state is HealthState.HEALTHY


def test_collection_result_named_identity_does_not_override_identity() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    fake_identity = success_collection("identity", environment_snapshot())
    report = evaluate_worker_health(
        identity_ok=False,
        security_ok=True,
        collection_results=healthy_results(runtimes) + (fake_identity,),
        runtimes=runtimes,
    )
    identity = next(check for check in report.checks if check.component == "identity")
    assert identity.state is HealthState.CRITICAL


def test_collection_result_named_security_does_not_override_security() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    fake_security = success_collection("security", environment_snapshot())
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=False,
        collection_results=healthy_results(runtimes) + (fake_security,),
        runtimes=runtimes,
    )
    security = next(check for check in report.checks if check.component == "security")
    assert security.state is HealthState.CRITICAL


def test_collection_result_named_docker_does_not_override_available_runtime() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    fake_docker = failed_collection("docker")
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(runtimes) + (fake_docker,),
        runtimes=runtimes,
    )
    docker = next(check for check in report.checks if check.component == "docker")
    assert docker.state is HealthState.HEALTHY
def test_success_collection_named_docker_does_not_override_warning() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=False)
    fake_docker = success_collection("docker", environment_snapshot())
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(runtimes) + (fake_docker,),
        runtimes=runtimes,
    )
    docker = next(check for check in report.checks if check.component == "docker")
    assert docker.state is HealthState.WARNING


def test_available_docker_is_healthy() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(runtimes),
        runtimes=runtimes,
    )
    docker = next(check for check in report.checks if check.component == "docker")
    assert docker.state is HealthState.HEALTHY


def test_present_but_unavailable_docker_warns() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=False)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=healthy_results(runtimes),
        runtimes=runtimes,
    )
    docker = next(check for check in report.checks if check.component == "docker")
    assert docker.state is HealthState.WARNING


def test_reversing_results_does_not_change_health_report() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    results = healthy_results(runtimes)[:4] + (failed_collection("resources"),)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=results,
        runtimes=runtimes,
    )
    reversed_report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=tuple(reversed(results)),
        runtimes=runtimes,
    )
    assert reversed_report == report


def test_equivalent_duplicate_does_not_degrade_health() -> None:
    from orchestrator.workers.health import evaluate_worker_health

    runtimes = runtime_snapshot(docker_available=True)
    resources = success_collection("resources", resources_snapshot())
    results = healthy_results(runtimes) + (resources,)
    report = evaluate_worker_health(
        identity_ok=True,
        security_ok=True,
        collection_results=results,
        runtimes=runtimes,
    )
    assert report.state is HealthState.HEALTHY
    resources_check = next(
        check for check in report.checks if check.component == "resources"
    )
    assert resources_check.state is HealthState.HEALTHY
