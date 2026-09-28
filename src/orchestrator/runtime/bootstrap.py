"""Bootstrap runtime for the V0.1-A foundation kernel."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from uuid import UUID, uuid4

from orchestrator.contracts.events import Event
from orchestrator.contracts.system import HealthState, SystemState
from orchestrator.infrastructure.events.bus import EventBus
from orchestrator.observability.health import HealthCheck, HealthRegistry
from orchestrator.observability.logging import (
    configure_logging,
    correlation_context,
)


ComponentInitializer = Callable[[], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class BootstrapComponent:
    """An additional component initialized during foundation bootstrap."""

    name: str
    initialize: ComponentInitializer
    critical: bool = True


_ALLOWED_TRANSITIONS: dict[SystemState, frozenset[SystemState]] = {
    SystemState.CREATED: frozenset({SystemState.INITIALIZING}),
    SystemState.INITIALIZING: frozenset(
        {
            SystemState.DEGRADED,
            SystemState.LOCKED,
            SystemState.FAILED,
            SystemState.READY,
        },
    ),
    SystemState.DEGRADED: frozenset({SystemState.LOCKED, SystemState.FAILED}),
}


class FoundationRuntime:
    """Initialize the foundation and expose its approved state transitions."""

    def __init__(
        self,
        components: Sequence[BootstrapComponent] = (),
    ) -> None:
        component_list = tuple(components)
        component_names = [component.name for component in component_list]
        if len(component_names) != len(set(component_names)):
            raise ValueError("Bootstrap component names must be unique")
        reserved_names = {"logging", "event_bus", "health_registry"}
        if reserved_names.intersection(component_names):
            raise ValueError("Foundation component names are reserved")

        self._state = SystemState.CREATED
        self.correlation_id = uuid4()
        self.logger: logging.Logger = configure_logging(
            f"orchestrator.runtime.{self.correlation_id}",
        )
        self.event_bus = EventBus()
        self.health_registry = HealthRegistry()
        self._components = component_list
        self._last_event_id: UUID = self.correlation_id

    @property
    def state(self) -> SystemState:
        return self._state

    def transition_to(self, target: SystemState) -> None:
        """Move the foundation to ``target`` through the approved table."""
        allowed = _ALLOWED_TRANSITIONS.get(self._state, frozenset())
        if target is not self._state and target not in allowed:
            raise RuntimeError(
                f"Invalid foundation state transition: {self._state} -> {target}",
            )
        self._state = target

    async def bootstrap(self) -> None:
        if self._state is not SystemState.CREATED:
            raise RuntimeError("FoundationRuntime can only bootstrap once")

        self.transition_to(SystemState.INITIALIZING)
        with correlation_context(self.correlation_id):
            try:
                await self._run_bootstrap()
            except Exception as error:
                self.transition_to(SystemState.FAILED)
                self.health_registry.update(
                    HealthCheck(
                        component="event_bus",
                        state=HealthState.CRITICAL,
                    ),
                )
                try:
                    await self._emit(
                        "system.bootstrap.failed",
                        {
                            "component": "event_bus",
                            "error_type": type(error).__name__,
                            "state": self._state,
                        },
                    )
                except Exception:
                    self.logger.error(
                        "system.bootstrap.failed",
                        extra={
                            "component": "event_bus",
                            "correlation_id": self.correlation_id,
                            "event": "system.bootstrap.failed",
                        },
                    )
                raise

    async def _run_bootstrap(self) -> None:
        await self._emit(
            "system.bootstrap.started",
            {"state": self._state},
        )
        for component_name in ("logging", "event_bus", "health_registry"):
            self.health_registry.update(
                HealthCheck(
                    component=component_name,
                    state=HealthState.HEALTHY,
                ),
            )
            await self._emit_component_initialized(component_name)

        for component in self._components:
            try:
                await component.initialize()
            except Exception as error:
                if component.critical:
                    self.transition_to(SystemState.FAILED)
                    health_state = HealthState.CRITICAL
                    event_type = "system.bootstrap.failed"
                else:
                    self.transition_to(SystemState.DEGRADED)
                    health_state = HealthState.DEGRADED
                    event_type = "system.bootstrap.degraded"
                self.health_registry.update(
                    HealthCheck(
                        component=component.name,
                        state=health_state,
                    ),
                )
                await self._emit(
                    event_type,
                    {
                        "component": component.name,
                        "error_type": type(error).__name__,
                        "state": self._state,
                    },
                )
                if component.critical:
                    return
            else:
                self.health_registry.update(
                    HealthCheck(
                        component=component.name,
                        state=HealthState.HEALTHY,
                    ),
                )
                await self._emit_component_initialized(component.name)

        await self._emit(
            "system.bootstrap.completed",
            {"state": self._state},
        )

    async def _emit_component_initialized(self, component: str) -> None:
        await self._emit(
            "system.bootstrap.component_initialized",
            {"component": component},
        )

    async def _emit(self, event_type: str, payload: dict[str, object]) -> None:
        event = Event(
            event_type=event_type,
            timestamp=datetime.now(timezone.utc),
            source="orchestrator.runtime",
            payload=payload,
            correlation_id=self.correlation_id,
            causation_id=self._last_event_id,
            priority=100,
            provenance={"component": "foundation_runtime"},
        )
        self._last_event_id = event.event_id
        await self.event_bus.publish(event)
        self.logger.info(
            event_type,
            extra={
                "component": payload.get("component", "runtime"),
                "correlation_id": self.correlation_id,
                "event": event_type,
            },
        )
