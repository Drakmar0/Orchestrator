"""Adversarial repository semantics under independent PostgreSQL sessions."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import sessionmaker

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.contracts.system import SystemState
from orchestrator.infrastructure.operational.postgresql.models import (
    CapabilityAssessmentRow,
    CapabilityRecordRow,
    OperationalReadinessReportRow,
    OperationalAuditRecordRow,
    ProbeResultRow,
    ReadinessCheckRow,
    ReadyGateDecisionRow,
    ReadyTransitionRecordRow,
)
from orchestrator.infrastructure.operational.postgresql.uow import (
    SqlAlchemyOperationalUnitOfWorkFactory,
)
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import RequirementLevel
from orchestrator.operational.contracts.qualification import (
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
)
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    OperationalReadinessReport,
    OperationalReadinessStatus,
    ReadinessCheck,
    ReadinessCheckStatus,
    ReadinessFailureCode,
)
from orchestrator.operational.contracts.ready_gate import (
    ReadyGateDecision,
    ReadyGateOutcome,
    ReadyGateDecision,
    ReadyGateOutcome,
    ReadyTransitionRecord,
    ReadyTransitionStatus,
)
from orchestrator.operational.ports.persistence import (
    AppendOnlyConflictError,
    OptimisticConcurrencyError,
)
from orchestrator.operational.profiles import create_initial_profile_catalog
from orchestrator.operational.readiness_policy import INITIAL_READINESS_POLICY


NOW = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000003401")
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000003402")
PROVENANCE = (ProvenanceEntry(key="source", value="task31.repository"),)


def _capability(status: CapabilityRecordStatus) -> CapabilityRecord:
    failure = None
    if status in (CapabilityRecordStatus.DEGRADED, CapabilityRecordStatus.REVOKED):
        from orchestrator.operational.contracts.capabilities import CapabilityFailureCode

        failure = (
            CapabilityFailureCode.ELIGIBILITY_REVOKED
            if status is CapabilityRecordStatus.REVOKED
            else CapabilityFailureCode.QUALIFICATION_DEGRADED
        )
    return CapabilityRecord(
        capability_id="runtime.python",
        worker_id=WORKER_ID,
        status=status,
        provider_reference="python-task31",
        provider_fingerprint="sha256:" + "a" * 64,
        observed_at=NOW,
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=None,
        worker_fingerprint="sha256:" + "b" * 64,
        evidence=(),
        failure_code=failure,
        revision=1,
        provenance=PROVENANCE,
    )


def _audit(*, audit_id: UUID, evidence_char: str = "a") -> OperationalAuditRecord:
    return OperationalAuditRecord(
        audit_id=audit_id,
        event_type=OperationalAuditEventType.READY_GATE_GRANTED,
        code=OperationalAuditCode.GATE_GRANTED,
        occurred_at=NOW,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        report_id=UUID("00000000-0000-0000-0000-000000003411"),
        decision_id=UUID("00000000-0000-0000-0000-000000003412"),
        transition_id=UUID("00000000-0000-0000-0000-000000003413"),
        capability_id=None,
        correlation_id=UUID("00000000-0000-0000-0000-000000003414"),
        causation_id=UUID("00000000-0000-0000-0000-000000003415"),
        evidence_reference="sha256:" + evidence_char * 64,
        provenance=PROVENANCE,
    )


def _append_contract(kind: str, *, item_id: UUID, divergent: bool = False):
    profile = create_initial_profile_catalog().operational_profiles[0]
    if kind in {"capability_assessment", "qualification_assessment"}:
        return CapabilityAssessment(
            assessment_id=item_id,
            qualification_run_id=uuid4(),
            capability_id="runtime.python",
            worker_id=WORKER_ID,
            provider_reference="provider-task31",
            profile_version="2" if divergent else "1",
            previous_status=CapabilityRecordStatus.OBSERVED,
            resulting_status=CapabilityRecordStatus.QUALIFIED,
            assessed_at=NOW,
            valid_until=NOW + timedelta(minutes=5),
            probe_result_ids=(),
            failure_code=None,
            evidence=(),
            provenance=PROVENANCE,
        )
    if kind == "probe_result":
        return ProbeResult(
            probe_result_id=item_id,
            probe_id="python.present",
            capability_id="runtime.python",
            worker_id=WORKER_ID,
            provider_reference="provider-task31",
            started_at=NOW,
            completed_at=NOW + timedelta(seconds=1),
            outcome=ProbeOutcome.PASS,
            normalized_value="divergent" if divergent else "same",
            failure_code=None,
            evidence=(),
        )
    if kind == "readiness_report":
        return OperationalReadinessReport(
            report_id=item_id,
            system_identity_id=SYSTEM_ID,
            worker_id=WORKER_ID,
            evaluation_started_at=NOW,
            evaluation_completed_at=NOW + timedelta(seconds=1),
            policy_version=("other-policy" if divergent else INITIAL_READINESS_POLICY.policy_version),
            operational_profile_id=profile.profile_id,
            operational_profile_version=profile.profile_version,
            overall_status=OperationalReadinessStatus.READY_ELIGIBLE,
            valid_until=NOW + timedelta(minutes=5),
            checks=tuple(
                ReadinessCheck(
                    check_id=check_id,
                    status=ReadinessCheckStatus.PASS,
                    requirement=RequirementLevel.REQUIRED,
                    evaluated_at=NOW,
                    failure_code=None,
                    evidence=(),
                )
                for check_id in FIXED_READINESS_CHECK_IDS
            ),
            blockers=(),
            warnings=(),
            evidence=(),
        )
    if kind == "readiness_check":
        return ReadinessCheck(
            check_id="identity",
            status=(ReadinessCheckStatus.FAIL if divergent else ReadinessCheckStatus.PASS),
            requirement=RequirementLevel.REQUIRED,
            evaluated_at=NOW,
            failure_code=(
                ReadinessFailureCode.CHECK_EXECUTION_FAILED if divergent else None
            ),
            evidence=(),
        )
    if kind == "ready_decision":
        return ReadyGateDecision(
            decision_id=item_id,
            report_id=uuid4(),
            system_identity_id=SYSTEM_ID,
            worker_id=WORKER_ID,
            outcome=ReadyGateOutcome.GRANTED,
            decided_at=NOW,
            policy_version="other-policy" if divergent else INITIAL_READINESS_POLICY.policy_version,
            operational_profile_id=profile.profile_id,
            operational_profile_version=profile.profile_version,
            reason_codes=(),
            evidence_reference="sha256:" + "e" * 64,
            provenance=PROVENANCE,
        )
    raise AssertionError(f"unknown append-only family: {kind}")


def _append_record(uow, kind: str, record, *, parent_report_id: UUID | None = None) -> None:
    if kind == "capability_assessment":
        uow.capabilities.add_assessment(record)
    elif kind == "probe_result":
        uow.qualifications.add_results((record,))
    elif kind == "qualification_assessment":
        uow.qualifications.add_assessment(record)
    elif kind == "readiness_report":
        uow.readiness.add_report(record)
    elif kind == "readiness_check":
        assert parent_report_id is not None
        uow.readiness.add_checks(parent_report_id, (record,))
    elif kind == "ready_decision":
        uow.ready_gate.add_decision(record)
    else:
        raise AssertionError(f"unknown append-only family: {kind}")


def _append_row_and_key(kind: str):
    return {
        "capability_assessment": (CapabilityAssessmentRow, CapabilityAssessmentRow.assessment_id),
        "qualification_assessment": (CapabilityAssessmentRow, CapabilityAssessmentRow.assessment_id),
        "probe_result": (ProbeResultRow, ProbeResultRow.probe_result_id),
        "readiness_report": (OperationalReadinessReportRow, OperationalReadinessReportRow.report_id),
        "readiness_check": (ReadinessCheckRow, ReadinessCheckRow.check_id),
        "ready_decision": (ReadyGateDecisionRow, ReadyGateDecisionRow.decision_id),
    }[kind]


def _transition_records() -> tuple[ReadyGateDecision, ReadyTransitionRecord]:
    decision = ReadyGateDecision(
        decision_id=UUID("00000000-0000-0000-0000-000000003420"),
        report_id=UUID("00000000-0000-0000-0000-000000003421"),
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        outcome=ReadyGateOutcome.GRANTED,
        decided_at=NOW,
        policy_version="task31-policy-v1",
        operational_profile_id="orchestrator.local",
        operational_profile_version="task31-profile-v1",
        reason_codes=(),
        evidence_reference="sha256:" + "c" * 64,
        provenance=PROVENANCE,
    )
    transition = ReadyTransitionRecord(
        transition_id=UUID("00000000-0000-0000-0000-000000003422"),
        decision_id=decision.decision_id,
        report_id=decision.report_id,
        from_state=SystemState.INITIALIZING,
        to_state=SystemState.READY,
        status=ReadyTransitionStatus.PENDING,
        created_at=NOW,
        updated_at=NOW,
        failure_code=None,
        revision=1,
        provenance=PROVENANCE,
    )
    return decision, transition


@pytest.mark.postgres_integration
def test_concurrent_capability_puts_with_same_revision_have_one_winner(
    isolated_postgres_database,
) -> None:
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(isolated_postgres_database.engine, expire_on_commit=False),
    )
    with factory() as uow:
        uow.capabilities.add(_capability(CapabilityRecordStatus.OBSERVED))
        uow.commit()
    barrier = Barrier(2)

    def update(status: CapabilityRecordStatus) -> str:
        try:
            with factory() as uow:
                barrier.wait(timeout=10)
                uow.capabilities.put(_capability(status), expected_revision=1)
                uow.commit()
            return "updated"
        except OptimisticConcurrencyError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = tuple(executor.map(
            update,
            (CapabilityRecordStatus.DEGRADED, CapabilityRecordStatus.REVOKED),
        ))
    assert sorted(outcomes) == ["conflict", "updated"]
    with isolated_postgres_database.connect() as connection:
        revision, status = connection.execute(
            select(CapabilityRecordRow.revision, CapabilityRecordRow.status).where(
                CapabilityRecordRow.worker_id == WORKER_ID,
                CapabilityRecordRow.capability_id == "runtime.python",
            ),
        ).one()
    assert revision == 2
    assert status in (
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.REVOKED,
    )


@pytest.mark.postgres_integration
def test_concurrent_ready_transition_puts_with_same_revision_have_one_winner(
    isolated_postgres_database,
) -> None:
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(isolated_postgres_database.engine, expire_on_commit=False),
    )
    decision, transition = _transition_records()
    with factory() as uow:
        uow.ready_gate.add_decision(decision)
        uow.ready_gate.add_transition(transition)
        uow.commit()
    barrier = Barrier(2)

    def update() -> str:
        try:
            with factory() as uow:
                barrier.wait(timeout=10)
                changed = transition.model_copy(
                    update={
                        "status": ReadyTransitionStatus.APPLIED,
                        "updated_at": NOW + timedelta(seconds=1),
                    },
                )
                uow.ready_gate.put_transition(changed, expected_revision=1)
                uow.commit()
            return "updated"
        except OptimisticConcurrencyError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = tuple(executor.map(lambda _index: update(), range(2)))
    assert sorted(outcomes) == ["conflict", "updated"]
    with isolated_postgres_database.connect() as connection:
        status, revision = connection.execute(
            select(ReadyTransitionRecordRow.status, ReadyTransitionRecordRow.revision).where(
                ReadyTransitionRecordRow.transition_id == transition.transition_id,
            ),
        ).one()
    assert status is ReadyTransitionStatus.APPLIED
    assert revision == 2


@pytest.mark.postgres_integration
@pytest.mark.parametrize("divergent", (False, True), ids=("identical", "divergent"))
def test_concurrent_audit_append_retries_are_idempotent_or_conflict_without_mutation(
    isolated_postgres_database,
    divergent: bool,
) -> None:
    engine = isolated_postgres_database.engine
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(engine, expire_on_commit=False),
    )
    barrier = Barrier(2)

    def synchronize_audit_reads(
        connection,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ) -> None:
        if statement.lstrip().upper().startswith("INSERT") and "operational_audit_records" in statement:
            barrier.wait(timeout=10)

    audit_id = uuid4()
    records = (
        _audit(audit_id=audit_id),
        _audit(audit_id=audit_id, evidence_char="d" if divergent else "a"),
    )
    if divergent:
        with factory() as uow:
            uow.audit.append(records[0])
            uow.commit()
    event.listen(engine, "before_cursor_execute", synchronize_audit_reads)

    def append(record: OperationalAuditRecord) -> str:
        try:
            with factory() as uow:
                uow.audit.append(record)
                uow.commit()
            return "appended"
        except AppendOnlyConflictError:
            return "conflict"
        except Exception as error:
            # Capture only the public type; never put driver/SQL text in test output.
            return type(error).__name__

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = tuple(executor.map(append, records))
    finally:
        event.remove(engine, "before_cursor_execute", synchronize_audit_reads)

    expected = ["appended", "conflict"] if divergent else ["appended", "appended"]
    assert sorted(outcomes) == expected
    with isolated_postgres_database.connect() as connection:
        evidence_references = connection.execute(
            select(OperationalAuditRecordRow.evidence_reference).where(
                OperationalAuditRecordRow.audit_id == records[0].audit_id,
            ),
        ).scalars().all()
    assert evidence_references == [records[0].evidence_reference]


@pytest.mark.postgres_integration
@pytest.mark.parametrize(
    "kind",
    (
        "capability_assessment",
        "probe_result",
        "qualification_assessment",
        "readiness_report",
        "readiness_check",
        "ready_decision",
    ),
)
def test_concurrent_append_only_families_preserve_retry_semantics(
    isolated_postgres_database,
    kind: str,
) -> None:
    """Exercise first-write races and divergent retries with independent UoWs."""
    database = isolated_postgres_database
    engine = database.engine
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(engine, expire_on_commit=False),
    )
    row_model, identity_column = _append_row_and_key(kind)
    table_name = row_model.__tablename__

    def prepare(kind_id: UUID, parent_report_id: UUID | None, record) -> None:
        if kind == "readiness_check" and parent_report_id is not None:
            parent = _append_contract(
                "readiness_report",
                item_id=parent_report_id,
            )
            with factory() as uow:
                uow.readiness.add_report(parent)
                uow.commit()
        with factory() as uow:
            _append_record(
                uow,
                kind,
                record,
                parent_report_id=parent_report_id,
            )
            uow.commit()

    def concurrent(
        records,
        parent_report_id: UUID | None,
        *,
        synchronize_on: str,
    ) -> tuple[str, ...]:
        barrier = Barrier(2)

        def synchronize_reads(
            _connection,
            _cursor,
            statement,
            _parameters,
            _context,
            _executemany,
        ) -> None:
            normalized = statement.lstrip().upper()
            if synchronize_on == "insert" and normalized.startswith("INSERT") and table_name in statement:
                barrier.wait(timeout=10)
            elif synchronize_on == "select" and normalized.startswith("SELECT") and table_name in statement:
                barrier.wait(timeout=10)

        hook = "before_cursor_execute" if synchronize_on == "insert" else "after_cursor_execute"
        event.listen(engine, hook, synchronize_reads)

        def append(record) -> str:
            try:
                with factory() as uow:
                    _append_record(
                        uow,
                        kind,
                        record,
                        parent_report_id=parent_report_id,
                    )
                    uow.commit()
                return "appended"
            except AppendOnlyConflictError:
                return "conflict"
            except Exception as error:
                return type(error).__name__

        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                return tuple(executor.map(append, records))
        finally:
            event.remove(engine, hook, synchronize_reads)

    identical_id = uuid4()
    identical_parent = uuid4() if kind == "readiness_check" else None
    identical = _append_contract(kind, item_id=identical_id)
    if identical_parent is not None:
        identical_parent = uuid4()
    if identical_parent is not None:
        parent = _append_contract("readiness_report", item_id=identical_parent)
        with factory() as uow:
            uow.readiness.add_report(parent)
            uow.commit()
    outcomes = concurrent(
        (identical, identical),
        identical_parent,
        synchronize_on="insert",
    )
    assert sorted(outcomes) == ["appended", "appended"]

    divergent_id = uuid4()
    divergent_parent = uuid4() if kind == "readiness_check" else None
    original = _append_contract(kind, item_id=divergent_id)
    prepare(divergent_id, divergent_parent, original)
    divergent = _append_contract(kind, item_id=divergent_id, divergent=True)
    outcomes = concurrent(
        (divergent, divergent),
        divergent_parent,
        synchronize_on="select",
    )
    assert sorted(outcomes) == ["conflict", "conflict"]

    value_column = {
        "capability_assessment": CapabilityAssessmentRow.profile_version,
        "qualification_assessment": CapabilityAssessmentRow.profile_version,
        "probe_result": ProbeResultRow.normalized_value,
        "readiness_report": OperationalReadinessReportRow.policy_version,
        "readiness_check": ReadinessCheckRow.status,
        "ready_decision": ReadyGateDecisionRow.policy_version,
    }[kind]
    with database.connect() as connection:
        query = select(value_column).where(identity_column == (
            "identity" if kind == "readiness_check" else divergent_id
        ))
        if kind == "readiness_check":
            query = query.where(ReadinessCheckRow.report_id == divergent_parent)
        persisted_values = connection.execute(query).scalars().all()
    expected_value = (
        original.profile_version
        if kind in {"capability_assessment", "qualification_assessment"}
        else original.normalized_value
        if kind == "probe_result"
        else original.policy_version
        if kind in {"readiness_report", "ready_decision"}
        else original.status
    )
    assert persisted_values == [expected_value]
