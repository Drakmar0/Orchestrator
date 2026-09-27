"""Transactional qualification execution with no lock across external work."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import EvidenceEntry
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
    OperationalPersistenceError,
    OperationalUnitOfWorkFactory,
)
from orchestrator.operational.ports.qualification_execution import (
    QualificationExecutionError,
    QualificationProbeDispatcher,
)
from orchestrator.operational.profiles import ProfileCatalog
from orchestrator.operational.qualification_policy import (
    DeterministicQualificationPolicy,
)

__all__ = ("QualificationExecutor",)

_RUN_CHANGED = "qualification run changed during execution"
_CAPABILITY_CHANGED = "qualification capability changed during execution"
_NON_PASS = frozenset(
    {
        ProbeOutcome.FAIL,
        ProbeOutcome.UNSUPPORTED,
        ProbeOutcome.TIMEOUT,
        ProbeOutcome.ERROR,
    },
)


@dataclass(frozen=True, slots=True)
class _Outcome:
    status: CapabilityRecordStatus
    failure_code: CapabilityFailureCode | None
    ttl_seconds: int | None


_DEPENDENCY_DEGRADED = _Outcome(
    CapabilityRecordStatus.DEGRADED,
    CapabilityFailureCode.QUALIFICATION_DEGRADED,
    None,
)
_INTERNAL_FAILURE = _Outcome(
    CapabilityRecordStatus.DEGRADED,
    CapabilityFailureCode.QUALIFICATION_FAILED,
    None,
)


def _key(run: QualificationRun) -> CapabilityKey:
    return CapabilityKey(
        worker_id=run.worker_id,
        capability_id=run.capability_id,
        provider_reference=run.provider_reference,
    )


def _same_run(observed: QualificationRun, expected: QualificationRun) -> bool:
    return (
        observed.qualification_run_id == expected.qualification_run_id
        and observed.capability_id == expected.capability_id
        and observed.worker_id == expected.worker_id
        and observed.provider_reference == expected.provider_reference
        and observed.profile_version == expected.profile_version
    )


def _same_capability(record: CapabilityRecord, run: QualificationRun) -> bool:
    return (
        record.capability_id == run.capability_id
        and record.worker_id == run.worker_id
        and record.provider_reference == run.provider_reference
    )


def _result_evidence(results: tuple[ProbeResult, ...]) -> tuple[EvidenceEntry, ...]:
    return tuple(entry for result in results for entry in result.evidence)


def _dependency_records_are_fresh(
    profile: QualificationProfile,
    records: tuple[CapabilityRecord, ...],
    checked_at: datetime,
    worker_id: UUID,
) -> bool:
    for capability_id in profile.dependency_requirements:
        dependency = next(
            (
                record
                for record in records
                if record.worker_id == worker_id
                and record.capability_id == capability_id
            ),
            None,
        )
        if (
            dependency is None
            or dependency.status is not CapabilityRecordStatus.QUALIFIED
            or dependency.valid_until is None
            or dependency.valid_until <= checked_at
        ):
            return False
    return True


def _first_non_pass_outcome(result: ProbeResult) -> _Outcome:
    if result.failure_code is ProbeFailureCode.EXECUTABLE_NOT_FOUND:
        return _Outcome(
            CapabilityRecordStatus.UNAVAILABLE,
            CapabilityFailureCode.QUALIFICATION_FAILED,
            None,
        )
    return _DEPENDENCY_DEGRADED


def _capability_after(
    current: CapabilityRecord,
    outcome: _Outcome,
    assessed_at: datetime,
    profile_version: str,
    results: tuple[ProbeResult, ...],
) -> CapabilityRecord:
    qualified = outcome.status is CapabilityRecordStatus.QUALIFIED
    valid_until = (
        assessed_at + timedelta(seconds=outcome.ttl_seconds)
        if qualified and outcome.ttl_seconds is not None
        else None
    )
    return current.model_copy(
        update={
            "status": outcome.status,
            "qualified_at": assessed_at if qualified else None,
            "valid_until": valid_until,
            "qualification_profile_version": profile_version if qualified else None,
            "dependency_fingerprint": (
                current.dependency_fingerprint if qualified else None
            ),
            "evidence": (*current.evidence, *_result_evidence(results)),
            "failure_code": outcome.failure_code,
            "revision": current.revision + 1,
        },
    )


def _assessment(
    assessment_id: UUID,
    run: QualificationRun,
    current: CapabilityRecord,
    updated: CapabilityRecord,
    assessed_at: datetime,
    results: tuple[ProbeResult, ...],
) -> CapabilityAssessment:
    return CapabilityAssessment(
        assessment_id=assessment_id,
        qualification_run_id=run.qualification_run_id,
        capability_id=run.capability_id,
        worker_id=run.worker_id,
        provider_reference=run.provider_reference,
        profile_version=run.profile_version,
        previous_status=current.status,
        resulting_status=updated.status,
        assessed_at=assessed_at,
        valid_until=updated.valid_until,
        probe_result_ids=tuple(result.probe_result_id for result in results),
        failure_code=updated.failure_code,
        evidence=_result_evidence(results),
        provenance=current.provenance,
    )


class QualificationExecutor:
    def __init__(
        self,
        uow_factory: OperationalUnitOfWorkFactory,
        catalog: ProfileCatalog,
        dispatcher: QualificationProbeDispatcher,
        utc_clock: Callable[[], datetime],
        assessment_id_factory: Callable[[], UUID],
    ) -> None:
        self._uow_factory = uow_factory
        self._catalog = catalog
        self._dispatcher = dispatcher
        self._utc_clock = utc_clock
        self._assessment_id_factory = assessment_id_factory
        self._policy = DeterministicQualificationPolicy()

    def execute(self, run_id: UUID) -> CapabilityAssessment:
        with self._uow_factory() as uow:
            run = uow.qualifications.require(run_id)
            profile = self._catalog.qualification(
                run.capability_id,
                run.profile_version,
            )
            current = uow.capabilities.require(_key(run))
            dependencies = uow.capabilities.list_current(run.worker_id)

        results: list[ProbeResult] = []
        try:
            dependency_check_time = self._utc_clock()
            if not _dependency_records_are_fresh(
                profile,
                dependencies,
                dependency_check_time,
                run.worker_id,
            ):
                outcome = _DEPENDENCY_DEGRADED
            else:
                outcome = self._execute_probes(run, profile, current, results)
        except OperationalPersistenceError:
            raise
        except Exception:
            return self._terminalize_internal_failure(
                run,
                tuple(results),
            )
        return self._terminalize_completed(run, tuple(results), outcome)

    def _execute_probes(
        self,
        run: QualificationRun,
        profile: QualificationProfile,
        current: CapabilityRecord,
        results: list[ProbeResult],
    ) -> _Outcome:
        for probe_id in profile.required_probe_ids:
            observed = self._dispatcher.run(
                run=run,
                definition=self._catalog.probe(probe_id),
            )
            results.append(observed)
            if observed.outcome in _NON_PASS:
                return _first_non_pass_outcome(observed)
        for probe_id in profile.optional_probe_ids:
            results.append(
                self._dispatcher.run(
                    run=run,
                    definition=self._catalog.probe(probe_id),
                ),
            )
        decision = self._policy.evaluate(profile, tuple(results), current)
        return _Outcome(
            decision.status,
            decision.failure_code,
            decision.ttl_seconds,
        )

    def _terminalize_completed(
        self,
        run: QualificationRun,
        results: tuple[ProbeResult, ...],
        outcome: _Outcome,
    ) -> CapabilityAssessment:
        with self._uow_factory() as uow:
            final_now = self._utc_clock()
            owned = uow.qualifications.require_owned_live_run_for_update(
                run.qualification_run_id,
                final_now,
            )
            locked = uow.capabilities.require_for_update(_key(run))
            self._revalidate(owned, run, locked)
            updated = _capability_after(
                locked,
                outcome,
                final_now,
                run.profile_version,
                results,
            )
            assessment = _assessment(
                self._assessment_id_factory(),
                run,
                locked,
                updated,
                final_now,
                results,
            )
            terminal = owned.model_copy(
                update={
                    "status": QualificationRunStatus.COMPLETED,
                    "completed_at": final_now,
                    "failure_code": None,
                },
            )
            uow.qualifications.add_results(results)
            uow.qualifications.add_assessment(assessment)
            uow.qualifications.complete(terminal, results)
            uow.capabilities.put(updated, expected_revision=locked.revision)
            uow.commit()
            return assessment

    def _terminalize_internal_failure(
        self,
        run: QualificationRun,
        results: tuple[ProbeResult, ...],
    ) -> CapabilityAssessment:
        with self._uow_factory() as uow:
            failure_now = self._utc_clock()
            owned = uow.qualifications.require_owned_live_run_for_update(
                run.qualification_run_id,
                failure_now,
            )
            locked = uow.capabilities.require_for_update(_key(run))
            self._revalidate(owned, run, locked)
            updated = _capability_after(
                locked,
                _INTERNAL_FAILURE,
                failure_now,
                run.profile_version,
                results,
            )
            assessment = _assessment(
                self._assessment_id_factory(),
                run,
                locked,
                updated,
                failure_now,
                results,
            )
            uow.qualifications.add_results(results)
            uow.qualifications.add_assessment(assessment)
            uow.qualifications.fail(owned, failure_now)
            uow.capabilities.put(updated, expected_revision=locked.revision)
            uow.commit()
            return assessment

    @staticmethod
    def _revalidate(
        owned: QualificationRun,
        expected: QualificationRun,
        current: CapabilityRecord,
    ) -> None:
        if not _same_run(owned, expected):
            raise QualificationExecutionError(_RUN_CHANGED) from None
        if not _same_capability(current, expected):
            raise QualificationExecutionError(_CAPABILITY_CHANGED) from None
