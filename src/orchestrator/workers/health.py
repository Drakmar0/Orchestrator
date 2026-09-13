"""Deterministic worker health evaluation from identity, security and discovery."""

import json

from orchestrator.contracts.discovery import (
    CollectionDiagnosticCode,
    CollectionResult,
    CollectionStatus,
    ConsolidatedCollectionResult,
    DiscoveryEvidence,
    DiscoverySnapshot,
    RuntimeSnapshot,
)
from orchestrator.contracts.system import HealthState
from orchestrator.observability.health import HealthCheck, HealthRegistry, HealthReport

REQUIRED_COLLECTORS = ("environment", "hardware", "software", "runtime", "resources")


def consolidate_collection_results(
    results: tuple[CollectionResult, ...],
) -> tuple[ConsolidatedCollectionResult, ...]:
    """Group collection results by collector in a pure, deterministic way.

    The output is ordered by collector name and is identical for any
    permutation of the same inputs.
    """
    grouped: dict[str, list[CollectionResult]] = {}
    for result in results:
        grouped.setdefault(result.collector, []).append(result)
    return tuple(
        _consolidate_group(grouped[collector]) for collector in sorted(grouped)
    )


def _consolidate_group(
    group: list[CollectionResult],
) -> ConsolidatedCollectionResult:
    evidence = _distinct_evidence(group)
    diagnostics: set[CollectionDiagnosticCode] = set()
    if _has_equivalent_duplicates(group):
        diagnostics.add(CollectionDiagnosticCode.DUPLICATE_EQUIVALENT)

    success = [result for result in group if result.status is CollectionStatus.SUCCESS]
    if success:
        has_conflicting_success = (
            len({_snapshot_key(result.snapshot) for result in success}) > 1
        )
        has_mixed = len(success) != len(group)
        if has_conflicting_success:
            diagnostics.add(CollectionDiagnosticCode.CONFLICTING_PAYLOADS)
        if has_mixed:
            diagnostics.add(CollectionDiagnosticCode.MIXED_STATUSES)
        if has_mixed or has_conflicting_success:
            status = CollectionStatus.PARTIAL
            snapshot = None if has_conflicting_success else success[0].snapshot
        else:
            status = CollectionStatus.SUCCESS
            snapshot = success[0].snapshot
    else:
        status, snapshot = _no_success_outcome(group, diagnostics)

    return ConsolidatedCollectionResult(
        collector=group[0].collector,
        status=status,
        snapshot=snapshot,
        evidence=evidence,
        diagnostics=tuple(sorted(diagnostics, key=lambda code: code.value)),
    )


def _no_success_outcome(
    group: list[CollectionResult],
    diagnostics: set[CollectionDiagnosticCode],
) -> tuple[CollectionStatus, DiscoverySnapshot | None]:
    precedence = {
        CollectionStatus.FAILED: 3,
        CollectionStatus.PARTIAL: 2,
        CollectionStatus.UNSUPPORTED: 1,
    }
    status = max((result.status for result in group), key=precedence.__getitem__)
    snapshot: DiscoverySnapshot | None = None
    if status is CollectionStatus.PARTIAL:
        snapshot_bearers = [result for result in group if result.snapshot is not None]
        distinct = {_snapshot_key(result.snapshot) for result in snapshot_bearers}
        if len(distinct) > 1:
            diagnostics.add(CollectionDiagnosticCode.CONFLICTING_PAYLOADS)
        elif snapshot_bearers:
            snapshot = snapshot_bearers[0].snapshot
    return status, snapshot


def _has_equivalent_duplicates(group: list[CollectionResult]) -> bool:
    keys = [(_snapshot_key(result.snapshot), result.status) for result in group]
    return len(keys) != len(set(keys))


def _snapshot_key(snapshot: DiscoverySnapshot | None) -> str | None:
    if snapshot is None:
        return None
    return json.dumps(
        snapshot.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )


def _evidence_key(item: DiscoveryEvidence) -> str:
    return json.dumps(
        item.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )


def _distinct_evidence(group: list[CollectionResult]) -> tuple[DiscoveryEvidence, ...]:
    seen: set[str] = set()
    distinct: list[DiscoveryEvidence] = []
    for result in group:
        for item in result.evidence:
            key = _evidence_key(item)
            if key not in seen:
                seen.add(key)
                distinct.append(item)
    return tuple(sorted(distinct, key=_evidence_key))


def evaluate_worker_health(
    *,
    identity_ok: bool,
    security_ok: bool,
    collection_results: tuple[CollectionResult, ...],
    runtimes: RuntimeSnapshot | None = None,
) -> HealthReport:
    """Aggregate identity, security, collector and runtime health through HealthRegistry."""
    registry = HealthRegistry()
    registry.update(
        HealthCheck(
            component="identity",
            state=HealthState.HEALTHY if identity_ok else HealthState.CRITICAL,
        )
    )
    registry.update(
        HealthCheck(
            component="security",
            state=HealthState.HEALTHY if security_ok else HealthState.CRITICAL,
        )
    )
    by_collector = {
        result.collector: result
        for result in consolidate_collection_results(collection_results)
    }
    for collector in REQUIRED_COLLECTORS:
        registry.update(
            HealthCheck(
                component=collector,
                state=_consolidated_state(by_collector.get(collector)),
            )
        )
    docker = None
    if runtimes is not None:
        docker = next(
            (item for item in runtimes.runtimes if item.name == "Docker"),
            None,
        )
    registry.update(
        HealthCheck(
            component="docker",
            state=(
                HealthState.HEALTHY
                if docker is not None and docker.available
                else HealthState.WARNING
            ),
        )
    )
    return registry.report()


def _consolidated_state(result: ConsolidatedCollectionResult | None) -> HealthState:
    if result is None:
        return HealthState.DEGRADED
    if result.status is CollectionStatus.SUCCESS:
        return HealthState.HEALTHY
    return HealthState.DEGRADED
