"""Real transaction contention tests for Task 12 PostgreSQL guarantees."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.contracts.system import SystemState
from orchestrator.infrastructure.operational.postgresql.models import (
    CapabilityRecordRow,
    QualificationRunRow,
    ReadinessClaimLockRow,
    ReadinessEvaluationRecordRow,
    ReadyTransitionRecordRow,
)
from orchestrator.infrastructure.operational.postgresql.uow import (
    SqlAlchemyOperationalUnitOfWorkFactory,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.contracts.qualification import (
    QualificationRunStatus,
)
from orchestrator.operational.contracts.readiness import (
    ReadinessEvaluationStatus,
)
from orchestrator.operational.ports.persistence import (
    CapabilityKey,
    ClaimUnavailableError,
    OptimisticConcurrencyError,
)


NOW = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)
PROFILE_VERSION = "task31-profile-v1"
PROFILE_ID = "orchestrator.local"
PROVENANCE = (ProvenanceEntry(key="source", value="task31.integration"),)
WORKER_ID = UUID("00000000-0000-0000-0000-000000003101")
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000003102")


def capability_record(
    *,
    worker_id: UUID = WORKER_ID,
    capability_id: str = "runtime.python",
    provider_reference: str = "python-task31",
) -> CapabilityRecord:
    return CapabilityRecord(
        capability_id=capability_id,
        worker_id=worker_id,
        status=CapabilityRecordStatus.OBSERVED,
        provider_reference=provider_reference,
        provider_fingerprint="sha256:" + "a" * 64,
        observed_at=NOW,
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=None,
        worker_fingerprint="sha256:" + "b" * 64,
        evidence=(
            EvidenceEntry(
                source="task31",
                key="presence",
                normalized_value=True,
                output_digest=None,
                diagnostic_excerpt=None,
                observed_at=NOW,
                provenance=PROVENANCE,
            ),
        ),
        failure_code=None,
        revision=1,
        provenance=PROVENANCE,
    )


@pytest.mark.postgres_integration
def test_concurrent_claims_with_no_existing_run_create_exactly_one_active_run(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    worker_id = uuid4()
    key = CapabilityKey(worker_id, "runtime.python", "python-task31")
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(database.engine, expire_on_commit=False),
    )
    with factory() as uow:
        uow.capabilities.add(capability_record(worker_id=worker_id))
        uow.commit()

    run_ids = (uuid4(), uuid4())
    barrier = Barrier(2)

    def claim(run_id: UUID) -> str:
        try:
            with factory() as uow:
                barrier.wait(timeout=10)
                uow.qualifications.claim(
                    key,
                    run_id,
                    PROFILE_VERSION,
                    NOW,
                    NOW + timedelta(minutes=2),
                )
                uow.commit()
            return "claimed"
        except ClaimUnavailableError:
            return "unavailable"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = tuple(executor.map(claim, run_ids))

    assert sorted(outcomes) == ["claimed", "unavailable"]
    with database.connect() as connection:
        active_count = connection.execute(
            select(func.count())
            .select_from(QualificationRunRow)
            .where(
                QualificationRunRow.worker_id == worker_id,
                QualificationRunRow.capability_id == "runtime.python",
                QualificationRunRow.provider_reference == "python-task31",
                QualificationRunRow.status.in_(
                    (QualificationRunStatus.CLAIMED, QualificationRunStatus.RUNNING),
                ),
            ),
        ).scalar_one()
    assert active_count == 1


@pytest.mark.postgres_integration
def test_concurrent_claims_replacing_expired_run_create_exactly_one_new_active_run(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    worker_id = uuid4()
    key = CapabilityKey(worker_id, "runtime.python", "python-task31")
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(database.engine, expire_on_commit=False),
    )
    with factory() as uow:
        uow.capabilities.add(capability_record(worker_id=worker_id))
        prior = uow.qualifications.claim(
            key,
            uuid4(),
            PROFILE_VERSION,
            NOW - timedelta(minutes=5),
            NOW - timedelta(seconds=1),
        )
        uow.commit()

    run_ids = (uuid4(), uuid4())
    barrier = Barrier(2)

    def replace(run_id: UUID) -> str:
        try:
            with factory() as uow:
                barrier.wait(timeout=10)
                uow.qualifications.claim(
                    key,
                    run_id,
                    PROFILE_VERSION,
                    NOW,
                    NOW + timedelta(minutes=2),
                )
                uow.commit()
            return "claimed"
        except ClaimUnavailableError:
            return "unavailable"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = tuple(executor.map(replace, run_ids))

    assert sorted(outcomes) == ["claimed", "unavailable"]
    with database.connect() as connection:
        prior_status = connection.execute(
            select(QualificationRunRow.status).where(
                QualificationRunRow.qualification_run_id == prior.qualification_run_id,
            ),
        ).scalar_one()
        active_count = connection.execute(
            select(func.count())
            .select_from(QualificationRunRow)
            .where(
                QualificationRunRow.worker_id == worker_id,
                QualificationRunRow.capability_id == "runtime.python",
                QualificationRunRow.provider_reference == "python-task31",
                QualificationRunRow.status.in_(
                    (QualificationRunStatus.CLAIMED, QualificationRunStatus.RUNNING),
                ),
            ),
        ).scalar_one()
    assert prior_status is QualificationRunStatus.ABANDONED
    assert active_count == 1


@pytest.mark.postgres_integration
def test_concurrent_first_readiness_claims_create_exactly_one_active_evaluation(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    system_id, worker_id = uuid4(), uuid4()
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(database.engine, expire_on_commit=False),
    )
    evaluation_ids = (uuid4(), uuid4())
    barrier = Barrier(2)

    def claim(evaluation_id: UUID) -> str:
        try:
            with factory() as uow:
                barrier.wait(timeout=10)
                uow.readiness.claim(
                    system_id,
                    worker_id,
                    evaluation_id,
                    PROFILE_ID,
                    PROFILE_VERSION,
                    NOW,
                    NOW + timedelta(minutes=2),
                )
                uow.commit()
            return "claimed"
        except ClaimUnavailableError:
            return "unavailable"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = tuple(executor.map(claim, evaluation_ids))

    assert sorted(outcomes) == ["claimed", "unavailable"]
    with database.connect() as connection:
        active_count = connection.execute(
            select(func.count())
            .select_from(ReadinessEvaluationRecordRow)
            .where(
                ReadinessEvaluationRecordRow.system_identity_id == system_id,
                ReadinessEvaluationRecordRow.worker_id == worker_id,
                ReadinessEvaluationRecordRow.status.in_(
                    (ReadinessEvaluationStatus.CLAIMED, ReadinessEvaluationStatus.RUNNING),
                ),
            ),
        ).scalar_one()
        lock_count = connection.execute(
            select(func.count())
            .select_from(ReadinessClaimLockRow)
            .where(
                ReadinessClaimLockRow.system_identity_id == system_id,
                ReadinessClaimLockRow.worker_id == worker_id,
            ),
        ).scalar_one()
    assert active_count == 1
    assert lock_count == 1


@pytest.mark.postgres_integration
def test_concurrent_readiness_claims_replace_expired_evaluation_exactly_once(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    system_id, worker_id = uuid4(), uuid4()
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(database.engine, expire_on_commit=False),
    )
    with factory() as uow:
        prior = uow.readiness.claim(
            system_id,
            worker_id,
            uuid4(),
            PROFILE_ID,
            PROFILE_VERSION,
            NOW - timedelta(minutes=5),
            NOW - timedelta(seconds=1),
        )
        uow.commit()

    evaluation_ids = (uuid4(), uuid4())
    barrier = Barrier(2)

    def replace(evaluation_id: UUID) -> str:
        try:
            with factory() as uow:
                barrier.wait(timeout=10)
                uow.readiness.claim(
                    system_id,
                    worker_id,
                    evaluation_id,
                    PROFILE_ID,
                    PROFILE_VERSION,
                    NOW,
                    NOW + timedelta(minutes=2),
                )
                uow.commit()
            return "claimed"
        except ClaimUnavailableError:
            return "unavailable"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = tuple(executor.map(replace, evaluation_ids))

    assert sorted(outcomes) == ["claimed", "unavailable"]
    with database.connect() as connection:
        prior_status = connection.execute(
            select(ReadinessEvaluationRecordRow.status).where(
                ReadinessEvaluationRecordRow.readiness_run_id == prior.readiness_run_id,
            ),
        ).scalar_one()
        active_count = connection.execute(
            select(func.count())
            .select_from(ReadinessEvaluationRecordRow)
            .where(
                ReadinessEvaluationRecordRow.system_identity_id == system_id,
                ReadinessEvaluationRecordRow.worker_id == worker_id,
                ReadinessEvaluationRecordRow.status.in_(
                    (ReadinessEvaluationStatus.CLAIMED, ReadinessEvaluationStatus.RUNNING),
                ),
            ),
        ).scalar_one()
    assert prior_status is ReadinessEvaluationStatus.ABANDONED
    assert active_count == 1


@pytest.mark.postgres_integration
def test_readiness_claims_for_different_keys_do_not_share_a_lock(
    isolated_postgres_database,
) -> None:
    database = isolated_postgres_database
    factory = SqlAlchemyOperationalUnitOfWorkFactory(
        sessionmaker(database.engine, expire_on_commit=False),
    )
    keys = ((SYSTEM_ID, WORKER_ID), (uuid4(), uuid4()))
    barrier = Barrier(2)

    def claim(pair: tuple[UUID, UUID]) -> UUID:
        system_id, worker_id = pair
        with factory() as uow:
            barrier.wait(timeout=10)
            claimed = uow.readiness.claim(
                system_id,
                worker_id,
                uuid4(),
                PROFILE_ID,
                PROFILE_VERSION,
                NOW,
                NOW + timedelta(minutes=2),
            )
            uow.commit()
            return claimed.readiness_run_id

    with ThreadPoolExecutor(max_workers=2) as executor:
        claimed_ids = tuple(executor.map(claim, keys))

    assert len(set(claimed_ids)) == 2
    with database.connect() as connection:
        lock_counts = tuple(
            connection.execute(
                select(func.count())
                .select_from(ReadinessClaimLockRow)
                .where(
                    ReadinessClaimLockRow.system_identity_id == system_id,
                    ReadinessClaimLockRow.worker_id == worker_id,
                ),
            ).scalar_one()
            for system_id, worker_id in keys
        )
    assert lock_counts == (1, 1)
