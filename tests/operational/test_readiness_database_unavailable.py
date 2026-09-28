import asyncio
from uuid import UUID

from orchestrator.contracts.events import Event
from orchestrator.infrastructure.events.bus import EventBus
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessStatus,
    ReadinessCheckStatus,
    ReadinessFailureCode,
)
from tests.operational.test_readiness_verifier import _context, make_verifier


def test_database_unavailable_returns_transient_report_and_publishes_safe_event() -> None:
    received: list[Event] = []
    bus = EventBus()

    async def receive(event: Event):
        received.append(event)

    asyncio.run(bus.subscribe("operational.readiness.unavailable", receive))
    verifier, repository, uow_factory, _probe, _trace, logger = make_verifier(available=False, bus=bus)
    report = verifier.evaluate(_context())
    assert report.overall_status is OperationalReadinessStatus.NOT_READY
    assert not repository.exists(report.report_id)
    assert uow_factory.calls == 0
    assert len(received) == 1
    assert received[0].event_type == "operational.readiness.unavailable"
    assert received[0].source == "orchestrator.runtime.readiness"
    assert received[0].payload == {
        "report_id": str(report.report_id),
        "worker_id": str(report.worker_id),
        "failure_code": "DATABASE_UNREACHABLE",
    }
    assert "secret database DSN" not in repr(received[0])
    assert len(logger.errors) == 1
    assert logger.errors == ["operational readiness database unavailable"]
    checks_by_id = {check.check_id: check for check in report.checks}
    database_failed_ids = (
        "database_connectivity", "database_schema", "persistence_integrity",
        "required_capabilities", "qualification_freshness",
    )
    assert all(checks_by_id[check_id].status is ReadinessCheckStatus.FAIL for check_id in database_failed_ids)
    assert all(checks_by_id[check_id].failure_code is ReadinessFailureCode.DATABASE_UNREACHABLE
               for check_id in database_failed_ids)


def test_failed_unavailable_event_is_logged_once_without_retry_or_secret_text() -> None:
    bus = EventBus()

    async def fail(_event: Event):
        raise RuntimeError("sensitive handler failure")

    asyncio.run(bus.subscribe("operational.readiness.unavailable", fail))
    verifier, _repository, uow_factory, _probe, _trace, logger = make_verifier(
        available=False, bus=bus,
    )
    report = verifier.evaluate(_context())
    assert report.overall_status is OperationalReadinessStatus.NOT_READY
    assert uow_factory.calls == 0
    assert len(logger.errors) == 1
    assert "sensitive handler failure" not in repr(logger.errors)
    assert ReadinessFailureCode.DATABASE_UNREACHABLE.value in repr(report)
