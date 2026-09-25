"""Contract tests for the V0.1-C operational ports.

Concrete repositories in this module are deliberately test-local.
"""

from __future__ import annotations

import ast
import inspect
from dataclasses import FrozenInstanceError, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import get_type_hints
from uuid import UUID

import pytest

from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityRecord,
    CapabilityFailureCode,
)
from orchestrator.operational.contracts.qualification import (
    ProbeDefinition,
    ProbeResult,
    QualificationRun,
    QualificationRunStatus,
)
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessReport,
    ReadinessCheck,
    ReadinessEvaluationRecord,
)
from orchestrator.operational.contracts.ready_gate import ReadyGateDecision, ReadyTransitionRecord
from orchestrator.operational.ports.persistence import (
    AppendOnlyConflictError,
    CapabilityKey,
    CapabilityRepository,
    ClaimUnavailableError,
    OperationalAuditRepository,
    OperationalPersistenceError,
    OperationalUnitOfWork,
    OperationalUnitOfWorkFactory,
    OptimisticConcurrencyError,
    QualificationRepository,
    ReadinessRepository,
    ReadyGateRepository,
)
from orchestrator.operational.ports.probes import ProbeRunner
from orchestrator.operational.ports.schema import SchemaRevisionReader
from orchestrator.operational.ports.secrets import SecretResolver


NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000101")
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000102")
RUN_ID = UUID("00000000-0000-0000-0000-000000000201")
EVALUATION_ID = UUID("00000000-0000-0000-0000-000000000202")
REPORT_ID = UUID("00000000-0000-0000-0000-000000000203")
CAPABILITY_ID = "runtime.python"
PROVIDER = "sha256:" + "a" * 64
PROFILE_VERSION = "qualification-profile-v2"
READINESS_PROFILE_ID = "x13-windows-local-v0.1-c"
READINESS_PROFILE_VERSION = "  operational-profile-v3  "


def make_record(revision: int = 1) -> CapabilityRecord:
    return CapabilityRecord.model_construct(
        worker_id=WORKER_ID,
        capability_id=CAPABILITY_ID,
        provider_reference=PROVIDER,
        revision=revision,
    )


def make_assessment() -> CapabilityAssessment:
    return CapabilityAssessment.model_construct(
        assessment_id=UUID("00000000-0000-0000-0000-000000000301"),
        qualification_run_id=RUN_ID,
    )


def make_result() -> ProbeResult:
    return ProbeResult.model_construct(
        probe_result_id=UUID("00000000-0000-0000-0000-000000000302"),
        probe_id="runtime.python.presence",
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER,
        started_at=NOW,
        completed_at=NOW,
        evidence=(),
    )


def make_run(lease: datetime, profile_version: str) -> QualificationRun:
    return QualificationRun(
        qualification_run_id=RUN_ID,
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER,
        profile_version=profile_version,
        status=QualificationRunStatus.CLAIMED,
        started_at=NOW,
        completed_at=None,
        lease_expires_at=lease,
        probe_result_ids=(),
        failure_code=None,
        revision=1,
    )


def make_evaluation(
    lease: datetime,
    operational_profile_id: str = READINESS_PROFILE_ID,
    operational_profile_version: str = READINESS_PROFILE_VERSION,
) -> ReadinessEvaluationRecord:
    return ReadinessEvaluationRecord.model_construct(
        readiness_run_id=EVALUATION_ID,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
        operational_profile_id=operational_profile_id,
        operational_profile_version=operational_profile_version,
        started_at=NOW,
        lease_expires_at=lease,
        revision=1,
    )


def make_report() -> OperationalReadinessReport:
    return OperationalReadinessReport.model_construct(
        report_id=REPORT_ID,
        system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID,
    )


class FakeCapabilityRepository:
    def __init__(self, records: tuple[CapabilityRecord, ...] = ()) -> None:
        self.records = records
        self.assessments: tuple[CapabilityAssessment, ...] = ()

    @staticmethod
    def key(record: CapabilityRecord) -> CapabilityKey:
        return CapabilityKey(record.worker_id, record.capability_id, record.provider_reference)

    def get(self, key: CapabilityKey) -> CapabilityRecord | None:
        return next((item for item in self.records if self.key(item) == key), None)

    def require(self, key: CapabilityKey) -> CapabilityRecord:
        item = self.get(key)
        if item is None:
            raise KeyError(key)
        return item

    def require_for_update(self, key: CapabilityKey) -> CapabilityRecord:
        return self.require(key)

    def list_current(self, worker_id: UUID) -> tuple[CapabilityRecord, ...]:
        return tuple(item for item in self.records if item.worker_id == worker_id)

    def add(self, record: CapabilityRecord) -> CapabilityRecord:
        if self.get(self.key(record)) is not None:
            raise AppendOnlyConflictError("capability already exists")
        self.records += (record,)
        return record

    def put(self, record: CapabilityRecord, *, expected_revision: int) -> CapabilityRecord:
        current = self.require(self.key(record))
        if current.revision != expected_revision:
            raise OptimisticConcurrencyError("capability revision mismatch")
        updated = record.model_copy(update={"revision": expected_revision + 1})
        key = self.key(record)
        self.records = tuple(updated if self.key(item) == key else item for item in self.records)
        return updated

    def add_assessment(self, assessment: CapabilityAssessment) -> None:
        if any(item.assessment_id == assessment.assessment_id and item != assessment for item in self.assessments):
            raise AppendOnlyConflictError("assessment content conflict")
        if assessment not in self.assessments:
            self.assessments += (assessment,)


class FakeQualificationRepository:
    def __init__(self) -> None:
        self.run: QualificationRun | None = None
        self.results: tuple[ProbeResult, ...] = ()
        self.assessments: tuple[CapabilityAssessment, ...] = ()

    def claim(
        self,
        key: CapabilityKey,
        run_id: UUID,
        profile_version: str,
        started_at: datetime,
        lease_expires_at: datetime,
    ) -> QualificationRun:
        del key, run_id, started_at
        if self.run is not None:
            raise ClaimUnavailableError("qualification already claimed")
        self.run = make_run(lease_expires_at, profile_version)
        return self.run

    def require(self, run_id: UUID) -> QualificationRun:
        if self.run is None or self.run.qualification_run_id != run_id:
            raise OperationalPersistenceError("qualification run not found")
        return self.run

    def require_owned_live_run_for_update(self, run_id: UUID, now: datetime) -> QualificationRun:
        if self.run is None or self.run.qualification_run_id != run_id or now >= self.run.lease_expires_at:
            raise ClaimUnavailableError("qualification claim unavailable")
        return self.run

    def fail(
        self,
        run: QualificationRun,
        completed_at: datetime,
    ) -> QualificationRun:
        if run.status not in {
            QualificationRunStatus.CLAIMED,
            QualificationRunStatus.RUNNING,
        }:
            raise OperationalPersistenceError(
                "qualification run cannot fail from terminal status",
            )
        self.run = run.model_copy(
            update={
                "status": QualificationRunStatus.FAILED,
                "completed_at": completed_at,
                "failure_code": CapabilityFailureCode.QUALIFICATION_FAILED,
                "revision": run.revision + 1,
            }
        )
        return self.run

    def add_results(self, results: tuple[ProbeResult, ...]) -> None:
        self.results += results

    def add_assessment(self, assessment: CapabilityAssessment) -> None:
        self.assessments += (assessment,)

    def complete(self, run: QualificationRun, results: tuple[ProbeResult, ...]) -> QualificationRun:
        self.run, self.results = run, results
        return run


class FakeReadinessRepository:
    def __init__(self) -> None:
        self.evaluation: ReadinessEvaluationRecord | None = None
        self.reports: tuple[OperationalReadinessReport, ...] = ()
        self.checks: tuple[tuple[UUID, tuple[ReadinessCheck, ...]], ...] = ()

    def claim(
        self,
        system_identity_id: UUID,
        worker_id: UUID,
        evaluation_id: UUID,
        operational_profile_id: str,
        operational_profile_version: str,
        started_at: datetime,
        lease_expires_at: datetime,
    ) -> ReadinessEvaluationRecord:
        del system_identity_id, worker_id, evaluation_id, started_at
        if self.evaluation is not None:
            raise ClaimUnavailableError("readiness already claimed")
        self.evaluation = make_evaluation(
            lease_expires_at,
            operational_profile_id,
            operational_profile_version,
        )
        return self.evaluation

    def require_owned_live_claim_for_update(self, evaluation_id: UUID, now: datetime) -> ReadinessEvaluationRecord:
        if self.evaluation is None or self.evaluation.readiness_run_id != evaluation_id or now >= self.evaluation.lease_expires_at:
            raise ClaimUnavailableError("readiness claim unavailable")
        return self.evaluation

    def add_report(self, report: OperationalReadinessReport) -> None:
        if any(item.report_id == report.report_id and item != report for item in self.reports):
            raise AppendOnlyConflictError("report content conflict")
        if report not in self.reports:
            self.reports += (report,)

    def add_checks(self, report_id: UUID, checks: tuple[ReadinessCheck, ...]) -> None:
        self.checks += ((report_id, checks),)

    def complete(self, evaluation: ReadinessEvaluationRecord, report: OperationalReadinessReport) -> ReadinessEvaluationRecord:
        self.evaluation = evaluation
        self.add_report(report)
        return evaluation

    def get(self, report_id: UUID) -> OperationalReadinessReport | None:
        return next((item for item in self.reports if item.report_id == report_id), None)

    def exists(self, report_id: UUID) -> bool:
        return self.get(report_id) is not None


class FakeReadyGateRepository:
    def __init__(self) -> None:
        self.decisions: tuple[ReadyGateDecision, ...] = ()
        self.transitions: tuple[ReadyTransitionRecord, ...] = ()

    def add_decision(self, decision: ReadyGateDecision) -> None:
        self.decisions += (decision,)

    def get_decision(self, decision_id: UUID) -> ReadyGateDecision | None:
        return next((item for item in self.decisions if item.decision_id == decision_id), None)

    def add_transition(self, record: ReadyTransitionRecord) -> ReadyTransitionRecord:
        self.transitions += (record,)
        return record

    def get_transition(self, transition_id: UUID) -> ReadyTransitionRecord | None:
        return next((item for item in self.transitions if item.transition_id == transition_id), None)

    def require(self, transition_id: UUID) -> ReadyTransitionRecord:
        item = self.get_transition(transition_id)
        if item is None:
            raise KeyError(transition_id)
        return item

    def list_pending(self, system_identity_id: UUID, worker_id: UUID) -> tuple[ReadyTransitionRecord, ...]:
        del system_identity_id, worker_id
        return self.transitions

    def put_transition(self, record: ReadyTransitionRecord, *, expected_revision: int) -> ReadyTransitionRecord:
        current = self.require(record.transition_id)
        if current.revision != expected_revision:
            raise OptimisticConcurrencyError("transition revision mismatch")
        updated = record.model_copy(update={"revision": expected_revision + 1})
        self.transitions = tuple(updated if item.transition_id == record.transition_id else item for item in self.transitions)
        return updated


class FakeOperationalAuditRepository:
    def __init__(self) -> None:
        self.records: tuple[OperationalAuditRecord, ...] = ()

    def append(self, record: OperationalAuditRecord) -> None:
        existing = self.get(record.audit_id)
        if existing is not None and existing != record:
            raise AppendOnlyConflictError("audit content conflict")
        if existing is None:
            self.records += (record,)

    def get(self, audit_id: UUID) -> OperationalAuditRecord | None:
        return next((item for item in self.records if item.audit_id == audit_id), None)

    def query(self, *, event_type: OperationalAuditEventType | None = None, code: OperationalAuditCode | None = None, system_identity_id: UUID | None = None, worker_id: UUID | None = None, correlation_id: UUID | None = None, capability_id: str | None = None) -> tuple[OperationalAuditRecord, ...]:
        filters = (("event_type", event_type), ("code", code), ("system_identity_id", system_identity_id), ("worker_id", worker_id), ("correlation_id", correlation_id), ("capability_id", capability_id))
        matches = (record for record in self.records if all(value is None or getattr(record, name) == value for name, value in filters))
        return tuple(sorted(matches, key=lambda record: (record.occurred_at, record.audit_id)))


class FakeOperationalUnitOfWork:
    def __init__(self, *, fail_commit: bool = False) -> None:
        self.capabilities = FakeCapabilityRepository()
        self.qualifications = FakeQualificationRepository()
        self.readiness = FakeReadinessRepository()
        self.ready_gate = FakeReadyGateRepository()
        self.audit = FakeOperationalAuditRepository()
        self.fail_commit, self.committed, self.rolled_back = fail_commit, False, False

    def __enter__(self) -> FakeOperationalUnitOfWork:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        del exc_val, exc_tb
        if exc_type is not None or not self.committed:
            self.rollback()

    def commit(self) -> None:
        if self.fail_commit:
            self.rollback()
            raise OperationalPersistenceError("commit failed")
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


class FakeOperationalUnitOfWorkFactory:
    def __call__(self) -> FakeOperationalUnitOfWork:
        return FakeOperationalUnitOfWork()


class FakeProbeRunner:
    def __init__(self, result: ProbeResult) -> None:
        self.result = result

    def run(self, definition: ProbeDefinition, provider: str, environment: tuple[str, ...]) -> ProbeResult:
        del definition, provider, environment
        return self.result


class FakeSchemaRevisionReader:
    def __init__(self, heads: tuple[str, ...] = ("0001_v01c_operational_core",)) -> None:
        self._heads = tuple(sorted(heads))

    def current_revision(self) -> tuple[str, ...]:
        return self._heads


def method_names(protocol: type) -> set[str]:
    return {name for name, value in protocol.__dict__.items() if callable(value) and not name.startswith("_")}


def test_capability_key_is_frozen_slotted_and_uses_exact_identity_fields() -> None:
    key = CapabilityKey(WORKER_ID, CAPABILITY_ID, PROVIDER)
    assert tuple(field.name for field in fields(CapabilityKey)) == ("worker_id", "capability_id", "provider_reference")
    assert key == CapabilityKey(WORKER_ID, CAPABILITY_ID, PROVIDER)
    assert key != CapabilityKey(WORKER_ID, "runtime.git", PROVIDER)
    assert not hasattr(key, "__dict__")
    with pytest.raises(FrozenInstanceError):
        key.capability_id = "runtime.git"


@pytest.mark.parametrize(("capability_id", "provider_reference", "message"), (("", PROVIDER, "capability_id"), (CAPABILITY_ID, "", "provider_reference")))
def test_capability_key_rejects_empty_identifiers(capability_id: str, provider_reference: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        CapabilityKey(WORKER_ID, capability_id, provider_reference)


def test_repository_protocols_expose_only_approved_methods() -> None:
    assert method_names(CapabilityRepository) == {"get", "require", "require_for_update", "list_current", "add", "put", "add_assessment"}
    assert method_names(QualificationRepository) == {
        "claim",
        "require",
        "require_owned_live_run_for_update",
        "fail",
        "add_results",
        "add_assessment",
        "complete",
    }
    assert method_names(ReadinessRepository) == {"claim", "require_owned_live_claim_for_update", "add_report", "add_checks", "complete", "get", "exists"}
    assert method_names(ReadyGateRepository) == {"add_decision", "get_decision", "add_transition", "get_transition", "require", "list_pending", "put_transition"}
    assert method_names(OperationalAuditRepository) == {"append", "get", "query"}


def test_readiness_claim_requires_explicit_operational_profile_identity() -> None:
    signature = inspect.signature(ReadinessRepository.claim)
    assert tuple(signature.parameters) == (
        "self",
        "system_identity_id",
        "worker_id",
        "evaluation_id",
        "operational_profile_id",
        "operational_profile_version",
        "started_at",
        "lease_expires_at",
    )
    assert get_type_hints(ReadinessRepository.claim) == {
        "system_identity_id": UUID,
        "worker_id": UUID,
        "evaluation_id": UUID,
        "operational_profile_id": str,
        "operational_profile_version": str,
        "started_at": datetime,
        "lease_expires_at": datetime,
        "return": ReadinessEvaluationRecord,
    }
    assert all(
        parameter.default is inspect.Parameter.empty
        for name, parameter in signature.parameters.items()
        if name != "self"
    )


def test_repository_protocol_signatures_use_existing_contracts() -> None:
    assert get_type_hints(QualificationRepository.add_results)["results"] == tuple[ProbeResult, ...]
    assert get_type_hints(QualificationRepository.complete)["run"] is QualificationRun
    qualification_claim = inspect.signature(QualificationRepository.claim).parameters
    assert tuple(qualification_claim) == (
        "self",
        "key",
        "run_id",
        "profile_version",
        "started_at",
        "lease_expires_at",
    )
    assert "now" not in qualification_claim
    qualification_hints = get_type_hints(QualificationRepository.claim)
    assert qualification_hints == {
        "key": CapabilityKey,
        "run_id": UUID,
        "profile_version": str,
        "started_at": datetime,
        "lease_expires_at": datetime,
        "return": QualificationRun,
    }
    assert qualification_claim["profile_version"].default is inspect.Parameter.empty
    assert qualification_claim["started_at"].default is inspect.Parameter.empty
    assert qualification_claim["lease_expires_at"].default is inspect.Parameter.empty
    qualification_live_check = inspect.signature(QualificationRepository.require_owned_live_run_for_update).parameters
    assert tuple(qualification_live_check) == ("self", "run_id", "now")

    readiness_claim = inspect.signature(ReadinessRepository.claim).parameters
    assert tuple(readiness_claim) == (
        "self", "system_identity_id", "worker_id", "evaluation_id",
        "operational_profile_id", "operational_profile_version",
        "started_at", "lease_expires_at",
    )
    assert "now" not in readiness_claim
    assert readiness_claim["started_at"].default is inspect.Parameter.empty
    assert readiness_claim["lease_expires_at"].default is inspect.Parameter.empty
    readiness_live_check = inspect.signature(ReadinessRepository.require_owned_live_claim_for_update).parameters
    assert tuple(readiness_live_check) == ("self", "evaluation_id", "now")

    add_report_hints = get_type_hints(ReadinessRepository.add_report)
    assert add_report_hints == {"report": OperationalReadinessReport, "return": type(None)}
    add_checks_hints = get_type_hints(ReadinessRepository.add_checks)
    assert add_checks_hints == {
        "report_id": UUID,
        "checks": tuple[ReadinessCheck, ...],
        "return": type(None),
    }
    assert get_type_hints(ReadinessRepository.add_checks)["checks"] == tuple[ReadinessCheck, ...]
    assert get_type_hints(ReadinessRepository.claim)["return"] is ReadinessEvaluationRecord
    assert get_type_hints(OperationalAuditRepository.query)["return"] == tuple[OperationalAuditRecord, ...]
    assert inspect.signature(CapabilityRepository.put).parameters["expected_revision"].kind is inspect.Parameter.KEYWORD_ONLY
    assert inspect.signature(ReadyGateRepository.put_transition).parameters["expected_revision"].kind is inspect.Parameter.KEYWORD_ONLY


def test_current_state_update_requires_expected_revision() -> None:
    original = make_record(3)
    repository = FakeCapabilityRepository((original,))
    updated = repository.put(original, expected_revision=3)
    assert updated.revision == 4
    with pytest.raises(OptimisticConcurrencyError):
        repository.put(updated, expected_revision=3)


def test_append_only_repository_accepts_first_append_and_rejects_conflict() -> None:
    repository = FakeOperationalAuditRepository()
    record = OperationalAuditRecord.model_construct(audit_id=UUID("00000000-0000-0000-0000-000000000401"), occurred_at=NOW)
    repository.append(record)
    repository.append(record)
    assert repository.records == (record,)
    with pytest.raises(AppendOnlyConflictError):
        repository.append(record.model_copy(update={"occurred_at": NOW + timedelta(seconds=1)}))


def test_qualification_claim_persists_service_supplied_120_second_lease() -> None:
    repository = FakeQualificationRepository()
    run = repository.claim(
        CapabilityKey(WORKER_ID, CAPABILITY_ID, PROVIDER),
        RUN_ID,
        PROFILE_VERSION,
        NOW,
        NOW + timedelta(seconds=120),
    )
    assert run.profile_version == PROFILE_VERSION
    assert run.revision == 1
    assert run.lease_expires_at - run.started_at == timedelta(seconds=120)
    assert repository.require_owned_live_run_for_update(RUN_ID, NOW) is run


def test_readiness_claim_persists_service_supplied_120_second_lease() -> None:
    repository = FakeReadinessRepository()
    evaluation = repository.claim(
        SYSTEM_ID, WORKER_ID, EVALUATION_ID,
        READINESS_PROFILE_ID, READINESS_PROFILE_VERSION,
        NOW, NOW + timedelta(seconds=120),
    )
    assert evaluation.operational_profile_id == READINESS_PROFILE_ID
    assert evaluation.operational_profile_version == READINESS_PROFILE_VERSION
    assert evaluation.lease_expires_at - evaluation.started_at == timedelta(seconds=120)
    assert repository.require_owned_live_claim_for_update(EVALUATION_ID, NOW) is evaluation


@pytest.mark.parametrize("protocol", (QualificationRepository, ReadinessRepository))
def test_claim_protocols_expose_no_renewal_or_reconciliation_api(protocol: type) -> None:
    assert not method_names(protocol) & {"renew", "extend", "heartbeat", "abandon_expired", "list_expired", "reconcile_expired"}


def test_repository_fakes_exercise_existing_domain_contracts() -> None:
    key = CapabilityKey(WORKER_ID, CAPABILITY_ID, PROVIDER)
    capabilities = FakeCapabilityRepository()
    record = capabilities.add(make_record())
    assert capabilities.get(key) is capabilities.require(key) is capabilities.require_for_update(key) is record
    assert capabilities.list_current(WORKER_ID) == (record,)
    capabilities.add_assessment(make_assessment())
    qualifications = FakeQualificationRepository()
    run = qualifications.claim(
        key, RUN_ID, PROFILE_VERSION, NOW, NOW + timedelta(seconds=120)
    )
    result = make_result()
    qualifications.add_results((result,))
    qualifications.add_assessment(make_assessment())
    assert qualifications.complete(run, (result,)) is run
    readiness = FakeReadinessRepository()
    evaluation = readiness.claim(
        SYSTEM_ID, WORKER_ID, EVALUATION_ID,
        READINESS_PROFILE_ID, READINESS_PROFILE_VERSION,
        NOW, NOW + timedelta(seconds=120),
    )
    report = make_report()
    readiness.add_report(report)
    readiness.add_checks(REPORT_ID, ())
    assert readiness.complete(evaluation, report) is evaluation
    assert readiness.get(REPORT_ID) is report and readiness.exists(REPORT_ID)


def test_uow_exposes_all_operational_repositories() -> None:
    uow = FakeOperationalUnitOfWork()
    assert all(hasattr(uow, name) for name in ("capabilities", "qualifications", "readiness", "ready_gate", "audit"))


def test_uow_exit_without_commit_rolls_back() -> None:
    uow = FakeOperationalUnitOfWork()
    with uow:
        pass
    assert uow.rolled_back and not uow.committed


def test_uow_exception_rolls_back() -> None:
    uow = FakeOperationalUnitOfWork()
    with pytest.raises(RuntimeError, match="boom"):
        with uow:
            raise RuntimeError("boom")
    assert uow.rolled_back


def test_uow_successful_commit_records_committed_state() -> None:
    uow = FakeOperationalUnitOfWork()
    with uow:
        uow.commit()
    assert uow.committed and not uow.rolled_back


def test_uow_failed_commit_rolls_back_and_raises_typed_error() -> None:
    uow = FakeOperationalUnitOfWork(fail_commit=True)
    with pytest.raises(OperationalPersistenceError, match="commit failed"):
        with uow:
            uow.commit()
    assert uow.rolled_back and not uow.committed


def test_uow_factory_returns_distinct_instances() -> None:
    factory = FakeOperationalUnitOfWorkFactory()
    assert factory() is not factory()


def test_probe_runner_returns_existing_probe_result_contract() -> None:
    result = make_result()
    runner = FakeProbeRunner(result)
    definition = ProbeDefinition.model_construct(probe_id="runtime.python.presence")
    assert runner.run(definition, "python", ("PATH",)) is result
    hints = get_type_hints(ProbeRunner.run)
    assert hints["definition"] is ProbeDefinition and hints["return"] is ProbeResult


def test_schema_revision_reader_contract_returns_tuple_of_heads() -> None:
    assert get_type_hints(SchemaRevisionReader.current_revision)["return"] == tuple[str, ...]


def test_schema_revision_reader_can_observe_zero_heads() -> None:
    assert FakeSchemaRevisionReader(()).current_revision() == ()


def test_schema_revision_reader_can_observe_one_head() -> None:
    assert FakeSchemaRevisionReader().current_revision() == ("0001_v01c_operational_core",)


def test_schema_revision_reader_observes_all_heads_in_canonical_order() -> None:
    observed = FakeSchemaRevisionReader(("0002_branch_b", "0001_branch_a")).current_revision()
    assert observed == ("0001_branch_a", "0002_branch_b")
    assert observed == tuple(sorted(observed))
    assert all(isinstance(head, str) for head in observed)


def test_schema_revision_reader_never_encodes_heads_as_delimited_string() -> None:
    observed = FakeSchemaRevisionReader(("0002_branch_b", "0001_branch_a")).current_revision()
    assert not isinstance(observed, str)
    assert observed != ("0001_branch_a,0002_branch_b",)


def test_secret_resolver_remains_explicitly_importable() -> None:
    assert SecretResolver.__module__ == "orchestrator.operational.ports.secrets"


def test_public_port_annotations_have_no_generic_payload_shortcuts() -> None:
    protocols = (CapabilityRepository, QualificationRepository, ReadinessRepository, ReadyGateRepository, OperationalAuditRepository, OperationalUnitOfWork, OperationalUnitOfWorkFactory, ProbeRunner, SchemaRevisionReader)
    for protocol in protocols:
        for value in protocol.__dict__.values():
            if callable(value):
                annotations = " ".join(str(item) for item in get_type_hints(value).values())
                assert all(token not in annotations for token in ("typing.Any", "<class 'object'>", "dict[", "list["))


def test_operational_domain_has_no_database_framework_imports() -> None:
    forbidden = ("sqlalchemy", "psycopg", "alembic")
    for path in Path("src/orchestrator/operational").rglob("*.py"):
        imported: list[str] = []
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
        assert not any(name == item or name.startswith(item + ".") for name in imported for item in forbidden), path


def test_production_ports_contain_no_fake_classes() -> None:
    for path in Path("src/orchestrator/operational/ports").glob("*.py"):
        classes = [node.name for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(node, ast.ClassDef)]
        assert not [name for name in classes if name.startswith("Fake")], path


def test_ports_package_init_is_only_a_package_marker() -> None:
    tree = ast.parse(Path("src/orchestrator/operational/ports/__init__.py").read_text(encoding="utf-8"))
    non_docstrings = [node for node in tree.body if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str))]
    assert non_docstrings == []


def test_persistence_error_taxonomy_is_exact() -> None:
    assert set(OperationalPersistenceError.__subclasses__()) == {OptimisticConcurrencyError, ClaimUnavailableError, AppendOnlyConflictError}
    assert OperationalPersistenceError.__bases__ == (RuntimeError,)



def test_qualification_lifecycle_extension_signatures_are_exact() -> None:
    require_signature = inspect.signature(QualificationRepository.require)
    assert tuple(require_signature.parameters) == ("self", "run_id")
    assert get_type_hints(QualificationRepository.require) == {
        "run_id": UUID,
        "return": QualificationRun,
    }

    fail_signature = inspect.signature(QualificationRepository.fail)
    assert tuple(fail_signature.parameters) == ("self", "run", "completed_at")
    assert get_type_hints(QualificationRepository.fail) == {
        "run": QualificationRun,
        "completed_at": datetime,
        "return": QualificationRun,
    }


def test_qualification_repository_exposes_no_general_lifecycle_mutator() -> None:
    assert not method_names(QualificationRepository) & {
        "start_execution",
        "mark_running",
        "abandon",
        "renew",
        "heartbeat",
        "reclaim",
        "update_status",
    }
