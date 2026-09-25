"""Task 21 RED tests: qualification claim and start transaction.

The production module ``orchestrator.operational.qualification_engine`` does
not exist during the RED phase, so it is resolved lazily inside helpers. Every
test fails during execution on the missing start service rather than on a
collection import error.

The contract pinned here is the authoritative no-pre-lock correction: the
repository owns the parent capability row lock, so the engine reads the current
record through the non-locking ``require`` and never calls
``require_for_update`` before ``qualifications.claim``. The lease is exactly
120 seconds, the claim stores the catalog-selected profile version verbatim and
the whole start is one short unit of work with one commit.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import textwrap
from datetime import datetime, timedelta, timezone
from types import ModuleType
from typing import Any, Callable
from uuid import UUID

import pytest

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.contracts.qualification import (
    QualificationRun,
    QualificationRunStatus,
)
from orchestrator.operational.ports.persistence import (
    CapabilityKey,
    ClaimUnavailableError,
    OperationalPersistenceError,
    OptimisticConcurrencyError,
)
from orchestrator.operational.profiles import (
    ProfileCatalogLookupError,
    create_initial_profile_catalog,
)

ENGINE_MODULE = "orchestrator.operational.qualification_engine"

OBSERVED_AT = datetime(2026, 9, 25, 10, 0, tzinfo=timezone.utc)
QUALIFIED_AT = datetime(2026, 9, 25, 10, 30, tzinfo=timezone.utc)
VALID_UNTIL = datetime(2026, 9, 26, 10, 30, tzinfo=timezone.utc)
STARTED_AT = datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc)

WORKER_ID = UUID("00000000-0000-0000-0000-000000000301")
RUN_ID = UUID("00000000-0000-0000-0000-000000000302")
PREVIOUS_RUN_ID = UUID("00000000-0000-0000-0000-000000000303")

PROVIDER_REFERENCE = "C:/Python314/python.exe"
PROVIDER_FINGERPRINT = "provider-fingerprint-1"
WORKER_FINGERPRINT = "worker-fingerprint-1"
DEPENDENCY_FINGERPRINT = "dependency-fingerprint-1"

LEASE = timedelta(seconds=120)
LEASE_EXPIRES_AT = STARTED_AT + LEASE
PROFILE_VERSION = "1"
STALE_RECORD_PROFILE_VERSION = "7"

FORBIDDEN_SOURCE_TOKENS = (
    "subprocess",
    "sqlalchemy",
    "Session",
    "runner",
    "utcnow",
    "datetime.now",
    "uuid4",
    "renew",
    "heartbeat",
    "reclaim",
    "abandon",
)

FORBIDDEN_IMPORT_ROOTS = frozenset(
    {
        "asyncio",
        "logging",
        "os",
        "pathlib",
        "random",
        "secrets",
        "shutil",
        "socket",
        "sqlalchemy",
        "subprocess",
        "sys",
        "tempfile",
        "time",
        "urllib",
    },
)


def engine_module() -> ModuleType:
    """Resolve the future Task 21 module lazily; never at import time."""
    return importlib.import_module(ENGINE_MODULE)


def start_error() -> type:
    return engine_module().QualificationStartError


class ClockDouble:
    def __init__(self, value: datetime = STARTED_AT) -> None:
        self.value = value
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        return self.value


class RunIdDouble:
    def __init__(self, value: UUID = RUN_ID) -> None:
        self.value = value
        self.calls = 0

    def __call__(self) -> UUID:
        self.calls += 1
        return self.value


def python_key(provider_reference: str = PROVIDER_REFERENCE) -> CapabilityKey:
    return CapabilityKey(
        worker_id=WORKER_ID,
        capability_id="runtime.python",
        provider_reference=provider_reference,
    )


def evidence() -> tuple[EvidenceEntry, ...]:
    return (
        EvidenceEntry(
            source="runtime",
            key="python.version",
            normalized_value="3.14.6",
            output_digest=None,
            diagnostic_excerpt=None,
            observed_at=OBSERVED_AT,
            provenance=(
                ProvenanceEntry(key="source", value="orchestrator.ingestion"),
            ),
        ),
    )


def provenance() -> tuple[ProvenanceEntry, ...]:
    return (
        ProvenanceEntry(
            key="source",
            value="orchestrator.capability_ingestion",
        ),
    )


def qualified_record(
    *,
    profile_version: str | None = STALE_RECORD_PROFILE_VERSION,
    revision: int = 7,
) -> CapabilityRecord:
    return CapabilityRecord(
        capability_id="runtime.python",
        worker_id=WORKER_ID,
        status=CapabilityRecordStatus.QUALIFIED,
        provider_reference=PROVIDER_REFERENCE,
        provider_fingerprint=PROVIDER_FINGERPRINT,
        observed_at=OBSERVED_AT,
        qualified_at=QUALIFIED_AT,
        valid_until=VALID_UNTIL,
        qualification_profile_version=profile_version,
        dependency_fingerprint=DEPENDENCY_FINGERPRINT,
        worker_fingerprint=WORKER_FINGERPRINT,
        evidence=evidence(),
        failure_code=None,
        revision=revision,
        provenance=provenance(),
    )


def observed_record() -> CapabilityRecord:
    return CapabilityRecord(
        capability_id="runtime.python",
        worker_id=WORKER_ID,
        status=CapabilityRecordStatus.OBSERVED,
        provider_reference=PROVIDER_REFERENCE,
        provider_fingerprint=PROVIDER_FINGERPRINT,
        observed_at=OBSERVED_AT,
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=DEPENDENCY_FINGERPRINT,
        worker_fingerprint=WORKER_FINGERPRINT,
        evidence=evidence(),
        failure_code=None,
        revision=1,
        provenance=provenance(),
    )


def pending_record(*, revision: int = 8) -> CapabilityRecord:
    return qualified_record(revision=revision).model_copy(
        update={
            "status": CapabilityRecordStatus.QUALIFICATION_PENDING,
            "qualified_at": None,
            "valid_until": None,
            "qualification_profile_version": None,
            "failure_code": None,
        },
    )


def revoked_record() -> CapabilityRecord:
    return qualified_record().model_copy(
        update={
            "status": CapabilityRecordStatus.REVOKED,
            "qualified_at": None,
            "valid_until": None,
            "qualification_profile_version": None,
            "failure_code": CapabilityFailureCode.ELIGIBILITY_REVOKED,
        },
    )


class FakeCapabilityRepository:
    def __init__(self, factory: FakeUowFactory, log: list[object]) -> None:
        self._factory = factory
        self.log = log
        self.durable = factory.capability_durable
        self.pending: dict[CapabilityKey, CapabilityRecord] = {}
        self.require_calls: list[CapabilityKey] = []
        self.require_for_update_calls: list[CapabilityKey] = []
        self.put_calls: list[tuple[CapabilityRecord, int]] = []
        self.add_calls: list[CapabilityRecord] = []

    @staticmethod
    def key_of(record: CapabilityRecord) -> CapabilityKey:
        return CapabilityKey(
            worker_id=record.worker_id,
            capability_id=record.capability_id,
            provider_reference=record.provider_reference,
        )

    def get(self, key: CapabilityKey) -> CapabilityRecord | None:
        merged = {**self.durable, **self.pending}
        return merged.get(key)

    def require(self, key: CapabilityKey) -> CapabilityRecord:
        """Non-locking read: the engine must never pre-lock the parent row."""
        self.require_calls.append(key)
        self.log.append("capabilities.require")
        record = self.get(key)
        if record is None:
            raise OperationalPersistenceError("capability record not found")
        hook = self._factory.after_require
        if hook is not None:
            hook()
        return record

    def require_for_update(self, key: CapabilityKey) -> CapabilityRecord:
        self.require_for_update_calls.append(key)
        self.log.append("capabilities.require_for_update")
        record = self.get(key)
        if record is None:
            raise OperationalPersistenceError("capability record not found")
        return record

    def list_current(self, worker_id: UUID) -> tuple[CapabilityRecord, ...]:
        return ()

    def add(self, record: CapabilityRecord) -> CapabilityRecord:
        self.add_calls.append(record)
        self.log.append("capabilities.add")
        self.pending[self.key_of(record)] = record
        return record

    def put(
        self,
        record: CapabilityRecord,
        *,
        expected_revision: int,
    ) -> CapabilityRecord:
        self.put_calls.append((record, expected_revision))
        self.log.append("capabilities.put")
        if self._factory.put_error is not None:
            raise self._factory.put_error
        current = self.get(self.key_of(record))
        if current is None or current.revision != expected_revision:
            raise OptimisticConcurrencyError(
                "expected revision did not match durable current state",
            )
        stored = record.model_copy(update={"revision": expected_revision + 1})
        self.pending[self.key_of(record)] = stored
        return stored

    def add_assessment(self, assessment: object) -> None:
        raise AssertionError("start must not append a capability assessment")

    def promote(self) -> None:
        self.durable.update(self.pending)
        self.pending.clear()

    def discard(self) -> None:
        self.pending.clear()


class FakeQualificationRepository:
    def __init__(self, factory: FakeUowFactory, log: list[object]) -> None:
        self._factory = factory
        self.log = log
        self.active = factory.qualification_active
        self.pending: dict[UUID, QualificationRun] = {}
        self.claim_calls: list[tuple[Any, ...]] = []
        self.abandoned: list[QualificationRun] = []

    def claim(
        self,
        key: CapabilityKey,
        run_id: UUID,
        profile_version: str,
        started_at: datetime,
        lease_expires_at: datetime,
    ) -> QualificationRun:
        self.claim_calls.append(
            (key, run_id, profile_version, started_at, lease_expires_at),
        )
        self.log.append("qualifications.claim")
        if self._factory.claim_error is not None:
            raise self._factory.claim_error
        existing = self._live_run(key)
        if existing is not None and existing.lease_expires_at > started_at:
            raise ClaimUnavailableError("qualification claim unavailable")
        if existing is not None:
            self.abandoned.append(
                self._abandoned(existing, completed_at=started_at),
            )
            self.active.pop(existing.qualification_run_id, None)
        run = QualificationRun(
            qualification_run_id=run_id,
            capability_id=key.capability_id,
            worker_id=key.worker_id,
            provider_reference=key.provider_reference,
            profile_version=profile_version,
            status=QualificationRunStatus.CLAIMED,
            started_at=started_at,
            completed_at=None,
            lease_expires_at=lease_expires_at,
            probe_result_ids=(),
            failure_code=None,
            revision=1,
        )
        self.pending[run_id] = run
        return run

    def _live_run(self, key: CapabilityKey) -> QualificationRun | None:
        for run in self.active.values():
            if (
                run.capability_id == key.capability_id
                and run.worker_id == key.worker_id
                and run.provider_reference == key.provider_reference
            ):
                return run
        return None

    @staticmethod
    def _abandoned(
        run: QualificationRun,
        *,
        completed_at: datetime,
    ) -> QualificationRun:
        return QualificationRun(
            qualification_run_id=run.qualification_run_id,
            capability_id=run.capability_id,
            worker_id=run.worker_id,
            provider_reference=run.provider_reference,
            profile_version=run.profile_version,
            status=QualificationRunStatus.ABANDONED,
            started_at=run.started_at,
            completed_at=completed_at,
            lease_expires_at=run.lease_expires_at,
            probe_result_ids=run.probe_result_ids,
            failure_code=CapabilityFailureCode.QUALIFICATION_FAILED,
            revision=run.revision + 1,
        )

    def require_owned_live_run_for_update(
        self,
        *_: object,
    ) -> QualificationRun:
        raise AssertionError("start must not verify completion ownership")

    def add_results(self, *_: object) -> None:
        raise AssertionError("start must not persist probe results")

    def add_assessment(self, *_: object) -> None:
        raise AssertionError("start must not append an assessment")

    def complete(self, *_: object) -> QualificationRun:
        raise AssertionError("start must not complete a run")

    def promote(self) -> None:
        self.active.update(self.pending)
        self.pending.clear()

    def discard(self) -> None:
        self.pending.clear()


class UnusedRepositoryStub:
    """Any touch proves the engine left its approved repository surface."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(
            f"engine must not touch repository attribute {name!r}",
        )


class FakeUnitOfWork:
    def __init__(self, factory: FakeUowFactory) -> None:
        self._factory = factory
        self.log: list[object] = []
        self.commits = 0
        self.rollbacks = 0
        self.exited_with: list[type[BaseException] | None] = []
        self.capabilities = FakeCapabilityRepository(factory, self.log)
        self.qualifications = FakeQualificationRepository(factory, self.log)
        self.readiness = UnusedRepositoryStub()
        self.ready_gate = UnusedRepositoryStub()
        self.audit = UnusedRepositoryStub()

    def __enter__(self) -> FakeUnitOfWork:
        self.log.append("enter")
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        self.exited_with.append(exc_type)  # type: ignore[arg-type]
        if exc_type is not None:
            self.rollback()
        return False

    def commit(self) -> None:
        self.log.append("commit")
        if self._factory.commit_error is not None:
            raise self._factory.commit_error
        self.commits += 1
        self.capabilities.promote()
        self.qualifications.promote()

    def rollback(self) -> None:
        self.rollbacks += 1
        self.capabilities.discard()
        self.qualifications.discard()


class FakeUowFactory:
    def __init__(self) -> None:
        self.capability_durable: dict[CapabilityKey, CapabilityRecord] = {}
        self.qualification_active: dict[UUID, QualificationRun] = {}
        self.created: list[FakeUnitOfWork] = []
        self.claim_error: Exception | None = None
        self.put_error: Exception | None = None
        self.commit_error: Exception | None = None
        self.after_require: Callable[[], None] | None = None

    def __call__(self) -> FakeUnitOfWork:
        unit = FakeUnitOfWork(self)
        self.created.append(unit)
        return unit

    @property
    def commits(self) -> int:
        return sum(unit.commits for unit in self.created)

    @property
    def rollbacks(self) -> int:
        return sum(unit.rollbacks for unit in self.created)

    @property
    def require_calls(self) -> list[CapabilityKey]:
        return [
            key
            for unit in self.created
            for key in unit.capabilities.require_calls
        ]

    @property
    def require_for_update_calls(self) -> list[CapabilityKey]:
        return [
            key
            for unit in self.created
            for key in unit.capabilities.require_for_update_calls
        ]

    @property
    def put_calls(self) -> list[tuple[CapabilityRecord, int]]:
        return [
            call
            for unit in self.created
            for call in unit.capabilities.put_calls
        ]

    @property
    def claim_calls(self) -> list[tuple[Any, ...]]:
        return [
            call
            for unit in self.created
            for call in unit.qualifications.claim_calls
        ]

    @property
    def logs(self) -> list[object]:
        return [entry for unit in self.created for entry in unit.log]


def _seed(factory: FakeUowFactory, record: CapabilityRecord) -> None:
    factory.capability_durable[python_key()] = record


def _build(
    *,
    record: CapabilityRecord | None = None,
    clock: ClockDouble | None = None,
    run_ids: RunIdDouble | None = None,
) -> tuple[Any, FakeUowFactory, ClockDouble, RunIdDouble]:
    factory = FakeUowFactory()
    _seed(factory, record if record is not None else qualified_record())
    used_clock = clock if clock is not None else ClockDouble()
    used_ids = run_ids if run_ids is not None else RunIdDouble()
    engine = engine_module().QualificationEngine(
        factory,
        create_initial_profile_catalog(),
        used_clock,
        used_ids,
    )
    return engine, factory, used_clock, used_ids


def _live_run(*, lease_expires_at: datetime) -> QualificationRun:
    return QualificationRun(
        qualification_run_id=PREVIOUS_RUN_ID,
        capability_id="runtime.python",
        worker_id=WORKER_ID,
        provider_reference=PROVIDER_REFERENCE,
        profile_version=PROFILE_VERSION,
        status=QualificationRunStatus.CLAIMED,
        started_at=lease_expires_at - LEASE,
        completed_at=None,
        lease_expires_at=lease_expires_at,
        probe_result_ids=(),
        failure_code=None,
        revision=1,
    )


# --- successful start ------------------------------------------------------


def test_start_commits_claim_run_and_pending_before_any_probe() -> None:
    engine, factory, _, _ = _build()
    run = engine.start(python_key(), PROFILE_VERSION)
    assert run.status is QualificationRunStatus.CLAIMED
    assert factory.commits == 1
    stored = factory.capability_durable[python_key()]
    assert stored.status is CapabilityRecordStatus.QUALIFICATION_PENDING
    assert stored.revision == 8


def test_start_returns_the_claimed_run_identity() -> None:
    engine, _, _, _ = _build()
    run = engine.start(python_key(), PROFILE_VERSION)
    assert run.qualification_run_id == RUN_ID
    assert run.capability_id == "runtime.python"
    assert run.worker_id == WORKER_ID
    assert run.provider_reference == PROVIDER_REFERENCE
    assert run.status is QualificationRunStatus.CLAIMED
    assert run.completed_at is None
    assert run.failure_code is None
    assert run.revision == 1
    assert run.probe_result_ids == ()


def test_start_passes_the_exact_catalog_profile_version() -> None:
    engine, factory, _, _ = _build()
    run = engine.start(python_key(), PROFILE_VERSION)
    assert len(factory.claim_calls) == 1
    key, run_id, profile_version, started_at, lease = factory.claim_calls[0]
    assert key == python_key()
    assert run_id == RUN_ID
    assert profile_version == PROFILE_VERSION
    assert started_at == STARTED_AT
    assert lease == LEASE_EXPIRES_AT
    assert run.profile_version == PROFILE_VERSION


def test_start_uses_exactly_the_fixed_120_second_lease() -> None:
    engine, _, _, _ = _build()
    run = engine.start(python_key(), PROFILE_VERSION)
    assert run.started_at == STARTED_AT
    assert run.lease_expires_at == STARTED_AT + timedelta(seconds=120)
    assert run.lease_expires_at - run.started_at == LEASE


def test_start_consumes_the_clock_exactly_once() -> None:
    engine, _, clock, _ = _build()
    engine.start(python_key(), PROFILE_VERSION)
    assert clock.calls == 1


def test_start_consumes_exactly_one_run_identifier() -> None:
    engine, _, _, run_ids = _build()
    engine.start(python_key(), PROFILE_VERSION)
    assert run_ids.calls == 1


def test_start_uses_exactly_one_unit_of_work() -> None:
    engine, factory, _, _ = _build()
    engine.start(python_key(), PROFILE_VERSION)
    assert len(factory.created) == 1


def test_start_claims_once_and_puts_once_and_commits_once() -> None:
    engine, factory, _, _ = _build()
    engine.start(python_key(), PROFILE_VERSION)
    assert len(factory.claim_calls) == 1
    assert len(factory.put_calls) == 1
    assert factory.commits == 1
    assert factory.rollbacks == 0


def test_start_transitions_the_current_record_to_pending() -> None:
    engine, factory, _, _ = _build()
    engine.start(python_key(), PROFILE_VERSION)
    pending, expected_revision = factory.put_calls[0]
    assert pending.status is CapabilityRecordStatus.QUALIFICATION_PENDING
    assert expected_revision == 7
    assert pending.revision == 8
    assert factory.capability_durable[python_key()] == pending.model_copy(
        update={"revision": 8},
    )


def test_start_passes_the_exact_expected_revision() -> None:
    engine, factory, _, _ = _build(record=observed_record())
    engine.start(python_key(), PROFILE_VERSION)
    _, expected_revision = factory.put_calls[0]
    assert expected_revision == 1


def test_start_clears_every_qualification_metadata_field() -> None:
    engine, factory, _, _ = _build()
    current = qualified_record()
    assert current.qualified_at is not None
    assert current.qualification_profile_version is not None
    engine.start(python_key(), PROFILE_VERSION)
    pending, _ = factory.put_calls[0]
    assert pending.qualified_at is None
    assert pending.valid_until is None
    assert pending.qualification_profile_version is None
    assert pending.failure_code is None


def test_start_preserves_every_technical_and_current_fact() -> None:
    current = qualified_record()
    engine, factory, _, _ = _build(record=current)
    engine.start(python_key(), PROFILE_VERSION)
    pending, _ = factory.put_calls[0]
    assert pending.capability_id == current.capability_id
    assert pending.worker_id == current.worker_id
    assert pending.provider_reference == current.provider_reference
    assert pending.provider_fingerprint == current.provider_fingerprint
    assert pending.worker_fingerprint == current.worker_fingerprint
    assert pending.dependency_fingerprint == current.dependency_fingerprint
    assert pending.observed_at == current.observed_at
    assert pending.evidence == current.evidence
    assert pending.provenance == current.provenance


def test_start_never_infers_the_profile_version_from_the_record() -> None:
    engine, factory, _, _ = _build(record=qualified_record())
    engine.start(python_key(), PROFILE_VERSION)
    _, _, profile_version, _, _ = factory.claim_calls[0]
    assert profile_version == "1"
    assert profile_version != STALE_RECORD_PROFILE_VERSION


def test_start_never_pre_locks_the_parent_capability_row() -> None:
    engine, factory, _, _ = _build()
    engine.start(python_key(), PROFILE_VERSION)
    assert factory.require_for_update_calls == []
    assert "capabilities.require_for_update" not in factory.logs
    assert factory.require_calls == [python_key()]


def test_start_orders_read_claim_put_and_commit_in_one_transaction() -> None:
    engine, factory, _, _ = _build()
    engine.start(python_key(), PROFILE_VERSION)
    assert factory.logs == [
        "enter",
        "capabilities.require",
        "qualifications.claim",
        "capabilities.put",
        "commit",
    ]


def test_start_executes_no_probe_and_no_probe_result_identifier() -> None:
    engine, factory, _, run_ids = _build()
    run = engine.start(python_key(), PROFILE_VERSION)
    assert run_ids.calls == 1
    assert run.probe_result_ids == ()
    assert not hasattr(engine, "_runner")
    assert not hasattr(engine, "_probe_ids")


# --- claim conflicts -------------------------------------------------------


def test_live_claim_propagates_the_typed_claim_error() -> None:
    engine, factory, _, _ = _build()
    factory.qualification_active[PREVIOUS_RUN_ID] = _live_run(
        lease_expires_at=STARTED_AT + timedelta(seconds=1),
    )
    with pytest.raises(ClaimUnavailableError):
        engine.start(python_key(), PROFILE_VERSION)


def test_live_claim_failure_commits_nothing_and_state_is_unchanged() -> None:
    engine, factory, _, _ = _build()
    previous = _live_run(lease_expires_at=STARTED_AT + timedelta(seconds=1))
    factory.qualification_active[PREVIOUS_RUN_ID] = previous
    with pytest.raises(ClaimUnavailableError):
        engine.start(python_key(), PROFILE_VERSION)
    assert factory.commits == 0
    assert factory.put_calls == []
    assert factory.capability_durable[python_key()].status is (
        CapabilityRecordStatus.QUALIFIED
    )
    assert factory.qualification_active[PREVIOUS_RUN_ID] is previous
    assert factory.created[0].qualifications.abandoned == []


def test_expired_claim_is_replaced_by_the_repository() -> None:
    engine, factory, _, _ = _build()
    factory.qualification_active[PREVIOUS_RUN_ID] = _live_run(
        lease_expires_at=STARTED_AT - timedelta(seconds=1),
    )
    run = engine.start(python_key(), PROFILE_VERSION)
    assert run.qualification_run_id == RUN_ID
    assert run.status is QualificationRunStatus.CLAIMED
    abandoned = factory.created[0].qualifications.abandoned
    assert len(abandoned) == 1
    assert abandoned[0].status is QualificationRunStatus.ABANDONED
    assert abandoned[0].qualification_run_id == PREVIOUS_RUN_ID
    assert factory.commits == 1


def test_expired_claim_replacement_preserves_an_already_pending_capability() -> None:
    current = pending_record()
    engine, factory, _, _ = _build(record=current)
    previous = _live_run(
        lease_expires_at=STARTED_AT - timedelta(seconds=1),
    )
    factory.qualification_active[PREVIOUS_RUN_ID] = previous

    run = engine.start(python_key(), PROFILE_VERSION)

    assert run.qualification_run_id == RUN_ID
    assert run.status is QualificationRunStatus.CLAIMED
    abandoned = factory.created[0].qualifications.abandoned
    assert len(abandoned) == 1
    assert abandoned[0].qualification_run_id == PREVIOUS_RUN_ID
    assert abandoned[0].status is QualificationRunStatus.ABANDONED
    assert abandoned[0].completed_at == STARTED_AT
    assert factory.put_calls == []
    assert factory.capability_durable[python_key()] == current
    assert factory.capability_durable[python_key()].revision == current.revision
    assert factory.logs == [
        "enter",
        "capabilities.require",
        "qualifications.claim",
        "commit",
    ]
    assert factory.commits == 1


# --- short circuits --------------------------------------------------------


def test_revoked_record_short_circuits_before_any_side_effect() -> None:
    engine, factory, clock, run_ids = _build(record=revoked_record())
    with pytest.raises(start_error()) as excinfo:
        engine.start(python_key(), PROFILE_VERSION)
    assert str(excinfo.value) == (
        "qualification cannot start for a revoked capability"
    )
    assert clock.calls == 0
    assert run_ids.calls == 0
    assert factory.claim_calls == []
    assert factory.put_calls == []
    assert factory.commits == 0


def test_revoked_record_does_not_change_durable_state() -> None:
    engine, factory, _, _ = _build(record=revoked_record())
    with pytest.raises(start_error()):
        engine.start(python_key(), PROFILE_VERSION)
    assert factory.capability_durable[python_key()].status is (
        CapabilityRecordStatus.REVOKED
    )
    assert factory.qualification_active == {}


def test_unknown_profile_short_circuits_before_any_side_effect() -> None:
    engine, factory, clock, run_ids = _build()
    with pytest.raises(ProfileCatalogLookupError):
        engine.start(python_key(), "99")
    assert clock.calls == 0
    assert run_ids.calls == 0
    assert factory.created == []
    assert factory.commits == 0


def test_profile_of_another_capability_is_rejected() -> None:
    factory = FakeUowFactory()
    _seed(factory, qualified_record())
    clock = ClockDouble()
    run_ids = RunIdDouble()
    engine = engine_module().QualificationEngine(
        factory,
        _MismatchingCatalog(),
        clock,
        run_ids,
    )
    with pytest.raises(start_error()) as excinfo:
        engine.start(python_key(), PROFILE_VERSION)
    assert str(excinfo.value) == (
        "qualification profile does not match the capability key"
    )
    assert clock.calls == 0
    assert run_ids.calls == 0
    assert factory.claim_calls == []
    assert factory.put_calls == []
    assert factory.commits == 0


class _MismatchingCatalog:
    """A catalog view whose selected profile belongs to another capability."""

    def __init__(self) -> None:
        self._inner = create_initial_profile_catalog()

    def qualification(self, capability_id: str, version: str) -> Any:
        return self._inner.qualification("vcs.git", version)


# --- failure atomicity -----------------------------------------------------


def test_optimistic_concurrency_failure_rolls_back_the_new_claim() -> None:
    engine, factory, _, _ = _build()
    factory.put_error = OptimisticConcurrencyError(
        "expected revision did not match durable current state",
    )
    with pytest.raises(OptimisticConcurrencyError):
        engine.start(python_key(), PROFILE_VERSION)
    assert factory.commits == 0
    assert factory.rollbacks == 1
    assert factory.qualification_active == {}
    assert factory.capability_durable[python_key()].status is (
        CapabilityRecordStatus.QUALIFIED
    )


def test_concurrent_record_change_before_put_aborts_the_claim() -> None:
    factory = FakeUowFactory()
    _seed(factory, observed_record())
    moved = observed_record().model_copy(update={"revision": 2})
    factory.after_require = lambda: factory.capability_durable.__setitem__(
        python_key(),
        moved,
    )
    engine = engine_module().QualificationEngine(
        factory,
        create_initial_profile_catalog(),
        ClockDouble(),
        RunIdDouble(),
    )
    with pytest.raises(OptimisticConcurrencyError):
        engine.start(python_key(), PROFILE_VERSION)
    assert factory.commits == 0
    assert factory.qualification_active == {}
    assert factory.capability_durable[python_key()].revision == 2


def test_commit_failure_leaves_no_partial_claim_or_pending_state() -> None:
    engine, factory, _, _ = _build()
    factory.commit_error = OperationalPersistenceError("commit failed")
    with pytest.raises(OperationalPersistenceError):
        engine.start(python_key(), PROFILE_VERSION)
    assert factory.commits == 0
    assert factory.qualification_active == {}
    assert factory.capability_durable[python_key()].status is (
        CapabilityRecordStatus.QUALIFIED
    )


@pytest.mark.parametrize(
    "error",
    (
        ClaimUnavailableError("qualification claim unavailable"),
        OptimisticConcurrencyError("durable revision moved"),
        OperationalPersistenceError("qualification read failed"),
    ),
    ids=("claim", "optimistic", "persistence"),
)
def test_typed_repository_errors_propagate_unchanged(error: Exception) -> None:
    engine, factory, _, _ = _build()
    factory.claim_error = error
    with pytest.raises(type(error)) as excinfo:
        engine.start(python_key(), PROFILE_VERSION)
    assert excinfo.value is error
    assert not isinstance(excinfo.value, start_error())
    assert factory.commits == 0


def test_unit_of_work_context_propagates_failures_out() -> None:
    engine, factory, _, _ = _build()
    factory.put_error = OptimisticConcurrencyError("durable revision moved")
    with pytest.raises(OptimisticConcurrencyError):
        engine.start(python_key(), PROFILE_VERSION)
    exited = factory.created[0].exited_with
    assert exited == [OptimisticConcurrencyError]


def test_missing_current_record_keeps_the_persistence_error_typed() -> None:
    factory = FakeUowFactory()
    engine = engine_module().QualificationEngine(
        factory,
        create_initial_profile_catalog(),
        ClockDouble(),
        RunIdDouble(),
    )
    with pytest.raises(OperationalPersistenceError):
        engine.start(python_key(), PROFILE_VERSION)
    assert factory.commits == 0
    assert factory.claim_calls == []


def test_record_without_provider_fingerprint_fails_closed() -> None:
    factory = FakeUowFactory()
    _seed(
        factory,
        CapabilityRecord(
            capability_id="runtime.python",
            worker_id=WORKER_ID,
            status=CapabilityRecordStatus.UNAVAILABLE,
            provider_reference=PROVIDER_REFERENCE,
            provider_fingerprint=None,
            observed_at=OBSERVED_AT,
            qualified_at=None,
            valid_until=None,
            qualification_profile_version=None,
            dependency_fingerprint=None,
            worker_fingerprint=WORKER_FINGERPRINT,
            evidence=(),
            failure_code=CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
            revision=1,
            provenance=(),
        ),
    )
    engine = engine_module().QualificationEngine(
        factory,
        create_initial_profile_catalog(),
        ClockDouble(),
        RunIdDouble(),
    )
    with pytest.raises(Exception) as excinfo:
        engine.start(python_key(), PROFILE_VERSION)
    assert type(excinfo.value) is not start_error()
    assert factory.commits == 0
    assert factory.qualification_active == {}


# --- production boundary ---------------------------------------------------


def test_engine_accepts_only_the_four_phase_dependencies() -> None:
    engine_class = engine_module().QualificationEngine
    parameters = inspect.signature(engine_class).parameters
    names = tuple(parameters)
    assert len(names) == 4
    assert names == ("uow_factory", "catalog", "utc_clock", "run_id_factory")
    for name in names:
        assert "probe" not in name
        assert "runner" not in name
    evaluate = inspect.signature(engine_class.start)
    assert tuple(evaluate.parameters) == ("self", "key", "profile_version")


def test_engine_start_returns_the_qualification_run_annotation() -> None:
    hints = inspect.signature(
        engine_module().QualificationEngine.start,
    ).return_annotation
    assert hints == "QualificationRun"


def test_engine_module_imports_no_infrastructure_or_implicit_clock() -> None:
    source = textwrap.dedent(inspect.getsource(engine_module()))
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                imported.add(f".{node.module or ''}")
            elif node.module:
                imported.add(node.module)
    assert imported
    for name in imported:
        assert name.split(".")[0] not in FORBIDDEN_IMPORT_ROOTS, name
        assert not name.startswith("orchestrator.infrastructure"), name


def test_engine_source_has_no_execution_or_renewal_surface() -> None:
    source = textwrap.dedent(inspect.getsource(engine_module()))
    for token in FORBIDDEN_SOURCE_TOKENS:
        assert token not in source, token


def test_engine_commits_exactly_once_inside_the_unit_of_work() -> None:
    source = textwrap.dedent(inspect.getsource(engine_module()))
    with_index = source.index("with self._uow_factory()")
    commit_index = source.index("uow.commit()")
    assert source.count("uow.commit()") == 1
    assert source.count("self._uow_factory()") == 1
    assert with_index < commit_index
    assert source.count("def start(") == 1


def test_engine_defines_only_the_task_21_start_surface() -> None:
    module = engine_module()
    assert inspect.isclass(module.QualificationEngine)
    engine_class = module.QualificationEngine
    public = {
        name
        for name, _ in inspect.getmembers(engine_class, inspect.isfunction)
        if not name.startswith("_")
    }
    assert public == {"start"}
