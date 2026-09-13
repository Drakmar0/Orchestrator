"""Strict immutable local runtime snapshot construction."""

import hashlib
import json
from datetime import datetime, timedelta

from orchestrator.capabilities.discovery import observe_capabilities
from orchestrator.contracts.capabilities import CapabilityObservation
from orchestrator.contracts.discovery import (
    CollectionStatus,
    DiscoveryEvidence,
    DiscoveryReport,
    DiscoverySnapshot,
    EnvironmentSnapshot,
    HardwareSnapshot,
    ResourceSnapshot,
    RuntimeSnapshot,
    SoftwareSnapshot,
)
from orchestrator.contracts.runtime import LocalRuntimeSnapshot
from orchestrator.contracts.security import IdentitySnapshot, SecurityContext
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import Worker, WorkerStatus
from orchestrator.workers.health import evaluate_worker_health
from orchestrator.workers.registry import WorkerRegistry

REQUIRED_COLLECTORS = ("environment", "hardware", "software", "runtime", "resources")

_EXPECTED_TYPES: dict[str, type] = {
    "environment": EnvironmentSnapshot,
    "hardware": HardwareSnapshot,
    "software": SoftwareSnapshot,
    "runtime": RuntimeSnapshot,
    "resources": ResourceSnapshot,
}


class IncompleteDiscoveryError(RuntimeError):
    """Discovery did not produce all five required SUCCESS snapshots."""

    def __init__(self, missing_collectors: list[str]) -> None:
        self.missing_collectors = tuple(missing_collectors)
        super().__init__(
            "incomplete discovery, missing collectors: "
            f"{', '.join(self.missing_collectors)}",
        )


def build_local_runtime_snapshot(
    *,
    report: DiscoveryReport,
    system_identity: IdentitySnapshot,
    worker: Worker,
    security_context: SecurityContext,
    worker_registry: WorkerRegistry,
    created_at: datetime,
) -> LocalRuntimeSnapshot:
    """Build a deeply immutable snapshot or raise ``IncompleteDiscoveryError``."""
    _require_utc(created_at)
    environment, hardware, software, runtimes, resources = _required_snapshots(report)
    health_report = evaluate_worker_health(
        identity_ok=True,
        security_ok=security_context.identity_integrity,
        collection_results=report.results,
        runtimes=runtimes,
    )
    capabilities = observe_capabilities(runtimes)
    updated_worker = worker_registry.update_observation(
        _updated_worker(
            worker=worker,
            health=health_report.state,
            capabilities=capabilities,
            observed_at=created_at,
            inventory_reference=_content_reference(hardware),
            resources_reference=_content_reference(resources),
        )
    )
    return LocalRuntimeSnapshot(
        system_identity=system_identity,
        worker=updated_worker,
        environment=environment,
        hardware=hardware,
        software=software,
        runtimes=runtimes,
        resources=resources,
        security_context=security_context,
        health=health_report.state,
        capabilities=capabilities,
        evidence=_final_evidence(report),
        created_at=created_at,
    )


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("created_at must be timezone-aware")
    if value.utcoffset() != timedelta(0):
        raise ValueError("created_at must be UTC")


def _required_snapshots(
    report: DiscoveryReport,
) -> tuple[
    EnvironmentSnapshot,
    HardwareSnapshot,
    SoftwareSnapshot,
    RuntimeSnapshot,
    ResourceSnapshot,
]:
    by_collector = {
        result.collector: result for result in report.consolidated_results
    }
    missing: list[str] = []
    snapshots: dict[str, DiscoverySnapshot] = {}
    for name in REQUIRED_COLLECTORS:
        result = by_collector.get(name)
        if (
            result is None
            or result.status is not CollectionStatus.SUCCESS
            or type(result.snapshot) is not _EXPECTED_TYPES[name]
        ):
            missing.append(name)
        elif result.snapshot is not None:
            snapshots[name] = result.snapshot
    if missing:
        raise IncompleteDiscoveryError(missing)
    return (
        snapshots["environment"],
        snapshots["hardware"],
        snapshots["software"],
        snapshots["runtime"],
        snapshots["resources"],
    )


def _updated_worker(
    *,
    worker: Worker,
    health: HealthState,
    capabilities: tuple[CapabilityObservation, ...],
    observed_at: datetime,
    inventory_reference: str,
    resources_reference: str,
) -> Worker:
    return Worker(
        worker_id=worker.worker_id,
        system_identity_id=worker.system_identity_id,
        identity=worker.identity,
        worker_type=worker.worker_type,
        status=_worker_status(health),
        trust_state=worker.trust_state,
        health=health,
        fingerprint=worker.fingerprint,
        inventory_reference=inventory_reference,
        resources_reference=resources_reference,
        capability_observations=capabilities,
        observed_at=observed_at,
        provenance=worker.provenance,
    )


def _worker_status(state: HealthState) -> WorkerStatus:
    if state is HealthState.CRITICAL:
        return WorkerStatus.LOCKED
    if state is HealthState.DEGRADED:
        return WorkerStatus.DEGRADED
    return WorkerStatus.ACTIVE


def _content_reference(snapshot) -> str:
    canonical = json.dumps(
        snapshot.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _canonical_json(value: DiscoveryEvidence) -> str:
    return json.dumps(
        value.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _final_evidence(report: DiscoveryReport) -> tuple[DiscoveryEvidence, ...]:
    seen: set[str] = set()
    distinct: list[DiscoveryEvidence] = []
    for item in report.evidence:
        key = _canonical_json(item)
        if key not in seen:
            seen.add(key)
            distinct.append(item)
    return tuple(sorted(distinct, key=_canonical_json))
