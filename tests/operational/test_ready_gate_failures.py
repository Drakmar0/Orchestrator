"""Failure-boundary tests for the READY Gate's public side effects."""

from datetime import datetime, timezone
from importlib import import_module

import pytest

from orchestrator.contracts.system import SystemState
from orchestrator.operational.contracts.readiness import ReadinessCheckStatus

from tests.operational.test_ready_gate import make_gate, readiness_report


def gate_module():
    return import_module("orchestrator.operational.ready_gate")


def test_granted_event_failure_never_requests_ready_and_is_sanitized() -> None:
    gate, context, runtime, _trace, repository, _bus = make_gate(
        fail_type="ready_gate.granted",
    )
    error_type = gate_module().ReadyGateEventPublicationError
    with pytest.raises(error_type, match="gate event publication failed") as caught:
        gate.evaluate(readiness_report(), context)
    assert runtime.state is SystemState.INITIALIZING
    assert "private subscriber failure" not in str(caught.value)
    assert caught.value.delivery_report.delivered_count == 1
    assert caught.value.incident_persisted is True
    assert repository.audit_rows[-1].event_type.value == "ready_gate.granted.publication_failed"


def test_denied_event_failure_preserves_durable_denial_without_transition() -> None:
    gate, context, runtime, _trace, repository, _bus = make_gate(
        fail_type="ready_gate.denied",
    )
    error_type = gate_module().ReadyGateEventPublicationError
    with pytest.raises(error_type):
        gate.evaluate(readiness_report(status=ReadinessCheckStatus.FAIL), context)
    assert runtime.state is SystemState.INITIALIZING
    assert len(repository.decisions) == 1
    assert repository.transitions == {}
    assert repository.audit_rows[-1].event_type.value == "ready_gate.denied.publication_failed"


def test_runtime_ready_publication_failure_keeps_ready_and_applied() -> None:
    gate, context, runtime, _trace, repository, _bus = make_gate(
        fail_type="runtime.ready",
    )
    with pytest.raises(gate_module().ReadyGateEventPublicationError):
        gate.evaluate(readiness_report(), context)
    assert runtime.state is SystemState.READY
    assert tuple(item.status.value for item in repository.transitions.values()) == ("APPLIED",)
    assert repository.audit_rows[-1].event_type.value == "runtime.ready.publication_failed"


def test_applied_persistence_failure_leaves_ready_and_pending() -> None:
    gate, context, runtime, _trace, repository, _bus = make_gate()
    repository.fail_put = True
    with pytest.raises(gate_module().OperationalPersistenceError):
        gate.evaluate(readiness_report(), context)
    assert runtime.state is SystemState.READY
    assert tuple(item.status.value for item in repository.transitions.values()) == ("PENDING",)
    assert repository.audit_rows[-1].event_type.value == "ready_transition.applied_persistence_failed"


def test_evaluated_event_failure_is_a_grant_publication_failure() -> None:
    gate, context, runtime, _trace, repository, _bus = make_gate(
        fail_type="ready_gate.evaluated",
    )
    with pytest.raises(gate_module().ReadyGateEventPublicationError):
        gate.evaluate(readiness_report(), context)
    assert runtime.state is SystemState.INITIALIZING
    transition = next(iter(repository.transitions.values()))
    assert transition.status.value == "FAILED"
    assert transition.failure_code.value == "GRANTED_EVENT_PUBLICATION_FAILED"
    assert repository.audit_rows[-1].event_type.value == "ready_gate.granted.publication_failed"
    assert "private subscriber failure" not in repr(repository.audit_rows)


def test_failed_state_transition_is_recorded_and_propagated() -> None:
    gate, context, runtime, _trace, repository, _bus = make_gate()

    def reject_ready(_target):
        raise RuntimeError("state transition refused")

    runtime.transition_to = reject_ready
    with pytest.raises(RuntimeError, match="state transition refused"):
        gate.evaluate(readiness_report(), context)
    transition = next(iter(repository.transitions.values()))
    assert transition.status.value == "FAILED"
    assert transition.failure_code.value == "STATE_TRANSITION_FAILED"
    assert runtime.state is SystemState.INITIALIZING
    assert all(
        row.event_type.value != "ready_transition.failed"
        for row in repository.audit_rows
    )


def test_event_timestamp_failure_is_not_misclassified_as_delivery_failure() -> None:
    gate, context, runtime, _trace, repository, _bus = make_gate()
    reads = 0

    def fail_event_clock():
        nonlocal reads
        reads += 1
        if reads == 1:
            return datetime(2026, 9, 28, 12, 0, 1, tzinfo=timezone.utc)
        raise RuntimeError("clock implementation detail")

    gate._clock = fail_event_clock
    with pytest.raises(RuntimeError, match="clock implementation detail"):
        gate.evaluate(readiness_report(), context)
    assert runtime.state is SystemState.INITIALIZING
    assert tuple(item.status.value for item in repository.transitions.values()) == ("PENDING",)
    assert all(
        row.event_type.value != "ready_gate.granted.publication_failed"
        for row in repository.audit_rows
    )
