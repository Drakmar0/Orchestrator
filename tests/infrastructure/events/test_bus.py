import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from orchestrator.contracts.events import Event


def make_event(event_type: str = "system.bootstrap.started") -> Event:
    return Event(
        event_type=event_type,
        timestamp=datetime.now(timezone.utc),
        source="test",
        payload={"state": "INITIALIZING"},
        correlation_id=uuid4(),
        causation_id=uuid4(),
        provenance={"source": "test"},
        priority=100,
    )


def test_matching_subscriber_receives_event() -> None:
    from orchestrator.infrastructure.events.bus import EventBus

    event = make_event()
    received: list[Event] = []

    async def handler(received_event: Event) -> None:
        received.append(received_event)

    async def exercise() -> None:
        bus = EventBus()
        await bus.subscribe("system.bootstrap.started", handler)
        await bus.publish(event)

    asyncio.run(exercise())

    assert received == [event]
    assert received[0] is event


def test_subscriber_for_another_type_does_not_receive_event() -> None:
    from orchestrator.infrastructure.events.bus import EventBus

    event = make_event()
    received: list[Event] = []

    async def handler(received_event: Event) -> None:
        received.append(received_event)

    async def exercise() -> None:
        bus = EventBus()
        await bus.subscribe("system.bootstrap.completed", handler)
        await bus.publish(event)

    asyncio.run(exercise())

    assert received == []


def test_multiple_subscribers_receive_event() -> None:
    from orchestrator.infrastructure.events.bus import EventBus

    event = make_event()
    calls: list[tuple[str, Event]] = []

    async def first(received_event: Event) -> None:
        calls.append(("first", received_event))

    async def second(received_event: Event) -> None:
        calls.append(("second", received_event))

    async def exercise() -> None:
        bus = EventBus()
        await bus.subscribe(event.event_type, first)
        await bus.subscribe(event.event_type, second)
        await bus.publish(event)

    asyncio.run(exercise())

    assert len(calls) == 2
    assert {name for name, _ in calls} == {"first", "second"}
    assert all(received_event is event for _, received_event in calls)


def test_publish_does_not_modify_original_event() -> None:
    from orchestrator.infrastructure.events.bus import EventBus

    event = make_event()
    original = event.model_dump(mode="python")

    async def handler(received_event: Event) -> None:
        assert received_event is event

    async def exercise() -> None:
        bus = EventBus()
        await bus.subscribe(event.event_type, handler)
        await bus.publish(event)

    asyncio.run(exercise())

    assert event.model_dump(mode="python") == original


def test_handler_error_propagates_to_publisher() -> None:
    from orchestrator.infrastructure.events.bus import EventBus

    event = make_event()

    async def failing_handler(received_event: Event) -> None:
        raise RuntimeError(f"failed to handle {received_event.event_type}")

    async def exercise() -> None:
        bus = EventBus()
        await bus.subscribe(event.event_type, failing_handler)
        await bus.publish(event)

    with pytest.raises(
        RuntimeError,
        match="failed to handle system.bootstrap.started",
    ):
        asyncio.run(exercise())
