from datetime import datetime, timezone
from importlib import import_module
from types import SimpleNamespace
from uuid import UUID

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.contracts.system import SystemState
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
)
from orchestrator.operational.contracts.ready_gate import (
    ReadyTransitionFailureCode,
    ReadyTransitionRecord,
    ReadyTransitionStatus,
)


NOW = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000801")
WORKER_ID = UUID("00000000-0000-0000-0000-000000000802")
REPORT_ID = UUID("00000000-0000-0000-0000-000000000803")
DECISION_ID = UUID("00000000-0000-0000-0000-000000000804")
TRANSITION_ID = UUID("00000000-0000-0000-0000-000000000805")
BOOT_ID = UUID("00000000-0000-0000-0000-000000000806")
PROVENANCE = (ProvenanceEntry(key="source", value="test"),)


def reconciler_module():
    return import_module("orchestrator.operational.ready_transition_reconciler")


def pending_transition():
    return ReadyTransitionRecord(
        transition_id=TRANSITION_ID,
        decision_id=DECISION_ID,
        report_id=REPORT_ID,
        from_state=SystemState.INITIALIZING,
        to_state=SystemState.READY,
        status=ReadyTransitionStatus.PENDING,
        created_at=NOW,
        updated_at=NOW,
        failure_code=None,
        revision=1,
        provenance=PROVENANCE,
    )


class Repository:
    def __init__(self, rows):
        self.rows = list(rows)
        self.writes = []
        self.decision = SimpleNamespace(evidence_reference="sha256:" + "a" * 64)

    def list_pending(self, system_identity_id, worker_id):
        assert (system_identity_id, worker_id) == (SYSTEM_ID, WORKER_ID)
        return tuple(self.rows)

    def put_transition(self, record, *, expected_revision):
        self.writes.append((record, expected_revision))
        return record

    def get_decision(self, decision_id):
        assert decision_id == DECISION_ID
        return self.decision

    def get_report(self, report_id):
        assert report_id == REPORT_ID
        return SimpleNamespace(report_id=report_id)


class Uow:
    def __init__(self, repository):
        self.ready_gate = repository
        self.audit = self
        self.readiness = self
        self.audits = []
        self.commits = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def append(self, record):
        self.audits.append(record)

    def get(self, report_id):
        return self.ready_gate.get_report(report_id)

    def commit(self):
        self.commits += 1


def test_previous_boot_pending_is_abandoned_and_audited_without_applying_ready():
    repository = Repository((pending_transition(),))
    uow = Uow(repository)
    reconciler = reconciler_module().ReadyTransitionReconciler(
        uow_factory=lambda: uow,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        clock=lambda: NOW,
        audit_id_factory=lambda: UUID("00000000-0000-0000-0000-000000000807"),
    )

    reconciler.reconcile(current_boot_id=BOOT_ID)

    updated, expected_revision = repository.writes[0]
    assert expected_revision == 1
    assert updated.status is ReadyTransitionStatus.ABANDONED
    assert updated.failure_code is ReadyTransitionFailureCode.PENDING_FROM_PREVIOUS_BOOT
    assert updated.revision == 2
    assert len(uow.audits) == 1
    assert uow.audits[0].event_type is OperationalAuditEventType.READY_TRANSITION_ABANDONED
    assert uow.audits[0].code is OperationalAuditCode.TRANSITION_ABANDONED_RESTART_RECONCILIATION
    assert uow.commits == 1


def test_applied_transitions_are_never_reconciled_or_rewritten():
    repository = Repository(())
    uow = Uow(repository)
    reconciler = reconciler_module().ReadyTransitionReconciler(
        uow_factory=lambda: uow,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        clock=lambda: NOW,
        audit_id_factory=lambda: UUID("00000000-0000-0000-0000-000000000808"),
    )

    reconciler.reconcile(current_boot_id=BOOT_ID)

    assert repository.writes == []
    assert uow.audits == []
    assert uow.commits == 0
