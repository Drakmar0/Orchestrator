from datetime import datetime, timezone
from uuid import UUID, uuid4
import pytest

from pydantic import ValidationError


def test_event_contract() -> None:
    from orchestrator.contracts.events import Event

    correlation_id = uuid4()
    causation_id = uuid4()

    event = Event(
        event_type="system.bootstrap.started",
        timestamp=datetime.now(timezone.utc),
        source="orchestrator",
        payload={"state": "INITIALIZING"},
        correlation_id=correlation_id,
        causation_id=causation_id,
        provenance={"source": "runtime"},
        priority=100,
    )

    assert isinstance(event.event_id, UUID)
    assert event.timestamp.tzinfo is not None
    assert event.correlation_id == correlation_id
    assert event.causation_id == causation_id
    assert event.provenance == {"source": "runtime"}


def test_event_requires_timezone_aware_timestamp() -> None:
    from orchestrator.contracts.events import Event

    with pytest.raises(ValidationError):
        Event(
            event_type="test.event",
            timestamp=datetime.now(),
            source="test",
            payload={},
            correlation_id=uuid4(),
            causation_id=uuid4(),
            provenance={"source": "test"},
            priority=1,
        )


def test_event_is_immutable() -> None:
    from orchestrator.contracts.events import Event

    event = Event(
        event_type="test.event",
        timestamp=datetime.now(timezone.utc),
        source="test",
        payload={},
        correlation_id=uuid4(),
        causation_id=uuid4(),
        provenance={"source": "test"},
        priority=1,
    )

    with pytest.raises(ValidationError):
        event.priority = 999


def test_event_requires_provenance() -> None:
    from orchestrator.contracts.events import Event

    with pytest.raises(ValidationError):
        Event(
            event_type="test.event",
            timestamp=datetime.now(timezone.utc),
            source="test",
            payload={},
            correlation_id=uuid4(),
            causation_id=uuid4(),
            priority=1,
        )
