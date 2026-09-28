"""READY Gate behavior tests; helpers stay local to the task boundary."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from importlib import import_module
from uuid import UUID

import pytest

from orchestrator.contracts.events import EventDeliveryReport
from orchestrator.contracts.system import SystemState
from orchestrator.infrastructure.events.bus import EventBus
from orchestrator.operational.contracts.common import RequirementLevel
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    OperationalReadinessStatus,
    ReadinessCheck,
    ReadinessCheckStatus,
    ReadinessFailureCode,
)
from orchestrator.operational.contracts.ready_gate import GateDenialCode
from orchestrator.operational.ports.persistence import OperationalPersistenceError
from orchestrator.operational.profiles import create_initial_profile_catalog
from orchestrator.operational.readiness_policy import INITIAL_READINESS_POLICY
from orchestrator.operational.readiness_report import ReadinessReportInputs, assemble_report
from orchestrator.runtime.bootstrap import FoundationRuntime


NOW = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
REPORT_ID = UUID("00000000-0000-0000-0000-000000000701")
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000702")
WORKER_ID = UUID("00000000-0000-0000-0000-000000000703")


def gate_module():
    return import_module("orchestrator.operational.ready_gate")


def readiness_report(*, status=ReadinessCheckStatus.PASS, **overrides):
    checks = tuple(
        ReadinessCheck(
            check_id=check_id,
            status=status,
            requirement=RequirementLevel.REQUIRED,
            evaluated_at=NOW,
            failure_code=None if status is ReadinessCheckStatus.PASS else ReadinessFailureCode.CHECK_EXECUTION_FAILED,
            evidence=(),
        )
        for check_id in FIXED_READINESS_CHECK_IDS
    )
    profile = create_initial_profile_catalog().operational_profiles[0]
    values = dict(
        report_id=REPORT_ID,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        started_at=NOW - timedelta(seconds=2),
        completed_at=NOW,
        profile=profile,
        policy=INITIAL_READINESS_POLICY,
        checks=checks,
        evidence=(),
    )
    values.update(overrides)
    return assemble_report(ReadinessReportInputs(**values))


class Trace:
    def __init__(self):
        self.calls = []
        self.ids = 0
        self.clocks = 0

    def uuid(self):
        self.ids += 1
        return UUID(int=900 + self.ids)

    def clock(self):
        self.clocks += 1
        return NOW + timedelta(seconds=self.clocks)


class Repository:
    def __init__(self, trace, *, persisted=True):
        self.trace = trace
        self.persisted = persisted
        self.decisions = {}
        self.transitions = {}
        self.audit_rows = []
        self.fail_put = False

    def add_decision(self, decision):
        self.trace.calls.append("decision_add")
        self.decisions[decision.decision_id] = decision

    def add_transition(self, record):
        self.trace.calls.append("transition_add")
        self.transitions[record.transition_id] = record
        return record

    def put_transition(self, record, *, expected_revision):
        self.trace.calls.append("transition_put")
        if self.fail_put:
            raise RuntimeError("private persistence failure")
        updated = record.model_copy(update={"revision": expected_revision + 1})
        self.transitions[updated.transition_id] = updated
        return updated

    def exists(self, report_id):
        return self.persisted and report_id == REPORT_ID

    def append(self, record):
        self.trace.calls.append("audit_append")
        self.audit_rows.append(record)


class ReadinessRepository:
    def __init__(self, gate_repository):
        self.gate_repository = gate_repository

    def exists(self, report_id):
        return self.gate_repository.exists(report_id)


class Uow:
    def __init__(self, trace, gate_repository):
        self.trace = trace
        self.ready_gate = gate_repository
        self.audit = gate_repository
        self.readiness = ReadinessRepository(gate_repository)

    def __enter__(self):
        self.trace.calls.append("uow_enter")
        return self

    def __exit__(self, *_):
        self.trace.calls.append("uow_exit")

    def commit(self):
        self.trace.calls.append("commit")


class UowFactory:
    def __init__(self, trace, repository):
        self.trace = trace
        self.repository = repository

    def __call__(self):
        self.trace.calls.append("uow_create")
        return Uow(self.trace, self.repository)


class TracedBus(EventBus):
    def __init__(self, trace, *, fail_type=None):
        super().__init__()
        self.trace = trace
        self.fail_type = fail_type
        self.events = []

    async def publish_tracked(self, event):
        self.trace.calls.append(event.event_type)
        self.events.append(event)
        if event.event_type == self.fail_type:
            from orchestrator.infrastructure.events.bus import EventDeliveryError

            raise EventDeliveryError(EventDeliveryReport(
                event_id=event.event_id,
                subscriber_count=2,
                attempted_count=2,
                delivered_count=1,
            )) from RuntimeError("private subscriber failure")
        return EventDeliveryReport(
            event_id=event.event_id,
            subscriber_count=0,
            attempted_count=0,
            delivered_count=0,
        )


def make_gate(*, state=SystemState.INITIALIZING, persisted=True, fail_type=None):
    module = gate_module()
    trace = Trace()
    repository = Repository(trace, persisted=persisted)
    runtime = FoundationRuntime()
    runtime.transition_to(state)
    original_transition = runtime.transition_to

    def traced_transition(target):
        trace.calls.append("transition_to_ready")
        original_transition(target)

    runtime.transition_to = traced_transition
    bus = TracedBus(trace, fail_type=fail_type)
    context = module.ReadyGateContext(
        foundation_runtime=runtime,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        policy=INITIAL_READINESS_POLICY,
        operational_profile_id="worker.windows.local",
        operational_profile_version="1",
        correlation_id=UUID(int=704),
    )
    gate = module.ReadyGate(
        uow_factory=UowFactory(trace, repository),
        event_bus=bus,
        clock=trace.clock,
        uuid_factory=trace.uuid,
    )
    return gate, context, runtime, trace, repository, bus


def test_invalid_runtime_state_has_zero_side_effects() -> None:
    gate, context, _runtime, trace, _repo, _bus = make_gate(state=SystemState.CREATED)
    with pytest.raises(RuntimeError):
        gate.evaluate(readiness_report(), context)
    assert trace.ids == trace.clocks == 0
    assert trace.calls == []


def test_grant_orders_decision_events_transition_and_durable_application() -> None:
    gate, context, runtime, trace, repository, bus = make_gate()
    decision = gate.evaluate(readiness_report(), context)
    assert decision.outcome.value == "GRANTED"
    assert runtime.state is SystemState.READY
    assert [event.event_type for event in bus.events] == [
        "ready_gate.evaluated", "ready_gate.granted", "runtime.ready",
    ]
    transition = next(
        record for record in repository.transitions.values()
        if record.decision_id == decision.decision_id
    )
    assert transition.status.value == "APPLIED"
    assert trace.calls.index("commit") < trace.calls.index("ready_gate.evaluated")
    assert trace.calls.index("ready_gate.granted") < trace.calls.index("transition_to_ready")


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("expired", "REPORT_EXPIRED"),
        ("identity", "REPORT_IDENTITY_MISMATCH"),
        ("worker", "REPORT_WORKER_MISMATCH"),
        ("policy", "POLICY_VERSION_MISMATCH"),
        ("profile", "POLICY_VERSION_MISMATCH"),
        ("not_ready", "REPORT_NOT_READY"),
    ],
)
def test_denial_records_contract_reason_without_transition(kind, expected) -> None:
    gate, context, runtime, _trace, repository, bus = make_gate()
    if kind == "expired":
        report = readiness_report().model_copy(
            update={"valid_until": NOW + timedelta(seconds=1)},
        )
    elif kind == "identity":
        report = readiness_report(system_identity_id=UUID(int=999))
    elif kind == "worker":
        report = readiness_report(worker_id=UUID(int=998))
    elif kind == "policy":
        context = replace(
            context,
            policy=context.policy.model_copy(update={"policy_version": "2"}),
        )
        report = readiness_report()
    elif kind == "profile":
        context = replace(context, operational_profile_version="2")
        report = readiness_report()
    else:
        report = readiness_report(status=ReadinessCheckStatus.FAIL)
    decision = gate.evaluate(report, context)
    assert decision.outcome.value == "DENIED"
    assert expected in tuple(code.value for code in decision.reason_codes)
    assert runtime.state is SystemState.INITIALIZING
    assert not repository.transitions
    assert [event.event_type for event in bus.events] == [
        "ready_gate.evaluated", "ready_gate.denied",
    ]


def test_all_denial_reasons_use_the_declared_canonical_order() -> None:
    gate, context, _runtime, _trace, _repository, _bus = make_gate()
    context = replace(
        context,
        system_identity_id=UUID(int=801),
        worker_id=UUID(int=802),
        policy=context.policy.model_copy(update={"policy_version": "2"}),
    )
    report = readiness_report(status=ReadinessCheckStatus.FAIL).model_copy(
        update={"valid_until": NOW + timedelta(seconds=1)},
    )
    decision = gate.evaluate(report, context)
    assert decision.reason_codes == tuple(GateDenialCode)[:-1]


def test_unpersisted_report_is_rejected_before_a_decision_is_written() -> None:
    gate, context, _runtime, trace, repository, _bus = make_gate(persisted=False)
    with pytest.raises(OperationalPersistenceError, match="readiness report is not persisted"):
        gate.evaluate(readiness_report(), context)
    assert repository.decisions == {}
    assert repository.transitions == {}
    assert trace.ids == 0


def test_granted_events_have_closed_payloads_and_causal_order() -> None:
    gate, context, _runtime, _trace, _repository, bus = make_gate()
    decision = gate.evaluate(readiness_report(), context)
    evaluated, granted, ready = bus.events
    assert evaluated.payload == {
        "decision_id": str(decision.decision_id),
        "report_id": str(REPORT_ID),
        "outcome": "GRANTED",
    }
    assert granted.payload == {
        "decision_id": str(decision.decision_id),
        "report_id": str(REPORT_ID),
        "worker_id": str(WORKER_ID),
        "primary_reason_code": None,
        "reason_code_count": 0,
    }
    assert ready.payload == {
        "decision_id": str(decision.decision_id),
        "transition_id": str(next(iter(_repository.transitions))),
        "worker_id": str(WORKER_ID),
        "operational_profile_id": "worker.windows.local",
    }
    assert evaluated.source == granted.source == ready.source == "orchestrator.runtime.ready_gate"
    assert evaluated.priority == granted.priority == ready.priority == 100
    assert granted.causation_id == evaluated.event_id
    assert ready.causation_id == granted.event_id


def test_gate_uses_one_decision_time_for_initial_records_and_audit() -> None:
    gate, context, _runtime, trace, repository, _bus = make_gate()
    decision = gate.evaluate(readiness_report(), context)
    transition = next(iter(repository.transitions.values()))
    assert decision.decided_at == transition.created_at == repository.audit_rows[0].occurred_at
    assert trace.clocks == 5


def test_denial_event_and_audit_keep_canonical_primary_reason() -> None:
    from orchestrator.operational.contracts.ready_gate import GateDenialCode

    gate, context, _runtime, _trace, repository, bus = make_gate()
    report = readiness_report(status=ReadinessCheckStatus.FAIL).model_copy(
        update={"valid_until": NOW + timedelta(seconds=1)},
    )
    decision = gate.evaluate(report, context)
    denied = bus.events[-1]
    assert denied.event_type == "ready_gate.denied"
    assert denied.payload["primary_reason_code"] == GateDenialCode.REPORT_EXPIRED.value
    assert denied.payload["reason_code_count"] == len(decision.reason_codes)
    assert tuple(row.code.value for row in repository.audit_rows) == tuple(
        f"GATE_DENIED_{reason.value}" for reason in decision.reason_codes
    )
