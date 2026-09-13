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


def test_publish_tracked_with_zero_subscribers_returns_zero_report() -> None:
    from orchestrator.infrastructure.events.bus import EventBus

    event = make_event()

    async def exercise():
        bus = EventBus()
        return await bus.publish_tracked(event)

    report = asyncio.run(exercise())

    assert report.event_id == event.event_id
    assert report.subscriber_count == 0
    assert report.attempted_count == 0
    assert report.delivered_count == 0


def test_publish_tracked_counts_only_applicable_subscribers() -> None:
    from orchestrator.infrastructure.events.bus import EventBus

    event = make_event()
    received: list[Event] = []

    async def handler(received_event: Event) -> None:
        received.append(received_event)

    async def exercise():
        bus = EventBus()
        await bus.subscribe("other.event.type", handler)
        await bus.subscribe(event.event_type, handler)
        return await bus.publish_tracked(event)

    report = asyncio.run(exercise())

    assert report.subscriber_count == 1
    assert report.attempted_count == 1
    assert report.delivered_count == 1
    assert received == [event]


def test_publish_tracked_delivers_to_all_subscribers_in_order() -> None:
    from orchestrator.infrastructure.events.bus import EventBus

    event = make_event()
    calls: list[str] = []

    async def first(received_event: Event) -> None:
        calls.append("first")

    async def second(received_event: Event) -> None:
        calls.append("second")

    async def exercise():
        bus = EventBus()
        await bus.subscribe(event.event_type, first)
        await bus.subscribe(event.event_type, second)
        return await bus.publish_tracked(event)

    report = asyncio.run(exercise())

    assert calls == ["first", "second"]
    assert report.subscriber_count == 2
    assert report.attempted_count == 2
    assert report.delivered_count == 2


def test_publish_tracked_first_handler_failure_is_zero_delivery() -> None:
    from orchestrator.contracts.events import EventDeliveryReport
    from orchestrator.infrastructure.events.bus import (
        EventBus,
        EventDeliveryError,
    )

    event = make_event()
    invoked: list[str] = []

    async def failing(received_event: Event) -> None:
        invoked.append("failing")
        raise RuntimeError("first handler exploded")

    async def untouched(received_event: Event) -> None:
        invoked.append("untouched")

    async def exercise():
        bus = EventBus()
        await bus.subscribe(event.event_type, failing)
        await bus.subscribe(event.event_type, untouched)
        return await bus.publish_tracked(event)

    with pytest.raises(EventDeliveryError) as excinfo:
        asyncio.run(exercise())

    report = excinfo.value.report
    assert isinstance(report, EventDeliveryReport)
    assert report.event_id == event.event_id
    assert report.subscriber_count == 2
    assert report.attempted_count == 1
    assert report.delivered_count == 0
    assert invoked == ["failing"]
    assert isinstance(excinfo.value.__cause__, RuntimeError)
    assert str(excinfo.value.__cause__) == "first handler exploded"


def test_publish_tracked_stops_on_first_failure_after_successful_deliveries() -> None:
    from orchestrator.infrastructure.events.bus import (
        EventBus,
        EventDeliveryError,
    )

    event = make_event()
    invoked: list[str] = []

    async def first(received_event: Event) -> None:
        invoked.append("first")

    async def second(received_event: Event) -> None:
        invoked.append("second")
        raise RuntimeError("second handler exploded")

    async def third(received_event: Event) -> None:
        invoked.append("third")

    async def exercise():
        bus = EventBus()
        await bus.subscribe(event.event_type, first)
        await bus.subscribe(event.event_type, second)
        await bus.subscribe(event.event_type, third)
        return await bus.publish_tracked(event)

    with pytest.raises(EventDeliveryError) as excinfo:
        asyncio.run(exercise())

    report = excinfo.value.report
    assert report.subscriber_count == 3
    assert report.attempted_count == 2
    assert report.delivered_count == 1
    assert invoked == ["first", "second"]
    assert str(excinfo.value.__cause__) == "second handler exploded"


def test_publish_tracked_report_excludes_arbitrary_handler_text() -> None:
    from orchestrator.infrastructure.events.bus import (
        EventBus,
        EventDeliveryError,
    )

    event = make_event()

    async def failing(received_event: Event) -> None:
        raise RuntimeError("SECRET-ARBITRARY-HANDLER-TEXT")

    async def exercise():
        bus = EventBus()
        await bus.subscribe(event.event_type, failing)
        return await bus.publish_tracked(event)

    with pytest.raises(EventDeliveryError) as excinfo:
        asyncio.run(exercise())

    assert "SECRET-ARBITRARY-HANDLER-TEXT" not in str(excinfo.value.report)
    assert "SECRET-ARBITRARY-HANDLER-TEXT" not in str(excinfo.value)


def test_publish_historical_api_remains_intact() -> None:
    from orchestrator.infrastructure.events.bus import EventBus

    event = make_event()
    received: list[Event] = []

    async def handler(received_event: Event) -> None:
        received.append(received_event)

    async def exercise():
        bus = EventBus()
        await bus.subscribe(event.event_type, handler)
        return await bus.publish(event)

    assert asyncio.run(exercise()) is None
    assert received == [event]
