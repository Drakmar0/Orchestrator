"""Deterministic discovery coordinator producing immutable reports."""

from collections.abc import Callable
from datetime import datetime, timedelta

from orchestrator.config.models import DiscoveryConfig
from orchestrator.contracts.discovery import (
    CollectionResult,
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
from orchestrator.discovery.ports import (
    Collector,
    CollectorFailure,
    UnsupportedDiscovery,
)
from orchestrator.workers.health import consolidate_collection_results


class DiscoveryConfigurationError(ValueError):
    """The enabled collector list is unknown or contains duplicates."""


_PORT_TYPES: dict[str, type] = {
    "environment": EnvironmentSnapshot,
    "hardware": HardwareSnapshot,
    "software": SoftwareSnapshot,
    "runtime": RuntimeSnapshot,
    "resources": ResourceSnapshot,
}


class DiscoveryCoordinator:
    """Execute enabled typed collector ports exactly once and consolidate."""

    def __init__(
        self,
        *,
        config: DiscoveryConfig,
        environment: Collector[EnvironmentSnapshot],
        hardware: Collector[HardwareSnapshot],
        software: Collector[SoftwareSnapshot],
        runtime: Collector[RuntimeSnapshot],
        resources: Collector[ResourceSnapshot],
        clock: Callable[[], datetime],
    ) -> None:
        self._config = config
        self._ports: dict[str, Collector] = {
            "environment": environment,
            "hardware": hardware,
            "software": software,
            "runtime": runtime,
            "resources": resources,
        }
        self._clock = clock

    def collect(self) -> DiscoveryReport:
        enabled = self._validate_enabled()
        started_at = self._clock_value()
        results = [self._collect(name) for name in enabled]
        completed_at = self._clock_value()
        return DiscoveryReport(
            results=tuple(results),
            consolidated_results=consolidate_collection_results(tuple(results)),
            started_at=started_at,
            completed_at=completed_at,
        )

    def _validate_enabled(self) -> tuple[str, ...]:
        enabled = self._config.enabled_collectors
        unknown = sorted(name for name in enabled if name not in self._ports)
        if unknown:
            raise DiscoveryConfigurationError(
                f"unknown enabled collectors: {unknown}",
            )
        if len(set(enabled)) != len(enabled):
            raise DiscoveryConfigurationError(
                "duplicate enabled collectors",
            )
        return tuple(enabled)

    def _collect(self, name: str) -> CollectionResult:
        try:
            snapshot = self._ports[name].collect()
        except UnsupportedDiscovery as exc:
            return self._failure_result(
                name,
                exc.code,
                CollectionStatus.UNSUPPORTED,
            )
        except CollectorFailure as exc:
            return self._failure_result(
                name,
                exc.code,
                CollectionStatus.FAILED,
            )
        if type(snapshot) is not _PORT_TYPES[name]:
            return self._failure_result(
                name,
                "snapshot-type-mismatch",
                CollectionStatus.FAILED,
                method="collector-contract-validation",
            )
        return CollectionResult(
            collector=name,
            status=CollectionStatus.SUCCESS,
            snapshot=snapshot,
            evidence=snapshot.evidence,
        )

    def _failure_result(
        self,
        name: str,
        code: str,
        status: CollectionStatus,
        *,
        method: str = "collector-exception",
    ) -> CollectionResult:
        evidence = DiscoveryEvidence(
            source="discovery.coordinator",
            collector=name,
            timestamp=self._clock_value(),
            method=method,
            confidence=1.0,
            normalized_value=code,
            raw_reference=None,
        )
        return CollectionResult(
            collector=name,
            status=status,
            snapshot=None,
            evidence=(evidence,),
            failure_code=code,
            failure_message=None,
        )

    def _clock_value(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("coordinator clock must be timezone-aware")
        if value.utcoffset() != timedelta(0):
            raise ValueError("coordinator clock must be UTC")
        return value
