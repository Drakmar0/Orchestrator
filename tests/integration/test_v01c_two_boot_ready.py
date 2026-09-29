"""Two fresh foundation boots must earn READY with fresh PostgreSQL reports."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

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

from orchestrator.config.models import OperationalConfig, PostgreSQLConfig, RuntimeConfig
from orchestrator.contracts.system import SystemState
from orchestrator.infrastructure.events.bus import EventBus
from orchestrator.infrastructure.operational.postgresql.integrity_probe import (
    PostgreSQLIntegrityProbe,
)
from orchestrator.infrastructure.operational.postgresql.models import (
    OperationalReadinessReportRow,
    ReadyTransitionRecordRow,
    integrity_sentinels,
)
from orchestrator.infrastructure.operational.postgresql.schema import (
    PostgreSQLSchemaRevisionReader,
)
from orchestrator.infrastructure.operational.postgresql.uow import (
    SqlAlchemyOperationalUnitOfWorkFactory,
)
from orchestrator.operational.contracts.common import RequirementLevel, SecretReference
from orchestrator.operational.contracts.capabilities import (
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    ReadinessCheckStatus,
)
from orchestrator.operational.profiles import create_initial_profile_catalog
from orchestrator.operational.qualification_freshness import CurrentQualificationFacts
from orchestrator.operational.readiness_policy import INITIAL_READINESS_POLICY
from orchestrator.operational.readiness_verifier import (
    OperationalReadinessVerifier,
    ReadinessContext,
)
from orchestrator.operational.ready_gate import ReadyGate, ReadyGateContext
from orchestrator.operational.ready_transition_reconciler import (
    ReadyTransitionReconciler,
)
from tests.integration.test_two_boot import (
    FakeClock,
    build_boot,
    make_id_factory,
    run_boot,
)


NOW = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)


def _event_bus(bus: EventBus) -> EventBus:

    async def receive(_event) -> None:
        return None

    for event_type in (
        "operational.readiness.checked", "ready_gate.evaluated",
        "ready_gate.granted", "runtime.ready",
    ):
        asyncio.run(bus.subscribe(event_type, receive))
    return bus


def _seed_required_qualifications(factory, profile, worker_id) -> None:
    with factory() as uow:
        for requirement in profile.requirements:
            if requirement.requirement is not RequirementLevel.REQUIRED:
                continue
            uow.capabilities.add(CapabilityRecord(
                capability_id=requirement.capability_id,
                worker_id=worker_id,
                status=CapabilityRecordStatus.QUALIFIED,
                provider_reference="integration-provider",
                provider_fingerprint="provider-fingerprint",
                observed_at=NOW,
                qualified_at=NOW,
                valid_until=NOW + timedelta(minutes=10),
                qualification_profile_version=requirement.qualification_profile_version,
                dependency_fingerprint="dependency-fingerprint",
                worker_fingerprint="worker-fingerprint",
                evidence=(), failure_code=None, revision=1, provenance=(),
            ))
        uow.commit()


class _SqlConnectionProbe:
    def __init__(self, engine) -> None:
        self._engine = engine

    def connect(self):
        return _SqlConnection(self._engine.connect())


class _SqlConnection:
    def __init__(self, connection) -> None:
        self._connection = connection

    def begin(self):
        return self._connection.begin()

    def select_one(self):
        return self._connection.exec_driver_sql("SELECT 1")

    def rollback(self) -> None:
        self._connection.rollback()

    def close(self) -> None:
        self._connection.close()


def _readiness_context(factory, snapshot, catalog, profile, state_directory):
    with factory() as uow:
        records = uow.capabilities.list_current(snapshot.worker.worker_id)
    facts = {
        (record.capability_id, record.provider_reference): CurrentQualificationFacts(
            profile_version=record.qualification_profile_version,
            provider_fingerprint=record.provider_fingerprint,
            dependency_fingerprint=record.dependency_fingerprint,
            worker_fingerprint=record.worker_fingerprint,
            explicit_requalification=False,
        )
        for record in records
    }
    config = RuntimeConfig(
        state_directory=state_directory,
        operational=OperationalConfig(postgresql=PostgreSQLConfig(
            target="postgresql+psycopg://localhost/orchestrator",
            secret=SecretReference(provider="environment", key="INTEGRATION_DB_SECRET"),
            required_revision="0003_v01c_operational_healthcheck",
        )),
    )
    return ReadinessContext(
        system_identity_id=snapshot.system_identity.identity_id,
        worker_id=snapshot.worker.worker_id,
        identity=snapshot.system_identity,
        identity_continuity_valid=True,
        security=snapshot.security_context,
        workers=(snapshot.worker,),
        worker_identity_id=snapshot.worker.identity.identity_id,
        worker_continuity_valid=True,
        config=config,
        profile_catalog=catalog,
        profile=profile,
        capability_records=records,
        qualification_facts=facts,
        provider_reference="integration-provider",
    )


@pytest.mark.postgres_integration
def test_two_boot_rechecks_and_reaches_ready_with_new_persisted_report(
    isolated_postgres_database, tmp_path,
) -> None:
    """Each real local bootstrap reuses identity, then gates fresh DB evidence."""
    database = isolated_postgres_database
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(
            database.engine,
            expire_on_commit=False,
        ),
    )
    system_id = worker_id = None
    catalog = create_initial_profile_catalog()
    profile = catalog.operational_profiles[0]
    report_ids = []
    boot_ids = []
    foundations = []
    snapshots = []

    for boot_number in range(2):
        boot_now = NOW + timedelta(seconds=boot_number * 10)
        event_id_factory, issued_ids = make_id_factory()
        harness = build_boot(tmp_path, FakeClock(boot_now), event_id_factory)
        local_events = []
        snapshot = run_boot(harness, local_events)
        assert snapshot is not None
        assert local_events
        assert harness.state is SystemState.INITIALIZING
        boot_id = issued_ids[0]
        boot_ids.append(boot_id)
        snapshots.append(snapshot)
        foundation = harness.foundation
        foundations.append(foundation)
        if boot_number == 0:
            system_id = snapshot.system_identity.identity_id
            worker_id = snapshot.worker.worker_id
            _seed_required_qualifications(factory, profile, worker_id)
        else:
            assert snapshot.system_identity.identity_id == system_id
            assert snapshot.worker.worker_id == worker_id
            reconciler = ReadyTransitionReconciler(
                uow_factory=factory,
                system_identity_id=system_id,
                worker_id=worker_id,
                clock=lambda: boot_now + timedelta(seconds=2),
                audit_id_factory=uuid4,
            )
            reconciler.reconcile(boot_id)

        bus = _event_bus(foundation.event_bus)
        verifier = OperationalReadinessVerifier(
            uow_factory=factory,
            connection_probe=_SqlConnectionProbe(database.engine),
            schema_reader=PostgreSQLSchemaRevisionReader(database.engine),
            integrity_probe=PostgreSQLIntegrityProbe(
                database.connect, lambda: boot_now, uuid4,
            ),
            event_bus=bus,
            clock=lambda: boot_now,
            uuid_factory=uuid4,
        )
        report = verifier.evaluate(_readiness_context(
            factory, snapshot, catalog, profile, tmp_path,
        ))
        assert all(
            check.status is ReadinessCheckStatus.PASS
            for check in report.checks
            if check.check_id in FIXED_READINESS_CHECK_IDS
        )
        report_ids.append(report.report_id)
        gate = ReadyGate(
            uow_factory=factory,
            event_bus=bus,
            clock=lambda: boot_now + timedelta(seconds=3),
            uuid_factory=uuid4,
        )
        decision = gate.evaluate(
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
        assert decision.report_id == report.report_id
        assert foundation.state is SystemState.READY

    assert foundations[0] is not foundations[1]
    assert foundations[0].state is foundations[1].state is SystemState.READY
    assert boot_ids[0] != boot_ids[1]
    assert snapshots[0].system_identity.identity_id == snapshots[1].system_identity.identity_id
    assert snapshots[0].worker.worker_id == snapshots[1].worker.worker_id
    assert report_ids[0] != report_ids[1]
    with database.connect() as connection:
        report_count = connection.execute(
            select(func.count()).select_from(OperationalReadinessReportRow).where(
                OperationalReadinessReportRow.system_identity_id == system_id,
                OperationalReadinessReportRow.worker_id == worker_id,
            ),
        ).scalar_one()
        transition_count = connection.execute(
            select(func.count()).select_from(ReadyTransitionRecordRow).where(
                ReadyTransitionRecordRow.report_id.in_(report_ids),
            ),
        ).scalar_one()
        transition_statuses = connection.execute(
            select(ReadyTransitionRecordRow.status).where(
                ReadyTransitionRecordRow.report_id.in_(report_ids),
            ),
        ).scalars().all()
    assert report_count == 2
    assert transition_count == 2
    assert transition_statuses == ["APPLIED", "APPLIED"]
    with database.connect() as connection:
        assert connection.execute(select(func.count()).select_from(
            integrity_sentinels,
        )).scalar_one() == 0
