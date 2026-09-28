"""LocalRuntime bootstrap coordinator for the V0.1-B local runtime.

LocalRuntime owns no additional state machine: every state change delegates to
``foundation_runtime.transition_to()`` and every publication uses only
``foundation_runtime.event_bus.publish_tracked()``.
"""

import shutil
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from orchestrator.config.loader import load_runtime_config
from orchestrator.config.models import RuntimeConfig
from orchestrator.contracts.discovery import (
    CollectionStatus,
    DiscoveryReport,
    EnvironmentSnapshot,
    HardwareSnapshot,
    ResourceSnapshot,
    RuntimeSnapshot,
    SoftwareSnapshot,
)
from orchestrator.contracts.events import Event
from orchestrator.contracts.identity import Identity
from orchestrator.contracts.runtime import (
    LocalRuntimeFailureCode,
    LocalRuntimeSnapshot,
)
from orchestrator.contracts.security import SecurityContext, identity_to_snapshot
from orchestrator.contracts.system import SystemState
from orchestrator.contracts.workers import Worker
from orchestrator.discovery.coordinator import (
    DiscoveryConfigurationError,
    DiscoveryCoordinator,
)
from orchestrator.infrastructure.events.bus import EventDeliveryError
from orchestrator.infrastructure.discovery.runner import DiscoveryCommandRunner
from orchestrator.infrastructure.discovery.windows.environment import (
    WindowsEnvironmentCollector,
)
from orchestrator.infrastructure.discovery.windows.hardware import (
    WINDOWS_HARDWARE_COMMAND,
    WindowsHardwareCollector,
)
from orchestrator.infrastructure.discovery.windows.resources import (
    WINDOWS_RESOURCE_COMMAND,
    WindowsResourceCollector,
)
from orchestrator.infrastructure.discovery.windows.software import (
    RUNTIME_DEFINITIONS,
    WINDOWS_SOFTWARE_COMMAND,
    WindowsRuntimeCollector,
    WindowsSoftwareCollector,
)
from orchestrator.infrastructure.persistence.workers import LocalWorkerRegistry
from orchestrator.operational.contracts.readiness import OperationalReadinessReport
from orchestrator.runtime.bootstrap import FoundationRuntime
from orchestrator.runtime.local_snapshot import (
    IncompleteDiscoveryError,
    build_local_runtime_snapshot,
)
from orchestrator.workers.registry import WorkerContinuityError, WorkerRegistry

_REQUIRED_COLLECTORS = ("environment", "hardware", "software", "runtime", "resources")
_EXPECTED_SNAPSHOT_TYPES: dict[str, type] = {
    "environment": EnvironmentSnapshot,
    "hardware": HardwareSnapshot,
    "software": SoftwareSnapshot,
    "runtime": RuntimeSnapshot,
    "resources": ResourceSnapshot,
}

_SOURCE = "orchestrator.runtime.local"
_PRIORITY = 100


class _InvalidClockError(RuntimeError):
    """The injected clock returned a naive or non-UTC datetime."""


class OperationalReadinessEvaluator(Protocol):
    """Injected operational lifecycle executed after local bootstrap."""

    def evaluate(
        self,
        snapshot: LocalRuntimeSnapshot,
    ) -> OperationalReadinessReport: ...


class LocalRuntime:
    """Coordinate one local runtime bootstrap without a second state machine."""

    def __init__(
        self,
        *,
        foundation_runtime: FoundationRuntime,
        worker_registry: WorkerRegistry,
        discovery_factory: Callable[[Worker], DiscoveryCoordinator],
        clock: Callable[[], datetime],
        event_id_factory: Callable[[], UUID],
        operational_runtime_factory: Callable[
            [FoundationRuntime], OperationalReadinessEvaluator
        ] | None = None,
    ) -> None:
        self._foundation = foundation_runtime
        self._worker_registry = worker_registry
        self._discovery_factory = discovery_factory
        self._clock = clock
        self._event_id_factory = event_id_factory
        self._operational_runtime_factory = operational_runtime_factory
        self._operational_runtime: OperationalReadinessEvaluator | None = None
        self._last_snapshot: LocalRuntimeSnapshot | None = None
        self._correlation_id: UUID | None = None
        self._last_event_id: UUID | None = None

    async def bootstrap(
        self,
        *,
        system_identity: Identity,
        security_context: SecurityContext,
        worker_display_name: str,
        fingerprint: str,
    ) -> LocalRuntimeSnapshot | None:
        if self._foundation.state is not SystemState.INITIALIZING:
            raise RuntimeError(
                "LocalRuntime bootstrap requires FoundationRuntime INITIALIZING",
            )
        self._correlation_id = self._event_id_factory()
        self._last_event_id = None
        worker: Worker | None = None
        try:
            await self._publish(
                "runtime.local.bootstrap.started",
                {"system_identity_id": str(system_identity.identity_id)},
            )
            if not security_context.identity_integrity:
                self._foundation.transition_to(SystemState.LOCKED)
                await self._try_locked_terminal(
                    worker,
                    LocalRuntimeFailureCode.SECURITY_INTEGRITY_FAILED,
                )
                return None

            identity_snapshot = identity_to_snapshot(system_identity)
            try:
                worker = self._worker_registry.register(
                    system_identity=system_identity,
                    display_name=worker_display_name,
                    fingerprint=fingerprint,
                    observed_at=self._read_utc_clock(),
                )
            except WorkerContinuityError:
                self._foundation.transition_to(SystemState.LOCKED)
                await self._try_locked_terminal(
                    worker,
                    LocalRuntimeFailureCode.WORKER_CONTINUITY_FAILED,
                )
                return None
            except OSError:
                return await self._fail_terminal(
                    worker,
                    LocalRuntimeFailureCode.PERSISTENCE_FAILED,
                )

            await self._publish(
                "runtime.local.worker.resolved",
                {
                    "system_identity_id": str(system_identity.identity_id),
                    "worker_id": str(worker.worker_id),
                },
            )
            coordinator = self._discovery_factory(worker)
            try:
                report = coordinator.collect()
            except DiscoveryConfigurationError:
                return await self._fail_terminal(
                    worker,
                    LocalRuntimeFailureCode.DISCOVERY_CONFIGURATION_FAILED,
                )

            complete, failure_count = self._completeness(report)
            await self._publish(
                "runtime.local.discovery.completed",
                {
                    "worker_id": str(worker.worker_id),
                    "complete": complete,
                    "failure_count": failure_count,
                },
            )
            created_at = self._read_utc_clock()
            try:
                snapshot = build_local_runtime_snapshot(
                    report=report,
                    system_identity=identity_snapshot,
                    worker=worker,
                    security_context=security_context,
                    worker_registry=self._worker_registry,
                    created_at=created_at,
                )
            except IncompleteDiscoveryError:
                self._foundation.transition_to(SystemState.DEGRADED)
                await self._try_degraded_terminal(
                    worker,
                    LocalRuntimeFailureCode.DISCOVERY_INCOMPLETE,
                )
                return None
            except OSError:
                return await self._fail_terminal(
                    worker,
                    LocalRuntimeFailureCode.PERSISTENCE_FAILED,
                )

            await self._publish(
                "runtime.local.snapshot.created",
                {
                    "worker_id": str(snapshot.worker.worker_id),
                    "inventory_reference": snapshot.worker.inventory_reference,
                    "resources_reference": snapshot.worker.resources_reference,
                },
            )
            await self._publish(
                "runtime.local.initialized",
                {"worker_id": str(snapshot.worker.worker_id)},
            )
            self._last_snapshot = snapshot
            return snapshot
        except _InvalidClockError:
            return await self._fail_terminal(
                worker,
                LocalRuntimeFailureCode.UNEXPECTED_RUNTIME_FAILURE,
            )
        except EventDeliveryError:
            return await self._fail_terminal(
                worker,
                LocalRuntimeFailureCode.EVENT_PUBLICATION_FAILED,
            )
        except Exception:
            return await self._fail_terminal(
                worker,
                LocalRuntimeFailureCode.UNEXPECTED_RUNTIME_FAILURE,
            )

    def evaluate_operational_readiness(self, snapshot: LocalRuntimeSnapshot):
        """Run operational services explicitly after a successful local boot."""
        if snapshot is not self._last_snapshot:
            raise RuntimeError(
                "operational readiness requires the latest successful snapshot",
            )
        if self._operational_runtime_factory is None:
            raise RuntimeError("operational runtime is not configured")
        if self._operational_runtime is None:
            self._operational_runtime = self._operational_runtime_factory(
                self._foundation,
            )
        return self._operational_runtime.evaluate(snapshot)

    def _completeness(self, report: DiscoveryReport) -> tuple[bool, int]:
        """Strict completeness view using the same rules as the snapshot builder."""
        by_collector = {
            result.collector: result for result in report.consolidated_results
        }
        failure_count = 0
        for name in _REQUIRED_COLLECTORS:
            result = by_collector.get(name)
            if (
                result is None
                or result.status is not CollectionStatus.SUCCESS
                or type(result.snapshot) is not _EXPECTED_SNAPSHOT_TYPES[name]
            ):
                failure_count += 1
        return failure_count == 0, failure_count

    async def _publish(self, event_type: str, payload: dict[str, object]) -> None:
        event = self._build_event(event_type, payload)
        try:
            report = await self._foundation.event_bus.publish_tracked(event)
        except EventDeliveryError as error:
            if error.report.delivered_count > 0:
                self._last_event_id = event.event_id
            raise
        if report.delivered_count > 0:
            self._last_event_id = event.event_id

    def _build_event(self, event_type: str, payload: dict[str, object]) -> Event:
        timestamp = self._read_utc_clock()
        event_id = self._event_id_factory()
        return Event(
            event_id=event_id,
            event_type=event_type,
            timestamp=timestamp,
            source=_SOURCE,
            payload=payload,
            correlation_id=self._correlation_id,
            causation_id=self._last_event_id or self._correlation_id,
            provenance={"component": "local_runtime"},
            priority=_PRIORITY,
        )

    def _read_utc_clock(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise _InvalidClockError("local runtime clock must be timezone-aware")
        if value.utcoffset() != timedelta(0):
            raise _InvalidClockError("local runtime clock must be UTC")
        return value

    def _terminal_payload(
        self,
        worker: Worker | None,
        code: LocalRuntimeFailureCode,
    ) -> dict[str, object]:
        return {
            "worker_id": str(worker.worker_id) if worker is not None else None,
            "reason_code": code.value,
        }

    async def _fail_terminal(
        self,
        worker: Worker | None,
        code: LocalRuntimeFailureCode,
    ) -> None:
        self._foundation.transition_to(SystemState.FAILED)
        await self._try_failed_terminal(worker, code)
        return None

    async def _try_locked_terminal(
        self,
        worker: Worker | None,
        code: LocalRuntimeFailureCode,
    ) -> None:
        try:
            await self._publish(
                "runtime.local.locked",
                self._terminal_payload(worker, code),
            )
        except Exception:
            pass

    async def _try_degraded_terminal(
        self,
        worker: Worker | None,
        code: LocalRuntimeFailureCode,
    ) -> None:
        try:
            await self._publish(
                "runtime.local.degraded",
                self._terminal_payload(worker, code),
            )
        except EventDeliveryError:
            failure_code = LocalRuntimeFailureCode.EVENT_PUBLICATION_FAILED
        except Exception:
            failure_code = LocalRuntimeFailureCode.UNEXPECTED_RUNTIME_FAILURE
        else:
            return
        self._foundation.transition_to(SystemState.FAILED)
        await self._try_failed_terminal(worker, failure_code)

    async def _try_failed_terminal(
        self,
        worker: Worker | None,
        code: LocalRuntimeFailureCode,
    ) -> None:
        try:
            await self._publish(
                "runtime.local.failed",
                self._terminal_payload(worker, code),
            )
        except Exception:
            pass


def utc_clock() -> datetime:
    """Return the current UTC time as the local runtime default clock."""
    return datetime.now(timezone.utc)


def build_default_windows_coordinator(config: RuntimeConfig) -> DiscoveryCoordinator:
    """Build the five read-only Windows collectors behind one fixed runner."""
    runner = DiscoveryCommandRunner(
        specs={
            "windows-hardware": WINDOWS_HARDWARE_COMMAND,
            "windows-software": WINDOWS_SOFTWARE_COMMAND,
            "windows-resources": WINDOWS_RESOURCE_COMMAND,
            **{
                definition.command_id: definition.command
                for definition in RUNTIME_DEFINITIONS
            },
        },
        max_output_chars=config.discovery.max_output_chars,
    )
    return DiscoveryCoordinator(
        config=config.discovery,
        environment=WindowsEnvironmentCollector(clock=utc_clock),
        hardware=WindowsHardwareCollector(runner, clock=utc_clock),
        software=WindowsSoftwareCollector(runner, clock=utc_clock),
        runtime=WindowsRuntimeCollector(shutil.which, runner, clock=utc_clock),
        resources=WindowsResourceCollector(runner, clock=utc_clock),
        clock=utc_clock,
    )


def build_local_runtime(
    *,
    config_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, object] | None = None,
    operational_runtime_factory: Callable[
        [FoundationRuntime], OperationalReadinessEvaluator
    ] | None = None,
) -> LocalRuntime:
    """Load validated configuration and wire local persistence and discovery."""
    config = load_runtime_config(
        config_path=config_path,
        environ=environ or {},
        overrides=overrides or {},
    )
    foundation = FoundationRuntime()
    foundation.transition_to(SystemState.INITIALIZING)
    coordinator = build_default_windows_coordinator(config)
    return LocalRuntime(
        foundation_runtime=foundation,
        worker_registry=LocalWorkerRegistry(config.state_directory / "workers.json"),
        discovery_factory=lambda worker: coordinator,
        clock=utc_clock,
        event_id_factory=uuid4,
        operational_runtime_factory=operational_runtime_factory,
    )
