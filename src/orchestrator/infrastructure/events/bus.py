"""Asynchronous in-memory event bus."""

from collections.abc import Awaitable, Callable

from orchestrator.contracts.events import Event, EventDeliveryReport


EventHandler = Callable[[Event], Awaitable[None]]


class EventDeliveryError(Exception):
    """Raised when tracked delivery stops at the first failing handler."""

    def __init__(self, report: EventDeliveryReport) -> None:
        self.report = report
        super().__init__(
            f"event delivery stopped after {report.delivered_count} "
            f"delivered of {report.attempted_count} attempted handlers",
        )


class EventBus:
    """Route events to local asynchronous subscribers by event type."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[EventHandler]] = {}

    async def subscribe(
        self,
        event_type: str,
        handler: EventHandler,
    ) -> None:
        self._subscribers.setdefault(event_type, []).append(handler)

    async def publish(self, event: Event) -> None:
        for handler in self._subscribers.get(event.event_type, ()):
            await handler(event)

    async def publish_tracked(self, event: Event) -> EventDeliveryReport:
        handlers = tuple(self._subscribers.get(event.event_type, ()))
        subscriber_count = len(handlers)
        attempted_count = 0
        delivered_count = 0
        for handler in handlers:
            attempted_count += 1
            try:
                await handler(event)
            except Exception as original_error:
                raise EventDeliveryError(
                    EventDeliveryReport(
                        event_id=event.event_id,
                        subscriber_count=subscriber_count,
                        attempted_count=attempted_count,
                        delivered_count=delivered_count,
                    ),
                ) from original_error
            delivered_count += 1
        return EventDeliveryReport(
            event_id=event.event_id,
            subscriber_count=subscriber_count,
            attempted_count=attempted_count,
            delivered_count=delivered_count,
        )
