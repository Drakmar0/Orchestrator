"""Asynchronous in-memory event bus."""

from collections.abc import Awaitable, Callable

from orchestrator.contracts.events import Event


EventHandler = Callable[[Event], Awaitable[None]]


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
