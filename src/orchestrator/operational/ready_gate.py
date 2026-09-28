"""Apply the READY decision to one already-persisted readiness report."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from orchestrator.contracts.events import Event, EventDeliveryReport
from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.contracts.system import SystemState
from orchestrator.infrastructure.events.bus import EventBus, EventDeliveryError
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.contracts.common import require_utc_datetime
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessPolicy,
    OperationalReadinessReport,
    OperationalReadinessStatus,
)
from orchestrator.operational.contracts.ready_gate import (
    GateDenialCode,
    ReadyGateDecision,
    ReadyGateOutcome,
    ReadyTransitionFailureCode,
    ReadyTransitionRecord,
    ReadyTransitionStatus,
)
from orchestrator.operational.ports.persistence import (
    OperationalPersistenceError,
    OperationalUnitOfWorkFactory,
)
from orchestrator.runtime.bootstrap import FoundationRuntime


_PROVENANCE = (ProvenanceEntry(key="source", value="orchestrator.ready_gate"),)
_EVENT_SOURCE = "orchestrator.runtime.ready_gate"


class ReadyGateEventPublicationError(RuntimeError):
    """A gate event could not be published; only safe delivery metadata remains."""

    def __init__(
        self,
        decision_id: UUID,
        delivery_report: EventDeliveryReport | None,
        incident_persisted: bool,
    ) -> None:
        self.decision_id = decision_id
        self.delivery_report = delivery_report
        self.incident_persisted = incident_persisted
        super().__init__("ready gate event publication failed")


class _EventPublicationFailure(Exception):
    def __init__(self, event: Event, original_error: Exception) -> None:
        self.event_id = event.event_id
        self.delivery_report = (
            original_error.report
            if isinstance(original_error, EventDeliveryError)
            else None
        )
        super().__init__("ready gate event publication failed")


@dataclass(frozen=True, slots=True)
class ReadyGateContext:
    foundation_runtime: FoundationRuntime
    system_identity_id: UUID
    worker_id: UUID
    policy: OperationalReadinessPolicy
    operational_profile_id: str
    operational_profile_version: str
    correlation_id: UUID


class ReadyGate:
    """Persist, publish, and apply one READY decision in contract order."""

    def __init__(
        self,
        *,
        uow_factory: OperationalUnitOfWorkFactory,
        event_bus: EventBus,
        clock: Callable[[], datetime],
        uuid_factory: Callable[[], UUID] = uuid4,
    ) -> None:
        self._uow_factory = uow_factory
        self._event_bus = event_bus
        self._clock = clock
        self._uuid_factory = uuid_factory

    def evaluate(
        self,
        report: OperationalReadinessReport,
        context: ReadyGateContext,
    ) -> ReadyGateDecision:
        runtime = context.foundation_runtime
        if runtime.state is not SystemState.INITIALIZING:
            raise RuntimeError("READY gate requires FoundationRuntime INITIALIZING")

        decision_time = self._now()
        reasons = self._denial_reasons(report, context, decision_time)
        if not self._report_is_persisted(report):
            raise OperationalPersistenceError("readiness report is not persisted") from None

        decision = ReadyGateDecision(
            decision_id=self._uuid_factory(),
            report_id=report.report_id,
            system_identity_id=context.system_identity_id,
            worker_id=context.worker_id,
            outcome=ReadyGateOutcome.DENIED if reasons else ReadyGateOutcome.GRANTED,
            decided_at=decision_time,
            policy_version=context.policy.policy_version,
            operational_profile_id=context.operational_profile_id,
            operational_profile_version=context.operational_profile_version,
            reason_codes=reasons,
            evidence_reference=self._report_reference(report),
            provenance=_PROVENANCE,
        )
        transition = None
        if decision.outcome is ReadyGateOutcome.GRANTED:
            transition = ReadyTransitionRecord(
                transition_id=self._uuid_factory(),
                decision_id=decision.decision_id,
                report_id=report.report_id,
                from_state=SystemState.INITIALIZING,
                to_state=SystemState.READY,
                status=ReadyTransitionStatus.PENDING,
                created_at=decision_time,
                updated_at=decision_time,
                failure_code=None,
                revision=1,
                provenance=_PROVENANCE,
            )

        with self._uow_factory() as uow:
            uow.ready_gate.add_decision(decision)
            if transition is not None:
                uow.ready_gate.add_transition(transition)
                self._append_audit(
                    uow.audit, report, decision, context,
                    OperationalAuditEventType.READY_GATE_GRANTED,
                    OperationalAuditCode.GATE_GRANTED,
                    transition.transition_id,
                    decision.decision_id,
                )
            else:
                for reason in reasons:
                    self._append_audit(
                        uow.audit, report, decision, context,
                        OperationalAuditEventType.READY_GATE_DENIED,
                        OperationalAuditCode[f"GATE_DENIED_{reason.name}"],
                        None,
                        decision.decision_id,
                    )
            uow.commit()

        if decision.outcome is ReadyGateOutcome.DENIED:
            evaluated = self._event(
                "ready_gate.evaluated", context,
                {"decision_id": str(decision.decision_id),
                 "report_id": str(report.report_id),
                 "outcome": decision.outcome.value},
                context.correlation_id,
            )
            try:
                self._publish(evaluated)
            except _EventPublicationFailure as error:
                incident_persisted = self._persist_denied_publication_incident(
                    report, decision, context, error.event_id,
                )
                raise ReadyGateEventPublicationError(
                    decision.decision_id, error.delivery_report, incident_persisted,
                ) from None
            denied = self._decision_event(decision, report, context, evaluated.event_id)
            try:
                self._publish(denied)
            except _EventPublicationFailure as error:
                incident_persisted = self._persist_denied_publication_incident(
                    report, decision, context, error.event_id,
                )
                raise ReadyGateEventPublicationError(
                    decision.decision_id, error.delivery_report, incident_persisted,
                ) from None
            return decision

        assert transition is not None
        evaluated = self._event(
            "ready_gate.evaluated", context,
            {"decision_id": str(decision.decision_id),
             "report_id": str(report.report_id),
             "outcome": decision.outcome.value},
            context.correlation_id,
        )
        try:
            self._publish(evaluated)
        except _EventPublicationFailure as error:
            failed_event = error.event_id
            incident_persisted = self._fail_granted_publication(
                report, decision, transition, context, failed_event,
            )
            raise ReadyGateEventPublicationError(
                decision.decision_id, error.delivery_report, incident_persisted,
            ) from None
        granted = self._decision_event(decision, report, context, evaluated.event_id)
        try:
            self._publish(granted)
        except _EventPublicationFailure as error:
            incident_persisted = self._fail_granted_publication(
                report, decision, transition, context, error.event_id,
            )
            raise ReadyGateEventPublicationError(
                decision.decision_id, error.delivery_report, incident_persisted,
            ) from None

        try:
            runtime.transition_to(SystemState.READY)
        except Exception:
            self._mark_transition_failed(
                report, decision, transition, context,
                ReadyTransitionFailureCode.STATE_TRANSITION_FAILED,
                decision.decision_id,
                audit_publication_failure=False,
            )
            raise

        try:
            self._mark_transition_applied(report, decision, transition, context)
        except Exception:
            self._persist_applied_persistence_incident(
                report, decision, transition, context,
            )
            raise OperationalPersistenceError(
                "ready transition applied persistence failed",
            ) from None

        ready_event = self._event(
            "runtime.ready", context,
            {"decision_id": str(decision.decision_id),
             "transition_id": str(transition.transition_id),
             "worker_id": str(context.worker_id),
             "operational_profile_id": context.operational_profile_id},
            granted.event_id,
        )
        try:
            self._publish(ready_event)
        except _EventPublicationFailure as error:
            incident_persisted = self._persist_runtime_ready_incident(
                report, decision, transition, context,
                error.event_id,
            )
            raise ReadyGateEventPublicationError(
                decision.decision_id,
                error.delivery_report,
                incident_persisted,
            ) from None
        return decision

    def _denial_reasons(self, report, context, now):
        reasons = []
        if now >= report.valid_until:
            reasons.append(GateDenialCode.REPORT_EXPIRED)
        if report.system_identity_id != context.system_identity_id:
            reasons.append(GateDenialCode.REPORT_IDENTITY_MISMATCH)
        if report.worker_id != context.worker_id:
            reasons.append(GateDenialCode.REPORT_WORKER_MISMATCH)
        if (
            report.policy_version != context.policy.policy_version
            or report.operational_profile_id != context.operational_profile_id
            or report.operational_profile_version != context.operational_profile_version
        ):
            reasons.append(GateDenialCode.POLICY_VERSION_MISMATCH)
        if report.overall_status not in {
            OperationalReadinessStatus.READY_ELIGIBLE,
            OperationalReadinessStatus.READY_WITH_WARNINGS,
        }:
            reasons.append(GateDenialCode.REPORT_NOT_READY)
        return tuple(reasons)

    def _report_is_persisted(self, report):
        with self._uow_factory() as uow:
            return uow.readiness.exists(report.report_id)

    def _now(self) -> datetime:
        return require_utc_datetime(self._clock())

    @staticmethod
    def _report_reference(report):
        canonical = json.dumps(
            report.model_dump(mode="json"), sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
        return "sha256:" + hashlib.sha256(canonical).hexdigest()

    def _event(self, event_type, context, payload, causation_id):
        return Event(
            event_id=self._uuid_factory(),
            event_type=event_type,
            timestamp=self._now(),
            source=_EVENT_SOURCE,
            payload=payload,
            correlation_id=context.correlation_id,
            causation_id=causation_id,
            provenance={"source": "ready_gate"},
            priority=100,
        )

    def _decision_event(self, decision, report, context, causation_id):
        denied = decision.outcome is ReadyGateOutcome.DENIED
        reason = decision.reason_codes[0].value if denied else None
        event_type = "ready_gate.denied" if denied else "ready_gate.granted"
        return self._event(
            event_type, context,
            {"decision_id": str(decision.decision_id),
             "report_id": str(report.report_id),
             "worker_id": str(context.worker_id),
             "primary_reason_code": reason,
             "reason_code_count": len(decision.reason_codes)},
            causation_id,
        )

    def _publish(self, event):
        try:
            asyncio.run(self._event_bus.publish_tracked(event))
        except Exception as error:
            raise _EventPublicationFailure(event, error) from None

    def _append_audit(self, repository, report, decision, context, event_type,
                      code, transition_id, causation_id, occurred_at=None):
        repository.append(OperationalAuditRecord(
            audit_id=self._uuid_factory(),
            event_type=event_type,
            code=code,
            occurred_at=decision.decided_at if occurred_at is None else occurred_at,
            system_identity_id=context.system_identity_id,
            worker_id=context.worker_id,
            report_id=report.report_id,
            decision_id=decision.decision_id,
            transition_id=transition_id,
            capability_id=None,
            correlation_id=context.correlation_id,
            causation_id=causation_id,
            evidence_reference=decision.evidence_reference,
            provenance=_PROVENANCE,
        ))

    def _persist_incident(self, report, decision, transition, context,
                          event_type, code, causation_id):
        try:
            with self._uow_factory() as uow:
                self._append_audit(
                    uow.audit, report, decision, context, event_type, code,
                    transition.transition_id if transition is not None else None,
                    causation_id,
                    occurred_at=self._now(),
                )
                uow.commit()
            return True
        except Exception:
            return False

    def _persist_denied_publication_incident(self, report, decision, context, cause):
        return self._persist_incident(
            report, decision, None, context,
            OperationalAuditEventType.READY_GATE_DENIED_PUBLICATION_FAILED,
            OperationalAuditCode.GATE_DENIED_EVENT_PUBLICATION_FAILED,
            cause,
        )

    def _fail_granted_publication(self, report, decision, transition, context, cause):
        self._mark_transition_failed(
            report, decision, transition, context,
            ReadyTransitionFailureCode.GRANTED_EVENT_PUBLICATION_FAILED,
            cause,
        )
        return self._persist_incident(
            report, decision, transition, context,
            OperationalAuditEventType.READY_GATE_GRANTED_PUBLICATION_FAILED,
            OperationalAuditCode.GATE_GRANTED_EVENT_PUBLICATION_FAILED,
            cause,
        )

    def _mark_transition_failed(self, report, decision, transition, context,
                                failure_code, cause, *, audit_publication_failure=True):
        updated_at = self._now()
        updated = transition.model_copy(update={
            "status": ReadyTransitionStatus.FAILED,
            "updated_at": updated_at,
            "failure_code": failure_code,
            "revision": transition.revision + 1,
        })
        with self._uow_factory() as uow:
            uow.ready_gate.put_transition(updated, expected_revision=transition.revision)
            if audit_publication_failure:
                self._append_audit(
                    uow.audit, report, decision, context,
                    OperationalAuditEventType.READY_TRANSITION_FAILED,
                    OperationalAuditCode.TRANSITION_FAILED_EVENT_PUBLICATION,
                    transition.transition_id, cause, occurred_at=updated_at,
                )
            uow.commit()

    def _mark_transition_applied(self, report, decision, transition, context):
        updated = transition.model_copy(update={
            "status": ReadyTransitionStatus.APPLIED,
            "updated_at": self._now(),
            "revision": transition.revision + 1,
        })
        with self._uow_factory() as uow:
            uow.ready_gate.put_transition(updated, expected_revision=transition.revision)
            self._append_audit(
                uow.audit, report, decision, context,
                OperationalAuditEventType.READY_TRANSITION_APPLIED,
                OperationalAuditCode.TRANSITION_APPLIED,
                transition.transition_id, transition.transition_id,
                occurred_at=updated.updated_at,
            )
            uow.commit()

    def _persist_applied_persistence_incident(self, report, decision, transition, context):
        return self._persist_incident(
            report, decision, transition, context,
            OperationalAuditEventType.READY_TRANSITION_APPLIED_PERSISTENCE_FAILED,
            OperationalAuditCode.TRANSITION_APPLIED_PERSISTENCE_FAILED,
            transition.transition_id,
        )

    def _persist_runtime_ready_incident(self, report, decision, transition,
                                        context, cause):
        return self._persist_incident(
            report, decision, transition, context,
            OperationalAuditEventType.RUNTIME_READY_PUBLICATION_FAILED,
            OperationalAuditCode.RUNTIME_READY_EVENT_PUBLICATION_FAILED,
            cause,
        )
