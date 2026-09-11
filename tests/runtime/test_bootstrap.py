import asyncio
import logging
from uuid import UUID

import pytest

from orchestrator.contracts.events import Event
from orchestrator.contracts.system import HealthState, SystemState
from orchestrator.infrastructure.events.bus import EventBus
from orchestrator.observability.health import HealthRegistry


BOOTSTRAP_EVENTS = (
    "system.bootstrap.started",
    "system.bootstrap.component_initialized",
    "system.bootstrap.degraded",
    "system.bootstrap.failed",
    "system.bootstrap.completed",
)


async def capture_bootstrap_events(
    bus: EventBus,
    received: list[Event],
) -> None:
    async def capture(event: Event) -> None:
        received.append(event)

    for event_type in BOOTSTRAP_EVENTS:
        await bus.subscribe(event_type, capture)


def test_runtime_starts_created_with_foundation_components() -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = FoundationRuntime()

    assert runtime.state is SystemState.CREATED
    assert isinstance(runtime.correlation_id, UUID)
    assert isinstance(runtime.logger, logging.Logger)
    assert isinstance(runtime.event_bus, EventBus)
    assert isinstance(runtime.health_registry, HealthRegistry)


def test_successful_bootstrap_transitions_to_initializing() -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = FoundationRuntime()

    asyncio.run(runtime.bootstrap())

    assert runtime.state is SystemState.INITIALIZING


def test_bootstrap_events_share_startup_correlation_id() -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = FoundationRuntime()
    received: list[Event] = []

    async def exercise() -> None:
        await capture_bootstrap_events(runtime.event_bus, received)
        await runtime.bootstrap()

    asyncio.run(exercise())

    assert received
    assert {event.correlation_id for event in received} == {
        runtime.correlation_id,
    }


def test_critical_component_failure_produces_failed_state_and_event() -> None:
    from orchestrator.runtime.bootstrap import BootstrapComponent, FoundationRuntime

    async def fail() -> None:
        raise RuntimeError("synthetic critical failure")

    runtime = FoundationRuntime(
        components=(BootstrapComponent("storage", fail, critical=True),),
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_bootstrap_events(runtime.event_bus, received)
        await runtime.bootstrap()

    asyncio.run(exercise())

    assert runtime.state is SystemState.FAILED
    assert runtime.health_registry.report().state is HealthState.CRITICAL
    assert "system.bootstrap.failed" in [event.event_type for event in received]
    assert "system.bootstrap.completed" not in [
        event.event_type for event in received
    ]


def test_noncritical_component_failure_produces_degraded_state() -> None:
    from orchestrator.runtime.bootstrap import BootstrapComponent, FoundationRuntime

    async def fail() -> None:
        raise RuntimeError("synthetic optional failure")

    runtime = FoundationRuntime(
        components=(BootstrapComponent("metrics", fail, critical=False),),
    )
    received: list[Event] = []

    async def exercise() -> None:
        await capture_bootstrap_events(runtime.event_bus, received)
        await runtime.bootstrap()

    asyncio.run(exercise())

    event_types = [event.event_type for event in received]
    assert runtime.state is SystemState.DEGRADED
    assert runtime.health_registry.report().state is HealthState.DEGRADED
    assert "system.bootstrap.degraded" in event_types
    assert event_types[-1] == "system.bootstrap.completed"


def test_event_delivery_failure_is_classified_as_failed() -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = FoundationRuntime()
    received: list[Event] = []

    async def reject_started_event(event: Event) -> None:
        raise RuntimeError(f"cannot deliver {event.event_type}")

    async def exercise() -> None:
        await capture_bootstrap_events(runtime.event_bus, received)
        await runtime.event_bus.subscribe(
            "system.bootstrap.started",
            reject_started_event,
        )
        await runtime.bootstrap()

    with pytest.raises(
        RuntimeError,
        match="cannot deliver system.bootstrap.started",
    ):
        asyncio.run(exercise())

    assert runtime.state is SystemState.FAILED
    assert runtime.health_registry.report().state is HealthState.CRITICAL
    assert "system.bootstrap.failed" in [event.event_type for event in received]
    started = next(
        event
        for event in received
        if event.event_type == "system.bootstrap.started"
    )
    failed = next(
        event
        for event in received
        if event.event_type == "system.bootstrap.failed"
    )
    assert failed.causation_id == started.event_id


def test_duplicate_component_names_are_rejected() -> None:
    from orchestrator.runtime.bootstrap import BootstrapComponent, FoundationRuntime

    async def initialize() -> None:
        return None

    with pytest.raises(ValueError, match="unique"):
        FoundationRuntime(
            components=(
                BootstrapComponent("storage", initialize),
                BootstrapComponent("storage", initialize),
            ),
        )


@pytest.mark.parametrize("name", ["logging", "event_bus", "health_registry"])
def test_foundation_component_names_are_reserved(name: str) -> None:
    from orchestrator.runtime.bootstrap import BootstrapComponent, FoundationRuntime

    async def initialize() -> None:
        return None

    with pytest.raises(ValueError, match="reserved"):
        FoundationRuntime(
            components=(BootstrapComponent(name, initialize),),
        )


def test_ready_cannot_be_reached_through_foundation_runtime() -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = FoundationRuntime()

    with pytest.raises(AttributeError):
        runtime.state = SystemState.READY  # type: ignore[misc]

    asyncio.run(runtime.bootstrap())

    assert runtime.state is not SystemState.READY


def test_bootstrap_emits_started_component_and_completed_events() -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = FoundationRuntime()
    received: list[Event] = []

    async def exercise() -> None:
        await capture_bootstrap_events(runtime.event_bus, received)
        await runtime.bootstrap()

    asyncio.run(exercise())

    assert [event.event_type for event in received] == [
        "system.bootstrap.started",
        "system.bootstrap.component_initialized",
        "system.bootstrap.component_initialized",
        "system.bootstrap.component_initialized",
        "system.bootstrap.completed",
    ]
    assert {
        event.payload["component"]
        for event in received
        if event.event_type == "system.bootstrap.component_initialized"
    } == {"logging", "event_bus", "health_registry"}
