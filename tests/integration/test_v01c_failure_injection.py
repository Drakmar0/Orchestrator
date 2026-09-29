"""Real-PostgreSQL proof that failed readiness checks cannot grant READY."""

from __future__ import annotations

import asyncio
import importlib.util
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import URL, create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

_fixture_name = "v01c_postgresql_fixtures"
_fixture_module = sys.modules.get(_fixture_name)
if _fixture_module is None:
    _fixture_path = Path(__file__).parent / "postgresql" / "conftest.py"
    _fixture_spec = importlib.util.spec_from_file_location(
        _fixture_name,
        _fixture_path,
    )
    assert _fixture_spec is not None and _fixture_spec.loader is not None
    _fixture_module = importlib.util.module_from_spec(_fixture_spec)
    sys.modules[_fixture_name] = _fixture_module
    _fixture_spec.loader.exec_module(_fixture_module)
postgres_dsn = _fixture_module.postgres_dsn
isolated_postgres_database = _fixture_module.isolated_postgres_database

from orchestrator.contracts.system import SystemState
from orchestrator.contracts.events import Event
from orchestrator.infrastructure.events.bus import EventBus
from orchestrator.infrastructure.operational.probes import (
    ProbeOutputLimitExceeded,
    SafeProbeRunner,
)
from orchestrator.infrastructure.operational.storage_probe import (
    LocalStorageFilesystem,
    LocalStorageProbe,
)
from orchestrator.infrastructure.operational.postgresql.database import (
    build_operational_engine,
)
from orchestrator.infrastructure.operational.postgresql.integrity_probe import (
    PostgreSQLIntegrityProbe,
)
from orchestrator.infrastructure.operational.postgresql.models import (
    OperationalAuditRecordRow,
    OperationalReadinessReportRow,
    ReadyGateDecisionRow,
    ReadyTransitionRecordRow,
    integrity_sentinels,
)
from orchestrator.infrastructure.operational.postgresql.schema import (
    PostgreSQLSchemaRevisionReader,
)
from orchestrator.infrastructure.operational.postgresql.repositories import (
    SqlReadyGateRepository,
)
from orchestrator.infrastructure.operational.postgresql.uow import (
    SqlAlchemyOperationalUnitOfWorkFactory,
)
from orchestrator.operational.contracts.common import RequirementLevel
from orchestrator.operational.contracts.common import SecretReference
from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.providers import ProviderHandle, ProviderKind
from orchestrator.operational.qualification_policy import (
    DeterministicQualificationPolicy,
)
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    OperationalReadinessReport,
    OperationalReadinessStatus,
    ReadinessCheck,
    ReadinessCheckStatus,
    ReadinessFailureCode,
)
from orchestrator.operational.profiles import create_initial_profile_catalog
from orchestrator.operational.qualification_freshness import CurrentQualificationFacts
from orchestrator.operational.readiness_policy import INITIAL_READINESS_POLICY
from orchestrator.operational.readiness_checks import (
    capability_checks,
    database_connectivity_check,
    database_schema_check,
    event_pipeline_check,
    persistence_integrity_check,
    worker_health_check,
)
from orchestrator.operational.ready_gate import (
    ReadyGate,
    ReadyGateContext,
    ReadyGateEventPublicationError,
)
from orchestrator.operational.ready_transition_reconciler import (
    ReadyTransitionReconciler,
)
from orchestrator.operational.ports.persistence import (
    ClaimUnavailableError,
    OperationalPersistenceError,
)
from orchestrator.config.models import PostgreSQLConfig
from orchestrator.operational.contracts.qualification import (
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
)
from orchestrator.runtime.bootstrap import FoundationRuntime


NOW = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)


def _event_bus() -> EventBus:
    bus = EventBus()

    async def receive(_event) -> None:
        return None

    for event_type in ("ready_gate.evaluated", "ready_gate.denied"):
        asyncio.run(bus.subscribe(event_type, receive))
    return bus


def _report(
    system_id, worker_id, report_id, *,
    failing_check_id: str | None = None,
    failing_check: ReadinessCheck | None = None,
):
    if failing_check is not None:
        assert failing_check.status is ReadinessCheckStatus.FAIL
        assert failing_check_id is None
        failing_check_id = failing_check.check_id
    profile = create_initial_profile_catalog().operational_profiles[0]
    checks = tuple(
        failing_check if failing_check is not None and item == failing_check_id else ReadinessCheck(
            check_id=item,
            status=(
                ReadinessCheckStatus.FAIL
                if item == failing_check_id
                else ReadinessCheckStatus.PASS
            ),
            requirement=RequirementLevel.REQUIRED,
            evaluated_at=NOW,
            failure_code=(
                ReadinessFailureCode.CHECK_EXECUTION_FAILED
                if item == failing_check_id
                else None
            ),
            evidence=(),
        )
        for item in FIXED_READINESS_CHECK_IDS
    )
    return OperationalReadinessReport(
        report_id=report_id,
        system_identity_id=system_id,
        worker_id=worker_id,
        evaluation_started_at=NOW,
        evaluation_completed_at=NOW + timedelta(seconds=1),
        policy_version=INITIAL_READINESS_POLICY.policy_version,
        operational_profile_id=profile.profile_id,
        operational_profile_version=profile.profile_version,
        overall_status=(
            OperationalReadinessStatus.NOT_READY
            if failing_check_id is not None
            else OperationalReadinessStatus.READY_ELIGIBLE
        ),
        valid_until=NOW + timedelta(minutes=2),
        checks=checks,
        blockers=(failing_check_id,) if failing_check_id is not None else (),
        warnings=(),
        evidence=(),
    )


def _blocked_report(check_id: str, system_id, worker_id, report_id):
    return _report(system_id, worker_id, report_id, failing_check_id=check_id)


def _factory(database):
    return SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(database.engine, expire_on_commit=False),
    )


def _persist_report(factory, report) -> None:
    with factory() as uow:
        uow.readiness.add_report(report)
        uow.readiness.add_checks(report.report_id, report.checks)
        uow.commit()


def _gate(factory, bus, *, at=NOW + timedelta(seconds=2), clock=None):
    return ReadyGate(
        uow_factory=factory,
        event_bus=bus,
        clock=clock or (lambda: at),
        uuid_factory=uuid4,
    )


def _context(system_id, worker_id):
    profile = create_initial_profile_catalog().operational_profiles[0]
    foundation = FoundationRuntime()
    foundation.transition_to(SystemState.INITIALIZING)
    return ReadyGateContext(
        foundation_runtime=foundation,
        system_identity_id=system_id,
        worker_id=worker_id,
        policy=INITIAL_READINESS_POLICY,
        operational_profile_id=profile.profile_id,
        operational_profile_version=profile.profile_version,
        correlation_id=uuid4(),
    )


def _persisted_gate_state(database, report_id):
    with database.connect() as connection:
        decisions = connection.execute(
            select(ReadyGateDecisionRow.outcome).where(
                ReadyGateDecisionRow.report_id == report_id,
            ),
        ).scalars().all()
        transitions = connection.execute(
            select(
                ReadyTransitionRecordRow.status,
                ReadyTransitionRecordRow.failure_code,
            ).where(ReadyTransitionRecordRow.report_id == report_id),
        ).all()
        audits = connection.execute(
            select(OperationalAuditRecordRow.event_type).where(
                OperationalAuditRecordRow.report_id == report_id,
            ),
        ).scalars().all()
    return decisions, transitions, audits


def _assert_failed_check_is_durably_denied(database, failed_check) -> None:
    assert failed_check.status is ReadinessCheckStatus.FAIL
    factory = _factory(database)
    report = _report(
        uuid4(), uuid4(), uuid4(), failing_check=failed_check,
    )
    _persist_report(factory, report)
    context = _context(report.system_identity_id, report.worker_id)
    decision = _gate(factory, _event_bus()).evaluate(report, context)
    decisions, transitions, _audits = _persisted_gate_state(
        database, report.report_id,
    )
    assert decision.outcome.value == "DENIED"
    assert [item.value for item in decisions] == ["DENIED"]
    assert transitions == []
    assert context.foundation_runtime.state is SystemState.INITIALIZING


@pytest.mark.postgres_integration
@pytest.mark.parametrize("check_id", FIXED_READINESS_CHECK_IDS)
def test_required_check_failure_is_persisted_as_denial_and_never_ready(
    isolated_postgres_database,
    check_id: str,
) -> None:
    database = isolated_postgres_database
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(database.engine, expire_on_commit=False),
    )
    system_id, worker_id, report_id, boot_id = uuid4(), uuid4(), uuid4(), uuid4()
    report = _blocked_report(check_id, system_id, worker_id, report_id)
    with factory() as uow:
        uow.readiness.add_report(report)
        uow.readiness.add_checks(report_id, report.checks)
        uow.commit()

    profile = create_initial_profile_catalog().operational_profiles[0]
    foundation = FoundationRuntime()
    foundation.transition_to(SystemState.INITIALIZING)
    decision = ReadyGate(
        uow_factory=factory,
        event_bus=_event_bus(),
        clock=lambda: NOW + timedelta(seconds=2),
        uuid_factory=uuid4,
    ).evaluate(
        report,
        ReadyGateContext(
            foundation_runtime=foundation,
            system_identity_id=system_id,
            worker_id=worker_id,
            policy=INITIAL_READINESS_POLICY,
            operational_profile_id=profile.profile_id,
            operational_profile_version=profile.profile_version,
            correlation_id=boot_id,
        ),
    )

    assert decision.outcome.value == "DENIED"
    assert foundation.state is SystemState.INITIALIZING
    with database.connect() as connection:
        decisions = connection.execute(
            select(ReadyGateDecisionRow.outcome).where(
                ReadyGateDecisionRow.decision_id == decision.decision_id,
            ),
        ).scalars().all()
        transitions = connection.execute(
            select(ReadyTransitionRecordRow.transition_id).where(
                ReadyTransitionRecordRow.report_id == report_id,
            ),
        ).scalars().all()
    assert [item.value for item in decisions] == ["DENIED"]
    assert transitions == []


@pytest.mark.postgres_integration
@pytest.mark.parametrize(
    ("failure", "reason"),
    (
        ("expired", "REPORT_EXPIRED"),
        ("system_identity", "REPORT_IDENTITY_MISMATCH"),
        ("worker_identity", "REPORT_WORKER_MISMATCH"),
        ("profile_version", "POLICY_VERSION_MISMATCH"),
        ("policy_version", "POLICY_VERSION_MISMATCH"),
    ),
)
def test_stale_or_mismatched_durable_report_never_grants_ready(
    isolated_postgres_database, failure, reason,
) -> None:
    database = isolated_postgres_database
    factory = _factory(database)
    system_id, worker_id, report_id = uuid4(), uuid4(), uuid4()
    report = _report(system_id, worker_id, report_id)
    _persist_report(factory, report)
    context = _context(system_id, worker_id)
    at = NOW + timedelta(seconds=2)
    if failure == "expired":
        at = report.valid_until
    elif failure == "system_identity":
        context = replace(context, system_identity_id=uuid4())
    elif failure == "worker_identity":
        context = replace(context, worker_id=uuid4())
    elif failure == "profile_version":
        context = replace(context, operational_profile_version="mismatch")
    else:
        context = replace(
            context,
            policy=context.policy.model_copy(update={"policy_version": "mismatch"}),
        )

    decision = _gate(factory, _event_bus(), at=at).evaluate(report, context)
    decisions, transitions, audits = _persisted_gate_state(database, report_id)
    assert decision.outcome.value == "DENIED"
    assert reason in {item.value for item in decision.reason_codes}
    assert [item.value for item in decisions] == ["DENIED"]
    assert transitions == []
    assert "ready_gate.denied" in {item.value for item in audits}
    assert context.foundation_runtime.state is SystemState.INITIALIZING


@pytest.mark.postgres_integration
def test_unpersisted_report_cannot_create_a_gate_decision(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    report = _report(uuid4(), uuid4(), uuid4())
    context = _context(report.system_identity_id, report.worker_id)
    with pytest.raises(OperationalPersistenceError, match="readiness report is not persisted"):
        _gate(_factory(database), _event_bus()).evaluate(report, context)
    assert _persisted_gate_state(database, report.report_id) == ([], [], [])
    assert context.foundation_runtime.state is SystemState.INITIALIZING


@pytest.mark.postgres_integration
def test_zero_gate_event_subscribers_follow_the_approved_success_policy(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    factory = _factory(database)
    report = _report(uuid4(), uuid4(), uuid4())
    _persist_report(factory, report)
    context = _context(report.system_identity_id, report.worker_id)
    decision = _gate(factory, EventBus()).evaluate(report, context)
    decisions, transitions, audits = _persisted_gate_state(database, report.report_id)
    assert decision.outcome.value == "GRANTED"
    assert [item.value for item in decisions] == ["GRANTED"]
    assert [item[0].value for item in transitions] == ["APPLIED"]
    assert "ready_transition.applied" in {item.value for item in audits}
    assert context.foundation_runtime.state is SystemState.READY


def _failing_event_bus(event_type: str, *, partial: bool) -> EventBus:
    bus = _event_bus()

    async def received(_event) -> None:
        return None

    async def reject(_event) -> None:
        raise RuntimeError("private event subscriber detail")

    if partial:
        asyncio.run(bus.subscribe(event_type, received))
    asyncio.run(bus.subscribe(event_type, reject))
    return bus


@pytest.mark.postgres_integration
@pytest.mark.parametrize(
    ("failed_event", "blocked_check", "expected_status", "expected_incident"),
    (
        ("ready_gate.granted", None, "FAILED", "ready_gate.granted.publication_failed"),
        ("ready_gate.denied", "security", None, "ready_gate.denied.publication_failed"),
    ),
)
def test_partial_gate_event_failure_persists_incident_without_false_ready(
    isolated_postgres_database,
    failed_event, blocked_check, expected_status, expected_incident,
) -> None:
    database = isolated_postgres_database
    factory = _factory(database)
    report = _report(uuid4(), uuid4(), uuid4(), failing_check_id=blocked_check)
    _persist_report(factory, report)
    context = _context(report.system_identity_id, report.worker_id)
    with pytest.raises(ReadyGateEventPublicationError) as caught:
        _gate(factory, _failing_event_bus(failed_event, partial=True)).evaluate(
            report, context,
        )
    decisions, transitions, audits = _persisted_gate_state(database, report.report_id)
    assert caught.value.delivery_report.delivered_count >= 1
    assert caught.value.incident_persisted is True
    assert "private event subscriber detail" not in str(caught.value)
    assert [item[0].value for item in transitions] == (
        [expected_status] if expected_status is not None else []
    )
    assert len(decisions) == 1
    assert expected_incident in {item.value for item in audits}
    assert context.foundation_runtime.state is SystemState.INITIALIZING


@pytest.mark.postgres_integration
def test_crash_after_pending_is_reconciled_without_inheriting_ready(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    factory = _factory(database)
    report = _report(uuid4(), uuid4(), uuid4())
    _persist_report(factory, report)
    context = _context(report.system_identity_id, report.worker_id)
    calls = 0

    def crash_after_pending():
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("simulated crash after durable PENDING")
        return NOW + timedelta(seconds=2)

    with pytest.raises(RuntimeError, match="simulated crash"):
        _gate(factory, _event_bus(), clock=crash_after_pending).evaluate(report, context)
    _, transitions, _ = _persisted_gate_state(database, report.report_id)
    assert [item[0].value for item in transitions] == ["PENDING"]
    assert context.foundation_runtime.state is SystemState.INITIALIZING

    next_boot = FoundationRuntime()
    next_boot.transition_to(SystemState.INITIALIZING)
    ReadyTransitionReconciler(
        uow_factory=factory,
        system_identity_id=report.system_identity_id,
        worker_id=report.worker_id,
        clock=lambda: NOW + timedelta(seconds=3),
        audit_id_factory=uuid4,
    ).reconcile(uuid4())
    _, transitions, audits = _persisted_gate_state(database, report.report_id)
    assert [item[0].value for item in transitions] == ["ABANDONED"]
    assert "ready_transition.abandoned" in {item.value for item in audits}
    assert next_boot.state is SystemState.INITIALIZING


@pytest.mark.postgres_integration
def test_applied_persistence_failure_keeps_ready_and_durable_pending(
    isolated_postgres_database, monkeypatch,
) -> None:
    database = isolated_postgres_database
    factory = _factory(database)
    report = _report(uuid4(), uuid4(), uuid4())
    _persist_report(factory, report)
    context = _context(report.system_identity_id, report.worker_id)

    def reject_applied(_self, _record, *, expected_revision):
        del expected_revision
        raise OperationalPersistenceError("injected applied write failure")

    with monkeypatch.context() as patches:
        patches.setattr(SqlReadyGateRepository, "put_transition", reject_applied)
        with pytest.raises(OperationalPersistenceError, match="applied persistence failed"):
            _gate(factory, _event_bus()).evaluate(report, context)

    decisions, transitions, audits = _persisted_gate_state(database, report.report_id)
    assert [item.value for item in decisions] == ["GRANTED"]
    assert [item[0].value for item in transitions] == ["PENDING"]
    assert "ready_transition.applied_persistence_failed" in {
        item.value for item in audits
    }
    assert context.foundation_runtime.state is SystemState.READY


@pytest.mark.postgres_integration
def test_runtime_ready_publication_failure_preserves_applied_state(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    factory = _factory(database)
    report = _report(uuid4(), uuid4(), uuid4())
    _persist_report(factory, report)
    context = _context(report.system_identity_id, report.worker_id)
    with pytest.raises(ReadyGateEventPublicationError) as caught:
        _gate(
            factory,
            _failing_event_bus("runtime.ready", partial=False),
        ).evaluate(report, context)
    decisions, transitions, audits = _persisted_gate_state(database, report.report_id)
    assert caught.value.incident_persisted is True
    assert [item.value for item in decisions] == ["GRANTED"]
    assert [item[0].value for item in transitions] == ["APPLIED"]
    assert "runtime.ready.publication_failed" in {item.value for item in audits}
    assert context.foundation_runtime.state is SystemState.READY


class _SqlConnectionProbe:
    def __init__(self, engine):
        self._engine = engine

    def connect(self):
        return _SqlConnection(self._engine.connect())


class _SqlConnection:
    def __init__(self, connection):
        self._connection = connection

    def begin(self):
        return self._connection.begin()

    def select_one(self):
        return self._connection.exec_driver_sql("SELECT 1")

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()


@pytest.mark.postgres_integration
def test_database_outage_denies_ready_without_a_durable_report(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    with database.connect() as connection:
        before = (
            connection.execute(
                select(func.count()).select_from(OperationalReadinessReportRow),
            ).scalar_one(),
            connection.execute(
                select(func.count()).select_from(ReadyGateDecisionRow),
            ).scalar_one(),
        )
    offline_engine = create_engine(
        database.url.set(port=1),
        connect_args={"connect_timeout": 1},
    )
    try:
        check = database_connectivity_check(
            _SqlConnectionProbe(offline_engine), NOW,
        )
    finally:
        offline_engine.dispose()
    assert check.failure_code is ReadinessFailureCode.DATABASE_UNREACHABLE
    assert check.status is ReadinessCheckStatus.FAIL
    with database.connect() as connection:
        after = (
            connection.execute(
            select(func.count()).select_from(OperationalReadinessReportRow),
            ).scalar_one(),
            connection.execute(
            select(func.count()).select_from(ReadyGateDecisionRow),
            ).scalar_one(),
        )
    assert after == before


@pytest.mark.postgres_integration
def test_unresolvable_database_secret_fails_before_connecting_without_leak(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    with database.connect() as connection:
        decisions_before = connection.execute(
            select(func.count()).select_from(ReadyGateDecisionRow),
        ).scalar_one()
    target = URL.create(
        database.url.drivername,
        host=database.url.host,
        port=database.url.port,
        database=database.url.database,
    ).render_as_string(hide_password=False)
    config = PostgreSQLConfig(
        target=target,
        secret=SecretReference(provider="env", key="INTEGRATION_DB_SECRET"),
        required_revision="0002_v01c_readiness_claim_locks",
    )

    class RejectSecret:
        def resolve(self, _reference):
            raise RuntimeError("private secret resolution detail")

    with pytest.raises(OperationalPersistenceError) as caught:
        build_operational_engine(config, RejectSecret())
    assert str(caught.value) == "operational database engine creation failed"
    assert "private secret resolution detail" not in str(caught.value)
    assert caught.value.__cause__ is None
    with database.connect() as connection:
        assert connection.execute(
            select(func.count()).select_from(ReadyGateDecisionRow),
        ).scalar_one() == decisions_before


@pytest.mark.postgres_integration
def test_wrong_actual_postgresql_schema_revision_is_durably_denied(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    reader = PostgreSQLSchemaRevisionReader(database.engine)
    assert reader.current_revision() == ("0003_v01c_operational_healthcheck",)
    check = database_schema_check(
        reader,
        "0002_v01c_readiness_claim_locks",
        INITIAL_READINESS_POLICY.schema_compatibility_policy,
        NOW,
    )
    assert check.failure_code is ReadinessFailureCode.SCHEMA_INCOMPATIBLE
    _assert_failed_check_is_durably_denied(database, check)


def _capability_record(requirement, worker_id, *, status, expired=False):
    qualified = status is CapabilityRecordStatus.QUALIFIED
    failure_codes = {
        CapabilityRecordStatus.DEGRADED: CapabilityFailureCode.QUALIFICATION_DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE: CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
        CapabilityRecordStatus.REVOKED: CapabilityFailureCode.ELIGIBILITY_REVOKED,
    }
    return CapabilityRecord(
        capability_id=requirement.capability_id,
        worker_id=worker_id,
        status=status,
        provider_reference="integration-provider",
        provider_fingerprint=(
            None if status is CapabilityRecordStatus.UNAVAILABLE else "fingerprint"
        ),
        observed_at=NOW - timedelta(minutes=2),
        qualified_at=NOW - timedelta(minutes=1) if qualified else None,
        valid_until=(
            NOW if expired else NOW + timedelta(minutes=1)
        ) if qualified else None,
        qualification_profile_version=(
            requirement.qualification_profile_version if qualified else None
        ),
        dependency_fingerprint="dependency-fingerprint",
        worker_fingerprint="worker-fingerprint",
        evidence=(),
        failure_code=failure_codes.get(status),
        revision=1,
        provenance=(),
    )


@pytest.mark.postgres_integration
@pytest.mark.parametrize(
    ("failure", "expected_check"),
    (
        ("unavailable", "required_capabilities"),
        ("revoked", "required_capabilities"),
        ("expired", "qualification_freshness"),
    ),
)
def test_required_capability_failure_blocks_durable_ready_decision(
    isolated_postgres_database, failure, expected_check,
) -> None:
    database = isolated_postgres_database
    profile = create_initial_profile_catalog().operational_profiles[0]
    required = tuple(
        item for item in profile.requirements
        if item.requirement is RequirementLevel.REQUIRED
    )
    worker_id = uuid4()
    records = tuple(
        _capability_record(
            requirement,
            worker_id,
            status=(
                CapabilityRecordStatus.UNAVAILABLE if failure == "unavailable"
                else CapabilityRecordStatus.REVOKED if failure == "revoked"
                else CapabilityRecordStatus.QUALIFIED
            ) if index == 0 and failure != "expired" else CapabilityRecordStatus.QUALIFIED,
            expired=index == 0 and failure == "expired",
        )
        for index, requirement in enumerate(required)
    )
    facts = {
        (item.capability_id, item.provider_reference): CurrentQualificationFacts(
            profile_version=required[index].qualification_profile_version,
            provider_fingerprint="fingerprint",
            dependency_fingerprint="dependency-fingerprint",
            worker_fingerprint="worker-fingerprint",
            explicit_requalification=False,
        )
        for index, item in enumerate(records)
    }
    checks = capability_checks(
        profile, records, facts, INITIAL_READINESS_POLICY, NOW,
    )
    check = next(item for item in checks if item.check_id == expected_check)
    assert check.status is ReadinessCheckStatus.FAIL
    _assert_failed_check_is_durably_denied(database, check)


@pytest.mark.postgres_integration
def test_blocking_worker_health_denies_ready_in_postgresql(
    isolated_postgres_database,
) -> None:
    check = worker_health_check(None, NOW)
    assert check.failure_code is ReadinessFailureCode.WORKER_HEALTH_DEGRADED
    _assert_failed_check_is_durably_denied(isolated_postgres_database, check)


@pytest.mark.postgres_integration
@pytest.mark.parametrize("delivery", ("zero", "partial", "failed"))
def test_event_pipeline_failure_policy_is_durably_denied(
    isolated_postgres_database, delivery,
) -> None:
    bus = EventBus()

    async def accept(_event):
        return None

    async def reject(_event):
        raise RuntimeError("private event subscriber detail")

    if delivery == "partial":
        asyncio.run(bus.subscribe("operational.readiness.checked", accept))
    if delivery in {"partial", "failed"}:
        asyncio.run(bus.subscribe("operational.readiness.checked", reject))
    event = Event(
        event_id=uuid4(),
        event_type="operational.readiness.checked",
        timestamp=NOW,
        source="orchestrator.runtime.readiness",
        payload={},
        correlation_id=uuid4(),
        causation_id=uuid4(),
        provenance={"source": "integration-test"},
        priority=100,
    )
    check = asyncio.run(event_pipeline_check(
        bus, event, NOW, require_audit_subscriber=True,
    ))
    assert check.failure_code is ReadinessFailureCode.EVENT_PIPELINE_FAILED
    _assert_failed_check_is_durably_denied(isolated_postgres_database, check)


@pytest.mark.postgres_integration
@pytest.mark.parametrize("failure", ("commit", "rollback"))
def test_uow_transaction_failure_rolls_back_and_does_not_leak_driver_details(
    isolated_postgres_database, failure,
) -> None:
    database = isolated_postgres_database
    report = _report(uuid4(), uuid4(), uuid4())

    class FailingSession(Session):
        def commit(self):
            if failure == "commit":
                self.flush()
                raise RuntimeError("private driver commit detail")
            return super().commit()

        def rollback(self):
            super().rollback()
            if failure == "rollback":
                raise RuntimeError("private driver rollback detail")

    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(database.engine, class_=FailingSession, expire_on_commit=False),
    )
    with pytest.raises(OperationalPersistenceError) as caught:
        with factory() as uow:
            uow.readiness.add_report(report)
            if failure == "commit":
                uow.commit()
    assert "private driver" not in str(caught.value)
    assert caught.value.__cause__ is None
    with database.connect() as connection:
        assert connection.execute(
            select(func.count()).select_from(OperationalReadinessReportRow).where(
                OperationalReadinessReportRow.report_id == report.report_id,
            ),
        ).scalar_one() == 0
        assert connection.execute(
            select(func.count()).select_from(ReadyGateDecisionRow).where(
                ReadyGateDecisionRow.report_id == report.report_id,
            ),
        ).scalar_one() == 0


@pytest.mark.postgres_integration
def test_expired_readiness_lease_rejects_final_write_before_any_report_row(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    factory = _factory(database)
    profile = create_initial_profile_catalog().operational_profiles[0]
    system_id, worker_id, run_id, report_id = uuid4(), uuid4(), uuid4(), uuid4()
    lease_expiry = NOW + timedelta(seconds=10)
    with factory() as uow:
        uow.readiness.claim(
            system_id, worker_id, run_id,
            profile.profile_id, profile.profile_version,
            NOW, lease_expiry,
        )
        uow.commit()
    with pytest.raises(ClaimUnavailableError, match="readiness claim unavailable"):
        with factory() as uow:
            uow.readiness.require_owned_live_claim_for_update(run_id, lease_expiry)
            uow.readiness.add_report(_report(system_id, worker_id, report_id))
            uow.commit()
    with database.connect() as connection:
        assert connection.execute(
            select(func.count()).select_from(OperationalReadinessReportRow).where(
                OperationalReadinessReportRow.report_id == report_id,
            ),
        ).scalar_one() == 0
        assert connection.execute(
            select(func.count()).select_from(ReadyGateDecisionRow).where(
                ReadyGateDecisionRow.report_id == report_id,
            ),
        ).scalar_one() == 0


def _assert_failed_probe_cannot_qualify_or_grant_ready(database, result) -> None:
    catalog = create_initial_profile_catalog()
    profile = catalog.operational_profiles[0]
    worker_id = result.worker_id
    qualification_profile = catalog.qualification(result.capability_id, "1")
    initial = _capability_record(
        next(item for item in profile.requirements
             if item.capability_id == result.capability_id),
        worker_id,
        status=CapabilityRecordStatus.OBSERVED,
    )
    results = tuple(
        result if probe_id == result.probe_id else ProbeResult(
            probe_result_id=uuid4(),
            probe_id=probe_id,
            capability_id=result.capability_id,
            worker_id=worker_id,
            provider_reference=result.provider_reference,
            started_at=NOW,
            completed_at=NOW + timedelta(seconds=1),
            outcome=ProbeOutcome.PASS,
            normalized_value="integration-pass",
            failure_code=None,
            evidence=(),
        )
        for probe_id in qualification_profile.required_probe_ids
    )
    decision = DeterministicQualificationPolicy().evaluate(
        qualification_profile, results, initial,
    )
    assert decision.status is CapabilityRecordStatus.DEGRADED
    records = tuple(
        _capability_record(
            requirement,
            worker_id,
            status=(
                decision.status if requirement.capability_id == result.capability_id
                else CapabilityRecordStatus.QUALIFIED
            ),
        )
        for requirement in profile.requirements
        if requirement.requirement is RequirementLevel.REQUIRED
    )
    facts = {
        (item.capability_id, item.provider_reference): CurrentQualificationFacts(
            profile_version="1",
            provider_fingerprint="fingerprint",
            dependency_fingerprint="dependency-fingerprint",
            worker_fingerprint="worker-fingerprint",
            explicit_requalification=False,
        )
        for item in records
    }
    check = next(
        item for item in capability_checks(
            profile, records, facts, INITIAL_READINESS_POLICY, NOW,
        ) if item.check_id == "required_capabilities"
    )
    assert check.failure_code is ReadinessFailureCode.REQUIRED_CAPABILITY_NOT_QUALIFIED
    _assert_failed_check_is_durably_denied(database, check)


@pytest.mark.postgres_integration
@pytest.mark.parametrize(
    ("failure", "expected_code"),
    (
        ("timeout", ProbeFailureCode.TIMEOUT),
        ("output_overflow", ProbeFailureCode.OUTPUT_LIMIT_EXCEEDED),
    ),
)
def test_bounded_probe_failure_cannot_qualify_or_grant_ready(
    isolated_postgres_database, failure, expected_code,
) -> None:
    class FailingExecutor:
        def run(self, **_kwargs):
            if failure == "timeout":
                raise subprocess.TimeoutExpired("private command", 1, output=b"private")
            raise ProbeOutputLimitExceeded("private output")

    catalog = create_initial_profile_catalog()
    result = SafeProbeRunner(
        executor=FailingExecutor(),
        clock=iter((NOW, NOW + timedelta(seconds=1))).__next__,
        uuid_factory=uuid4,
    ).run(
        catalog.probe("runtime.python.version"),
        ProviderHandle(
            worker_id=uuid4(),
            provider_reference="integration-provider",
            executable_path=Path(sys.executable).resolve(),
            provider_kind=ProviderKind.EXECUTABLE,
        ),
        (),
    )
    assert result.outcome is not ProbeOutcome.PASS
    assert result.failure_code is expected_code
    assert "private" not in repr(result)
    _assert_failed_probe_cannot_qualify_or_grant_ready(
        isolated_postgres_database, result,
    )


@pytest.mark.postgres_integration
@pytest.mark.parametrize(
    ("failure", "expected_code"),
    (
        ("permission", ProbeFailureCode.PERMISSION_DENIED),
        ("cleanup", ProbeFailureCode.PROBE_EXECUTION_FAILED),
    ),
)
def test_storage_permission_or_cleanup_failure_cannot_grant_ready(
    isolated_postgres_database, tmp_path, failure, expected_code,
) -> None:
    class FailingFilesystem(LocalStorageFilesystem):
        def write_new(self, path, payload):
            if failure == "permission":
                raise PermissionError("private state directory detail")
            return super().write_new(path, payload)

        def remove(self, path):
            if failure == "cleanup":
                raise OSError("private cleanup detail")
            return super().remove(path)

    probe = LocalStorageProbe(
        state_directory=tmp_path.resolve(),
        worker_id=uuid4(),
        provider_reference="integration-provider",
        filesystem=FailingFilesystem(),
        clock=iter((NOW, NOW + timedelta(seconds=1))).__next__,
        uuid_factory=uuid4,
    )
    try:
        result = probe.self_cleaning_write()
        assert result.outcome is ProbeOutcome.ERROR
        assert result.failure_code is expected_code
        assert "private" not in repr(result)
        _assert_failed_probe_cannot_qualify_or_grant_ready(
            isolated_postgres_database, result,
        )
    finally:
        for candidate in tmp_path.glob(".orchestrator-storage-probe-*.tmp"):
            candidate.unlink()


@pytest.mark.postgres_integration
def test_unconfirmed_postgresql_rollback_denies_ready_and_leaves_no_sentinel(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    opened = 0

    class UnconfirmedRollback:
        def __init__(self, connection):
            self._connection = connection

        def begin(self):
            return self._connection.begin()

        def execute(self, statement):
            return self._connection.execute(statement)

        def rollback(self):
            self._connection.rollback()
            raise RuntimeError("private rollback confirmation detail")

        def close(self):
            self._connection.close()

    def connection_factory():
        nonlocal opened
        opened += 1
        connection = database.connect()
        return UnconfirmedRollback(connection) if opened == 1 else connection

    probe = PostgreSQLIntegrityProbe(
        connection_factory,
        iter((NOW, NOW + timedelta(seconds=1))).__next__,
        uuid4,
    )
    result = probe.run(worker_id=uuid4(), provider_reference="integration-provider")
    assert opened == 2
    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    assert "private rollback confirmation detail" not in repr(result)

    class FixedResultProbe:
        def run(self, **_kwargs):
            return result

    check = persistence_integrity_check(
        FixedResultProbe(), result.worker_id, result.provider_reference, NOW,
    )
    assert check.failure_code is ReadinessFailureCode.PERSISTENCE_INTEGRITY_FAILED
    _assert_failed_check_is_durably_denied(database, check)
    with database.connect() as connection:
        assert connection.execute(
            select(func.count()).select_from(integrity_sentinels),
        ).scalar_one() == 0
