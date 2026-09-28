"""Abandon READY transitions left pending by an earlier process boot."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.contracts.ready_gate import (
    ReadyTransitionFailureCode,
    ReadyTransitionStatus,
)
from orchestrator.operational.ports.persistence import (
    OperationalPersistenceError,
    OperationalUnitOfWorkFactory,
)

_PROVENANCE = (ProvenanceEntry(key="source", value="orchestrator.ready_transition_reconciler"),)


class ReadyTransitionReconciler:
    """Mark previous-boot PENDING records abandoned without applying READY."""

    def __init__(
        self,
        *,
        uow_factory: OperationalUnitOfWorkFactory,
        system_identity_id: UUID,
        worker_id: UUID,
        clock: Callable[[], datetime],
        audit_id_factory: Callable[[], UUID],
    ) -> None:
        self._uow_factory = uow_factory
        self._system_identity_id = system_identity_id
        self._worker_id = worker_id
        self._clock = clock
        self._audit_id_factory = audit_id_factory

    def reconcile(self, current_boot_id: UUID) -> None:
        """Abandon each durable pending transition in its own transaction."""
        with self._uow_factory() as uow:
            pending = uow.ready_gate.list_pending(
                self._system_identity_id,
                self._worker_id,
            )

        for transition in pending:
            updated_at = self._clock()
            abandoned = transition.model_copy(
                update={
                    "status": ReadyTransitionStatus.ABANDONED,
                    "updated_at": updated_at,
                    "failure_code": ReadyTransitionFailureCode.PENDING_FROM_PREVIOUS_BOOT,
                    "revision": transition.revision + 1,
                },
            )
            with self._uow_factory() as uow:
                uow.ready_gate.put_transition(
                    abandoned,
                    expected_revision=transition.revision,
                )
                decision = uow.ready_gate.get_decision(transition.decision_id)
                report = uow.readiness.get(transition.report_id)
                if decision is None or report is None:
                    raise OperationalPersistenceError(
                        "pending ready transition references are missing",
                    ) from None
                uow.audit.append(OperationalAuditRecord(
                    audit_id=self._audit_id_factory(),
                    event_type=OperationalAuditEventType.READY_TRANSITION_ABANDONED,
                    code=OperationalAuditCode.TRANSITION_ABANDONED_RESTART_RECONCILIATION,
                    occurred_at=updated_at,
                    system_identity_id=self._system_identity_id,
                    worker_id=self._worker_id,
                    report_id=transition.report_id,
                    decision_id=transition.decision_id,
                    transition_id=transition.transition_id,
                    capability_id=None,
                    correlation_id=current_boot_id,
                    causation_id=transition.transition_id,
                    evidence_reference=decision.evidence_reference,
                    provenance=_PROVENANCE,
                ))
                uow.commit()
