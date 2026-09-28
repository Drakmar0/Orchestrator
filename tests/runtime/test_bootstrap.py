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
APPROVED_TRANSITIONS = (
    (SystemState.CREATED, SystemState.INITIALIZING),
    (SystemState.INITIALIZING, SystemState.DEGRADED),
    (SystemState.INITIALIZING, SystemState.LOCKED),
    (SystemState.INITIALIZING, SystemState.FAILED),
    (SystemState.INITIALIZING, SystemState.READY),
    (SystemState.DEGRADED, SystemState.LOCKED),
    (SystemState.DEGRADED, SystemState.FAILED),
)

REACHABLE_STATES = (
    SystemState.CREATED,
    SystemState.INITIALIZING,
    SystemState.DEGRADED,
    SystemState.FAILED,
    SystemState.LOCKED,
)

READY_REJECTED_STATES = tuple(
    state for state in REACHABLE_STATES
    if state is not SystemState.INITIALIZING
)


def runtime_in_state(state: SystemState) -> "FoundationRuntime":
    """Return a FoundationRuntime positioned at the requested state."""
    from orchestrator.runtime.bootstrap import (
        BootstrapComponent,
        FoundationRuntime,
    )

    async def fail() -> None:
        raise RuntimeError("synthetic component failure")

    runtime = FoundationRuntime()
    if state is SystemState.CREATED:
        return runtime
    if state is SystemState.DEGRADED:
        runtime = FoundationRuntime(
            components=(BootstrapComponent("metrics", fail, critical=False),),
        )
    elif state is SystemState.FAILED:
        runtime = FoundationRuntime(
            components=(BootstrapComponent("storage", fail, critical=True),),
        )
    asyncio.run(runtime.bootstrap())
    if state is SystemState.LOCKED:
        runtime.transition_to(SystemState.LOCKED)
    return runtime


@pytest.mark.parametrize(("current", "target"), APPROVED_TRANSITIONS)
def test_transition_to_accepts_approved_transitions(
    current: SystemState,
    target: SystemState,
) -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = runtime_in_state(current)

    runtime.transition_to(target)

    assert runtime.state is target


@pytest.mark.parametrize("state", REACHABLE_STATES)
def test_transition_to_same_state_is_idempotent_noop(
    state: SystemState,
) -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = runtime_in_state(state)

    runtime.transition_to(state)

    assert runtime.state is state


def test_locked_is_terminal() -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = runtime_in_state(SystemState.LOCKED)

    for target in SystemState:
        if target is SystemState.LOCKED:
            continue
        with pytest.raises(RuntimeError):
            runtime.transition_to(target)

    assert runtime.state is SystemState.LOCKED


def test_failed_is_terminal() -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = runtime_in_state(SystemState.FAILED)

    for target in SystemState:
        if target is SystemState.FAILED:
            continue
        with pytest.raises(RuntimeError):
            runtime.transition_to(target)

    assert runtime.state is SystemState.FAILED


@pytest.mark.parametrize("state", READY_REJECTED_STATES)
def test_ready_is_rejected_from_every_reachable_state(
    state: SystemState,
) -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = runtime_in_state(state)

    with pytest.raises(RuntimeError):
        runtime.transition_to(SystemState.READY)

    assert runtime.state is state


def test_degraded_cannot_return_to_initializing() -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = runtime_in_state(SystemState.DEGRADED)

    with pytest.raises(RuntimeError):
        runtime.transition_to(SystemState.INITIALIZING)

    assert runtime.state is SystemState.DEGRADED


@pytest.mark.parametrize(
    "target",
    [
        SystemState.DEGRADED,
        SystemState.FAILED,
        SystemState.LOCKED,
        SystemState.READY,
        SystemState.RECOVERING,
        SystemState.MAINTENANCE,
    ],
)
def test_created_cannot_skip_initializing(target: SystemState) -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = runtime_in_state(SystemState.CREATED)

    with pytest.raises(RuntimeError):
        runtime.transition_to(target)

    assert runtime.state is SystemState.CREATED


def test_bootstrap_routes_state_changes_through_transition_to() -> None:
    from orchestrator.runtime.bootstrap import (
        BootstrapComponent,
        FoundationRuntime,
    )

    async def fail() -> None:
        raise RuntimeError("synthetic critical failure")

    runtime = FoundationRuntime(
        components=(BootstrapComponent("storage", fail, critical=True),),
    )
    targets: list[SystemState] = []
    original = runtime.transition_to

    def recording(target: SystemState) -> None:
        targets.append(target)
        original(target)

    runtime.transition_to = recording  # type: ignore[method-assign]

    asyncio.run(runtime.bootstrap())

    assert runtime.state is SystemState.FAILED
    assert targets == [SystemState.INITIALIZING, SystemState.FAILED]


def _direct_state_writes() -> list[tuple[str, int]]:
    """Return (enclosing function, line) for every direct ``_state`` write."""
    import ast
    import inspect

    from orchestrator.runtime import bootstrap as bootstrap_module

    source = inspect.getsource(bootstrap_module)
    writes: list[tuple[str, int]] = []
    stack: list[str] = []

    class Visitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            stack.append(node.name)
            self.generic_visit(node)
            stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Assign(self, node: ast.Assign) -> None:
            for target in node.targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "self"
                    and target.attr == "_state"
                ):
                    writes.append(
                        (stack[-1] if stack else "<module>", node.lineno),
                    )
            self.generic_visit(node)

    Visitor().visit(ast.parse(source))
    return writes


def test_state_is_written_only_by_init_and_transition_to() -> None:
    writes = _direct_state_writes()

    assert writes, "expected _state writes in __init__ and transition_to()"
    assert {owner for owner, _ in writes} == {"__init__", "transition_to"}


def test_v01c_adds_only_initializing_to_ready() -> None:
    from orchestrator.runtime.bootstrap import FoundationRuntime

    runtime = FoundationRuntime()
    runtime.transition_to(SystemState.INITIALIZING)
    runtime.transition_to(SystemState.READY)
    assert runtime.state is SystemState.READY

    for source in (
        SystemState.CREATED,
        SystemState.DEGRADED,
        SystemState.LOCKED,
        SystemState.FAILED,
    ):
        runtime = runtime_in_state(source)
        with pytest.raises(RuntimeError):
            runtime.transition_to(SystemState.READY)
