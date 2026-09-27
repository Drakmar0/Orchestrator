"""Task 22 Phase D qualification execution lifecycle."""

from __future__ import annotations

import importlib
import inspect
from datetime import datetime, timedelta, timezone
from types import ModuleType
from typing import Any
from uuid import UUID

import pytest

from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.qualification import (
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
    QualificationProfile,
    QualificationRun,
    QualificationRunStatus,
)
from orchestrator.operational.ports.persistence import (
    CapabilityKey,
    ClaimUnavailableError,
    OperationalPersistenceError,
)
from orchestrator.operational.profiles import create_initial_profile_catalog

WORKER_ID = UUID("00000000-0000-0000-0000-000000000501")
RUN_ID = UUID("00000000-0000-0000-0000-000000000502")
ASSESSMENT_ID = UUID("00000000-0000-0000-0000-000000000503")
CHECK_TIME = datetime(2026, 9, 27, 11, 0, tzinfo=timezone.utc)
FINAL_TIME = datetime(2026, 9, 27, 11, 1, tzinfo=timezone.utc)


def execution_module() -> ModuleType:
    return importlib.import_module("orchestrator.operational.qualification_execution")


def python_required_probe_ids() -> tuple[str, ...]:
    return create_initial_profile_catalog().qualification(
        "runtime.python",
        "1",
    ).required_probe_ids


def key_for(record: CapabilityRecord) -> CapabilityKey:
    return CapabilityKey(
        worker_id=record.worker_id,
        capability_id=record.capability_id,
        provider_reference=record.provider_reference,
    )


def pending_record(
    capability_id: str = "runtime.python",
    provider_reference: str = "provider://runtime.python/current",
) -> CapabilityRecord:
    return CapabilityRecord(
        capability_id=capability_id,
        worker_id=WORKER_ID,
        status=CapabilityRecordStatus.QUALIFICATION_PENDING,
        provider_reference=provider_reference,
        provider_fingerprint=f"fingerprint:{capability_id}",
        observed_at=CHECK_TIME - timedelta(hours=1),
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint="prior-dependency-fingerprint",
        worker_fingerprint="worker-fingerprint",
        evidence=(),
        failure_code=None,
        revision=7,
        provenance=(),
    )


def qualified_dependency(
    *,
    capability_id: str = "runtime.node",
    worker_id: UUID = WORKER_ID,
    valid_until: datetime = CHECK_TIME + timedelta(minutes=5),
    status: CapabilityRecordStatus = CapabilityRecordStatus.QUALIFIED,
) -> CapabilityRecord:
    return CapabilityRecord(
        capability_id=capability_id,
        worker_id=worker_id,
        status=status,
        provider_reference=f"provider://{capability_id}/current",
        provider_fingerprint=f"fingerprint:{capability_id}",
        observed_at=CHECK_TIME - timedelta(hours=1),
        qualified_at=(CHECK_TIME - timedelta(minutes=5)) if status is CapabilityRecordStatus.QUALIFIED else None,
        valid_until=valid_until if status is CapabilityRecordStatus.QUALIFIED else None,
        qualification_profile_version="1" if status is CapabilityRecordStatus.QUALIFIED else None,
        dependency_fingerprint=None,
        worker_fingerprint="worker-fingerprint",
        evidence=(),
        failure_code=(
            None
            if status is CapabilityRecordStatus.QUALIFIED
            else CapabilityFailureCode.QUALIFICATION_DEGRADED
        ),
        revision=4,
        provenance=(),
    )


def claimed_run(current: CapabilityRecord, profile_version: str = "1") -> QualificationRun:
    return QualificationRun(
        qualification_run_id=RUN_ID,
        capability_id=current.capability_id,
        worker_id=current.worker_id,
        provider_reference=current.provider_reference,
        profile_version=profile_version,
        status=QualificationRunStatus.CLAIMED,
        started_at=CHECK_TIME - timedelta(seconds=30),
        completed_at=None,
        lease_expires_at=FINAL_TIME + timedelta(minutes=1),
        probe_result_ids=(),
        failure_code=None,
        revision=1,
    )


def probe_result(
    probe_id: str,
    current: CapabilityRecord,
    index: int,
    *,
    outcome: ProbeOutcome = ProbeOutcome.PASS,
    failure_code: ProbeFailureCode | None = None,
) -> ProbeResult:
    return ProbeResult(
        probe_result_id=UUID(f"00000000-0000-0000-0000-{index:012d}"),
        probe_id=probe_id,
        capability_id=current.capability_id,
        worker_id=current.worker_id,
        provider_reference=current.provider_reference,
        started_at=CHECK_TIME,
        completed_at=CHECK_TIME,
        outcome=outcome,
        normalized_value="ok" if outcome is ProbeOutcome.PASS else None,
        failure_code=failure_code,
        evidence=(),
    )


class ClockDouble:
    def __init__(
        self,
        *values: datetime,
        factory: FakeUowFactory | None = None,
    ) -> None:
        self.values = list(values)
        self.factory = factory
        self.calls = 0
        self.open_unit_counts: list[int] = []

    def __call__(self) -> datetime:
        if self.factory is not None:
            self.open_unit_counts.append(self.factory.open_units)
        value = self.values[self.calls]
        self.calls += 1
        return value


class CatalogDouble:
    def __init__(self, profile: QualificationProfile | None = None) -> None:
        self.base = create_initial_profile_catalog()
        self.profile = profile
        self.qualification_calls: list[tuple[str, str]] = []

    def qualification(
        self,
        capability_id: str,
        profile_version: str,
    ) -> QualificationProfile:
        self.qualification_calls.append((capability_id, profile_version))
        if self.profile is not None:
            return self.profile
        return self.base.qualification(capability_id, profile_version)

    def probe(self, probe_id: str) -> Any:
        return self.base.probe(probe_id)


class AssessmentIdDouble:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> UUID:
        self.calls += 1
        return ASSESSMENT_ID


class DispatcherDouble:
    def __init__(
        self,
        factory: FakeUowFactory,
        current: CapabilityRecord,
        outcomes: dict[str, tuple[ProbeOutcome, ProbeFailureCode | None]] | None = None,
        raise_on: str | None = None,
        error: Exception | None = None,
    ) -> None:
        self._factory = factory
        self._current = current
        self._outcomes = outcomes or {}
        self._raise_on = raise_on
        self._error = error or RuntimeError("private dispatcher detail")
        self.calls: list[str] = []
        self.results: list[ProbeResult] = []

    def run(self, *, run: QualificationRun, definition: Any) -> ProbeResult:
        assert self._factory.open_units == 0
        self.calls.append(definition.probe_id)
        if definition.probe_id == self._raise_on:
            raise self._error
        outcome, failure_code = self._outcomes.get(
            definition.probe_id,
            (ProbeOutcome.PASS, None),
        )
        observed = probe_result(
            definition.probe_id,
            self._current,
            len(self.results) + 1,
            outcome=outcome,
            failure_code=failure_code,
        )
        self.results.append(observed)
        return observed


class QualificationRepositoryDouble:
    def __init__(self, factory: FakeUowFactory, unit: FakeUnitOfWork) -> None:
        self.factory = factory
        self.unit = unit

    def require(self, run_id: UUID) -> QualificationRun:
        self.unit.log.append("qualifications.require")
        assert run_id == RUN_ID
        return self.factory.initial_run

    def require_owned_live_run_for_update(
        self,
        run_id: UUID,
        now: datetime,
    ) -> QualificationRun:
        self.unit.log.append("qualifications.require_owned")
        self.factory.ownership_calls.append((run_id, now))
        if self.factory.ownership_error is not None:
            raise self.factory.ownership_error
        return self.factory.owned_run

    def add_results(self, results: tuple[ProbeResult, ...]) -> None:
        self.unit.log.append("qualifications.add_results")
        self.factory.persisted_results += results

    def add_assessment(self, assessment: CapabilityAssessment) -> None:
        self.unit.log.append("qualifications.add_assessment")
        self.factory.assessments.append(assessment)

    def complete(
        self,
        run: QualificationRun,
        results: tuple[ProbeResult, ...],
    ) -> QualificationRun:
        self.unit.log.append("qualifications.complete")
        self.factory.complete_calls.append((run, results))
        return run.model_copy(
            update={
                "probe_result_ids": tuple(item.probe_result_id for item in results),
                "revision": run.revision + 1,
            },
        )

    def fail(self, run: QualificationRun, completed_at: datetime) -> QualificationRun:
        self.unit.log.append("qualifications.fail")
        self.factory.fail_calls.append((run, completed_at))
        return run.model_copy(
            update={
                "status": QualificationRunStatus.FAILED,
                "completed_at": completed_at,
                "failure_code": CapabilityFailureCode.QUALIFICATION_FAILED,
                "revision": run.revision + 1,
            },
        )


class CapabilityRepositoryDouble:
    def __init__(self, factory: FakeUowFactory, unit: FakeUnitOfWork) -> None:
        self.factory = factory
        self.unit = unit

    def require(self, key: CapabilityKey) -> CapabilityRecord:
        self.unit.log.append("capabilities.require")
        assert key == key_for(self.factory.current)
        return self.factory.current

    def list_current(self, worker_id: UUID) -> tuple[CapabilityRecord, ...]:
        self.unit.log.append("capabilities.list_current")
        assert worker_id == WORKER_ID
        return self.factory.dependencies

    def require_for_update(self, key: CapabilityKey) -> CapabilityRecord:
        self.unit.log.append("capabilities.require_for_update")
        self.factory.capability_lock_calls.append(key)
        return self.factory.locked_current

    def put(
        self,
        record: CapabilityRecord,
        *,
        expected_revision: int,
    ) -> CapabilityRecord:
        self.unit.log.append("capabilities.put")
        self.factory.put_calls.append((record, expected_revision))
        return record


class UnusedRepository:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected repository access: {name}")


class FakeUnitOfWork:
    def __init__(self, factory: FakeUowFactory, index: int) -> None:
        self.factory = factory
        self.index = index
        self.log: list[str] = []
        self.capabilities = CapabilityRepositoryDouble(factory, self)
        self.qualifications = QualificationRepositoryDouble(factory, self)
        self.readiness = UnusedRepository()
        self.ready_gate = UnusedRepository()
        self.audit = UnusedRepository()

    def __enter__(self) -> FakeUnitOfWork:
        self.factory.open_units += 1
        self.log.append("enter")
        return self

    def __exit__(self, *_: object) -> None:
        self.log.append("exit")
        self.factory.open_units -= 1

    def commit(self) -> None:
        self.log.append("commit")
        self.factory.commits += 1

    def rollback(self) -> None:
        self.log.append("rollback")


class FakeUowFactory:
    def __init__(
        self,
        current: CapabilityRecord,
        *,
        dependencies: tuple[CapabilityRecord, ...] = (),
    ) -> None:
        self.current = current
        self.locked_current = current
        self.initial_run = claimed_run(current)
        self.owned_run = self.initial_run
        self.dependencies = dependencies
        self.units: list[FakeUnitOfWork] = []
        self.open_units = 0
        self.commits = 0
        self.ownership_error: Exception | None = None
        self.ownership_calls: list[tuple[UUID, datetime]] = []
        self.capability_lock_calls: list[CapabilityKey] = []
        self.persisted_results: tuple[ProbeResult, ...] = ()
        self.assessments: list[CapabilityAssessment] = []
        self.complete_calls: list[tuple[QualificationRun, tuple[ProbeResult, ...]]] = []
        self.fail_calls: list[tuple[QualificationRun, datetime]] = []
        self.put_calls: list[tuple[CapabilityRecord, int]] = []

    def __call__(self) -> FakeUnitOfWork:
        unit = FakeUnitOfWork(self, len(self.units))
        self.units.append(unit)
        return unit


def build(
    current: CapabilityRecord | None = None,
    *,
    catalog: Any | None = None,
    dependencies: tuple[CapabilityRecord, ...] = (),
    outcomes: dict[str, tuple[ProbeOutcome, ProbeFailureCode | None]] | None = None,
    raise_on: str | None = None,
    error: Exception | None = None,
) -> tuple[Any, FakeUowFactory, DispatcherDouble, ClockDouble, AssessmentIdDouble]:
    used_current = current or pending_record()
    factory = FakeUowFactory(used_current, dependencies=dependencies)
    dispatcher = DispatcherDouble(
        factory,
        used_current,
        outcomes=outcomes,
        raise_on=raise_on,
        error=error,
    )
    clock = ClockDouble(CHECK_TIME, FINAL_TIME, factory=factory)
    assessment_ids = AssessmentIdDouble()
    executor = execution_module().QualificationExecutor(
        factory,
        catalog or create_initial_profile_catalog(),
        dispatcher,
        clock,
        assessment_ids,
    )
    return executor, factory, dispatcher, clock, assessment_ids


def test_executor_constructor_and_public_surface_are_exact() -> None:
    executor_type = execution_module().QualificationExecutor
    assert tuple(inspect.signature(executor_type).parameters) == (
        "uow_factory",
        "catalog",
        "dispatcher",
        "utc_clock",
        "assessment_id_factory",
    )
    public = {
        name
        for name, value in inspect.getmembers(executor_type, inspect.isfunction)
        if not name.startswith("_")
    }
    assert public == {"execute"}
    assert tuple(inspect.signature(executor_type.execute).parameters) == (
        "self",
        "run_id",
    )


def test_normal_execution_closes_read_uow_runs_in_order_and_commits_once() -> None:
    executor, factory, dispatcher, clock, assessment_ids = build()

    assessment = executor.execute(RUN_ID)

    expected = list(python_required_probe_ids())
    assert dispatcher.calls == expected
    assert len(factory.units) == 2
    assert factory.units[0].log == [
        "enter",
        "qualifications.require",
        "capabilities.require",
        "capabilities.list_current",
        "exit",
    ]
    assert factory.units[1].log == [
        "enter",
        "qualifications.require_owned",
        "capabilities.require_for_update",
        "qualifications.add_results",
        "qualifications.add_assessment",
        "qualifications.complete",
        "capabilities.put",
        "commit",
        "exit",
    ]
    assert factory.commits == 1
    assert factory.complete_calls
    assert factory.fail_calls == []
    assert assessment.assessment_id == ASSESSMENT_ID
    assert assessment.resulting_status is CapabilityRecordStatus.QUALIFIED
    assert assessment.valid_until == FINAL_TIME + timedelta(seconds=86400)
    assert assessment.probe_result_ids == tuple(
        item.probe_result_id for item in dispatcher.results
    )
    assert clock.calls == 2
    assert clock.open_unit_counts == [0, 1]
    assert assessment_ids.calls == 1


def test_profile_selection_uses_the_durable_run_version() -> None:
    current = pending_record()
    durable_version = "durable-v9"
    base = create_initial_profile_catalog().qualification("runtime.python", "1")
    profile = base.model_copy(update={"profile_version": durable_version})
    catalog = CatalogDouble(profile)
    executor, factory, _, _, _ = build(current, catalog=catalog)
    factory.initial_run = claimed_run(current, durable_version)
    factory.owned_run = factory.initial_run

    assessment = executor.execute(RUN_ID)

    assert catalog.qualification_calls == [("runtime.python", durable_version)]
    assert assessment.profile_version == durable_version


def test_fresh_exact_same_worker_dependency_allows_probe_execution() -> None:
    current = pending_record("runtime.npm", "provider://runtime.npm/current")
    dependency = qualified_dependency()
    executor, factory, dispatcher, clock, _ = build(
        current,
        dependencies=(dependency,),
    )

    assessment = executor.execute(RUN_ID)

    assert dispatcher.calls
    assert assessment.resulting_status is CapabilityRecordStatus.QUALIFIED
    assert factory.fail_calls == []
    assert clock.calls == 2


def test_optional_probes_follow_the_profile_order_sequentially() -> None:
    base = create_initial_profile_catalog().qualification("runtime.python", "1")
    first, second, third = base.required_probe_ids
    profile = base.model_copy(
        update={
            "required_probe_ids": (first,),
            "optional_probe_ids": (second, third),
        },
    )
    executor, _, dispatcher, _, _ = build(catalog=CatalogDouble(profile))

    assessment = executor.execute(RUN_ID)

    assert dispatcher.calls == [first, second, third]
    assert assessment.resulting_status is CapabilityRecordStatus.QUALIFIED


@pytest.mark.parametrize(
    "dependency",
    (
        None,
        qualified_dependency(valid_until=CHECK_TIME),
        qualified_dependency(status=CapabilityRecordStatus.DEGRADED),
        qualified_dependency(
            worker_id=UUID("00000000-0000-0000-0000-000000000599"),
        ),
        qualified_dependency(capability_id="runtime.python"),
    ),
    ids=("missing", "stale", "unqualified", "wrong-worker", "wrong-id"),
)
def test_dependency_failure_runs_no_probe_and_completes_degraded(
    dependency: CapabilityRecord | None,
) -> None:
    current = pending_record("runtime.npm", "provider://runtime.npm/current")
    executor, factory, dispatcher, clock, _ = build(
        current,
        dependencies=() if dependency is None else (dependency,),
    )

    assessment = executor.execute(RUN_ID)

    assert dispatcher.calls == []
    assert factory.persisted_results == ()
    assert factory.fail_calls == []
    assert len(factory.complete_calls) == 1
    assert factory.complete_calls[0][1] == ()
    assert assessment.resulting_status is CapabilityRecordStatus.DEGRADED
    assert assessment.failure_code is CapabilityFailureCode.QUALIFICATION_DEGRADED
    assert assessment.valid_until is None
    updated, expected_revision = factory.put_calls[0]
    assert expected_revision == current.revision
    assert updated.status is CapabilityRecordStatus.DEGRADED
    assert updated.qualified_at is None
    assert updated.valid_until is None
    assert updated.qualification_profile_version is None
    assert updated.dependency_fingerprint is None
    assert clock.calls == 2


@pytest.mark.parametrize(
    ("outcome", "failure_code"),
    (
        (ProbeOutcome.FAIL, ProbeFailureCode.INVALID_OUTPUT),
        (ProbeOutcome.UNSUPPORTED, ProbeFailureCode.VERSION_UNAVAILABLE),
        (ProbeOutcome.TIMEOUT, ProbeFailureCode.TIMEOUT),
        (ProbeOutcome.ERROR, ProbeFailureCode.PROBE_EXECUTION_FAILED),
    ),
)
def test_first_required_non_pass_stops_later_required_and_completes_normally(
    outcome: ProbeOutcome,
    failure_code: ProbeFailureCode,
) -> None:
    first, failing, *_ = python_required_probe_ids()
    executor, factory, dispatcher, _, _ = build(
        outcomes={failing: (outcome, failure_code)},
    )

    assessment = executor.execute(RUN_ID)

    assert dispatcher.calls == [first, failing]
    assert factory.persisted_results == tuple(dispatcher.results)
    assert len(factory.complete_calls) == 1
    assert factory.fail_calls == []
    assert assessment.resulting_status is CapabilityRecordStatus.DEGRADED
    assert assessment.failure_code is CapabilityFailureCode.QUALIFICATION_DEGRADED


def test_internal_exception_preserves_partial_results_and_uses_fail() -> None:
    first, failing, *_ = python_required_probe_ids()
    executor, factory, dispatcher, clock, assessment_ids = build(
        raise_on=failing,
    )

    assessment = executor.execute(RUN_ID)

    assert dispatcher.calls == [first, failing]
    assert len(dispatcher.results) == 1
    assert factory.persisted_results == tuple(dispatcher.results)
    assert factory.complete_calls == []
    assert len(factory.fail_calls) == 1
    assert factory.fail_calls[0][1] == FINAL_TIME
    assert assessment.resulting_status is CapabilityRecordStatus.DEGRADED
    assert assessment.failure_code is CapabilityFailureCode.QUALIFICATION_FAILED
    assert len(factory.assessments) == 1
    assert factory.commits == 1
    assert clock.calls == 2
    assert assessment_ids.calls == 1


def test_typed_persistence_exception_propagates_without_failure_recovery() -> None:
    error = OperationalPersistenceError("typed persistence failure")
    _, failing, *_ = python_required_probe_ids()
    executor, factory, dispatcher, clock, assessment_ids = build(
        raise_on=failing,
        error=error,
    )

    with pytest.raises(OperationalPersistenceError) as captured:
        executor.execute(RUN_ID)

    assert captured.value is error
    assert len(dispatcher.results) == 1
    assert len(factory.units) == 1
    assert factory.persisted_results == ()
    assert factory.assessments == []
    assert factory.complete_calls == []
    assert factory.fail_calls == []
    assert factory.put_calls == []
    assert factory.commits == 0
    assert clock.calls == 1
    assert assessment_ids.calls == 0


def test_lost_claim_in_final_uow_persists_nothing_and_never_retries() -> None:
    executor, factory, dispatcher, clock, assessment_ids = build()
    error = ClaimUnavailableError("qualification claim unavailable")
    factory.ownership_error = error

    with pytest.raises(ClaimUnavailableError) as captured:
        executor.execute(RUN_ID)

    assert captured.value is error
    assert len(dispatcher.results) == 3
    assert factory.ownership_calls == [(RUN_ID, FINAL_TIME)]
    assert factory.capability_lock_calls == []
    assert factory.persisted_results == ()
    assert factory.assessments == []
    assert factory.complete_calls == []
    assert factory.fail_calls == []
    assert factory.put_calls == []
    assert factory.commits == 0
    assert clock.calls == 2
    assert assessment_ids.calls == 0


def test_final_revalidation_rejects_replaced_run_before_persistence() -> None:
    executor, factory, _, _, assessment_ids = build()
    factory.owned_run = factory.owned_run.model_copy(
        update={"profile_version": "different"},
    )

    with pytest.raises(
        execution_module().QualificationExecutionError,
        match="^qualification run changed during execution$",
    ):
        executor.execute(RUN_ID)

    assert factory.persisted_results == ()
    assert factory.assessments == []
    assert factory.complete_calls == []
    assert factory.fail_calls == []
    assert factory.put_calls == []
    assert factory.commits == 0
    assert assessment_ids.calls == 0


def test_probe_result_ids_remain_dispatcher_owned() -> None:
    executor, factory, dispatcher, _, assessment_ids = build()

    assessment = executor.execute(RUN_ID)

    owned_ids = tuple(item.probe_result_id for item in dispatcher.results)
    assert assessment.probe_result_ids == owned_ids
    assert tuple(item.probe_result_id for item in factory.persisted_results) == owned_ids
    assert assessment.assessment_id == ASSESSMENT_ID
    assert assessment_ids.calls == 1
    assert not hasattr(executor, "_probe_result_id_factory")
    assert not hasattr(executor, "_run_id_factory")
