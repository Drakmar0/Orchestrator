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


def test_event_delivery_report_accepts_valid_counts() -> None:
    from orchestrator.contracts.events import EventDeliveryReport

    event_id = uuid4()
    report = EventDeliveryReport(
        event_id=event_id,
        subscriber_count=3,
        attempted_count=3,
        delivered_count=3,
    )

    assert report.event_id == event_id
    assert report.subscriber_count == 3
    assert report.attempted_count == 3
    assert report.delivered_count == 3


def test_event_delivery_report_accepts_partial_delivery_counts() -> None:
    from orchestrator.contracts.events import EventDeliveryReport

    report = EventDeliveryReport(
        event_id=uuid4(),
        subscriber_count=5,
        attempted_count=3,
        delivered_count=1,
    )

    assert report.subscriber_count == 5
    assert report.attempted_count == 3
    assert report.delivered_count == 1


def test_event_delivery_report_accepts_zero_counts() -> None:
    from orchestrator.contracts.events import EventDeliveryReport

    report = EventDeliveryReport(
        event_id=uuid4(),
        subscriber_count=0,
        attempted_count=0,
        delivered_count=0,
    )

    assert report.subscriber_count == 0
    assert report.attempted_count == 0
    assert report.delivered_count == 0


def test_event_delivery_report_is_immutable() -> None:
    from orchestrator.contracts.events import EventDeliveryReport

    report = EventDeliveryReport(
        event_id=uuid4(),
        subscriber_count=2,
        attempted_count=2,
        delivered_count=2,
    )

    with pytest.raises(ValidationError):
        report.delivered_count = 5


def test_event_delivery_report_rejects_unknown_fields() -> None:
    from orchestrator.contracts.events import EventDeliveryReport

    with pytest.raises(ValidationError):
        EventDeliveryReport(
            event_id=uuid4(),
            subscriber_count=1,
            attempted_count=1,
            delivered_count=1,
            error_message="handler exploded",
        )


@pytest.mark.parametrize(
    "field",
    ["subscriber_count", "attempted_count", "delivered_count"],
)
def test_event_delivery_report_rejects_negative_counts(field: str) -> None:
    from orchestrator.contracts.events import EventDeliveryReport

    counts = {"subscriber_count": 2, "attempted_count": 2, "delivered_count": 1}
    counts[field] = -1

    with pytest.raises(ValidationError):
        EventDeliveryReport(event_id=uuid4(), **counts)


def test_event_delivery_report_rejects_delivered_above_attempted() -> None:
    from orchestrator.contracts.events import EventDeliveryReport

    with pytest.raises(ValidationError):
        EventDeliveryReport(
            event_id=uuid4(),
            subscriber_count=3,
            attempted_count=1,
            delivered_count=2,
        )


def test_event_delivery_report_rejects_attempted_above_subscriber_count() -> None:
    from orchestrator.contracts.events import EventDeliveryReport

    with pytest.raises(ValidationError):
        EventDeliveryReport(
            event_id=uuid4(),
            subscriber_count=2,
            attempted_count=3,
            delivered_count=2,
        )
