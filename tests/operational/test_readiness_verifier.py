import asyncio
from datetime import datetime, timedelta, timezone
from importlib import import_module
from uuid import UUID

import pytest

from orchestrator.config.models import OperationalConfig, PostgreSQLConfig, RuntimeConfig
from orchestrator.contracts.events import Event
from orchestrator.contracts.identity import IdentityType
from orchestrator.contracts.security import IdentitySnapshot, SecurityContext, TrustState
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import Worker, WorkerStatus, WorkerType
from orchestrator.infrastructure.events.bus import EventBus
from orchestrator.operational.contracts import SecretReference
from orchestrator.operational.contracts.capabilities import (
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.readiness import (
    FIXED_READINESS_CHECK_IDS,
    OperationalReadinessStatus,
    ReadinessCheckStatus,
    ReadinessEvaluationRecord,
    ReadinessEvaluationStatus,
    ReadinessFailureCode,
)
from orchestrator.operational.profiles import create_initial_profile_catalog
from orchestrator.operational.contracts.qualification import ProbeOutcome
from orchestrator.operational.qualification_freshness import CurrentQualificationFacts
from orchestrator.operational.readiness_policy import INITIAL_READINESS_POLICY

NOW = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000501")
WORKER_ID = UUID("00000000-0000-0000-0000-000000000502")
WORKER_IDENTITY_ID = UUID("00000000-0000-0000-0000-000000000503")
RUN_ID = UUID("00000000-0000-0000-0000-000000000504")
REPORT_ID = UUID("00000000-0000-0000-0000-000000000505")


def verifier_module():
    return import_module("orchestrator.operational.readiness_verifier")


def _snapshot(identity_id, identity_type):
    return IdentitySnapshot(
        identity_id=identity_id, identity_type=identity_type, name="local",
        owner="test", origin="test", trust_level=25, status="ACTIVE", provenance=(),
    )


def _worker():
    return Worker(
        worker_id=WORKER_ID, system_identity_id=SYSTEM_ID,
        identity=_snapshot(WORKER_IDENTITY_ID, IdentityType.WORKER),
        worker_type=WorkerType.LOCAL_MACHINE, status=WorkerStatus.ACTIVE,
        trust_state=TrustState.VERIFIED, health=HealthState.WARNING,
        fingerprint="worker-fingerprint", inventory_reference=None,
        resources_reference=None, capability_observations=(), observed_at=NOW,
        provenance=(),
    )


class _Connection:
    def __init__(self, trace):
        self.trace = trace

    def begin(self): self.trace.append("begin")
    def select_one(self):
        self.trace.append("select")
        return type("Result", (), {"scalar_one": lambda _self: 1})()
    def rollback(self): self.trace.append("rollback")
    def close(self): self.trace.append("close")


class _ConnectionProbe:
    def __init__(self, available=True):
        self.trace = []
        self.available = available

    def connect(self):
        self.trace.append("connect")
        if not self.available:
            raise RuntimeError("secret database DSN")
        return _Connection(self.trace)


class _SchemaReader:
    def current_revision(self): return ("0003_operational_healthcheck",)


class _IntegrityProbe:
    def run(self, **_kwargs):
        return type("Result", (), {"outcome": ProbeOutcome.PASS})()


class _ReadinessRepository:
    def __init__(self, trace, *, lose_ownership=False, claim_error=None):
        self.trace = trace
        self.lose_ownership = lose_ownership
        self.claim_error = claim_error
        self.report = None
        self.checks = None
        self.claim_record = None
        self.claim_args = None
        self.exists_args = []

    def claim(self, *args):
        self.trace.append("claim")
        self.claim_args = args
        if self.claim_error:
            raise self.claim_error
        self.claim_record = ReadinessEvaluationRecord(
            readiness_run_id=args[2], system_identity_id=args[0], worker_id=args[1],
            operational_profile_id=args[3], operational_profile_version=args[4],
            status=ReadinessEvaluationStatus.CLAIMED, started_at=args[5],
            completed_at=None, lease_expires_at=args[6], report_id=None,
            failure_code=None, revision=1,
        )
        return self.claim_record

    def require_owned_live_claim_for_update(self, evaluation_id, now):
        self.trace.append("require_owner")
        if self.lose_ownership:
            from orchestrator.operational.ports.persistence import ClaimUnavailableError
            raise ClaimUnavailableError("readiness claim unavailable")
        assert evaluation_id == self.claim_record.readiness_run_id
        assert now < self.claim_record.lease_expires_at
        return self.claim_record

    def add_report(self, report):
        self.trace.append("add_report")
        self.report = report

    def add_checks(self, report_id, checks):
        self.trace.append("add_checks")
        assert report_id == self.report.report_id
        self.checks = checks

    def complete(self, evaluation, report):
        self.trace.append("complete")
        assert evaluation.readiness_run_id == RUN_ID
        assert report.report_id == REPORT_ID
        return evaluation.model_copy(update={
            "status": ReadinessEvaluationStatus.COMPLETED,
            "completed_at": report.evaluation_completed_at,
            "report_id": report.report_id,
            "revision": evaluation.revision + 1,
        })

    def exists(self, report_id):
        self.exists_args.append(report_id)
        return self.report is not None and self.report.report_id == report_id


class _UnitOfWork:
    def __init__(self, trace, repository):
        self.trace = trace
        self.readiness = repository

    def __enter__(self):
        self.trace.append("uow_enter")
        return self

    def __exit__(self, *_args):
        self.trace.append("uow_exit")

    def commit(self): self.trace.append("commit")


class _UowFactory:
    def __init__(self, trace, repository):
        self.trace = trace
        self.repository = repository
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return _UnitOfWork(self.trace, self.repository)


class _Logger:
    def __init__(self): self.errors = []
    def error(self, message): self.errors.append(message)


def _context():
    catalog = create_initial_profile_catalog()
    profile = catalog.operational_profiles[0]
    config = RuntimeConfig(operational=OperationalConfig(postgresql=PostgreSQLConfig(
        target="postgresql://localhost/orchestrator",
        secret=SecretReference(provider="env", key="DB_SECRET"),
        required_revision="0003_operational_healthcheck",
    )))
    records = tuple(CapabilityRecord(
        capability_id=item.capability_id, worker_id=WORKER_ID,
        status=CapabilityRecordStatus.QUALIFIED, provider_reference="postgresql",
        provider_fingerprint="provider-fingerprint", observed_at=NOW,
        qualified_at=NOW - timedelta(seconds=30), valid_until=NOW + timedelta(minutes=3),
        qualification_profile_version=item.qualification_profile_version,
        dependency_fingerprint="dependency-fingerprint", worker_fingerprint="worker-fingerprint",
        evidence=(), failure_code=None, revision=1, provenance=(),
    ) for item in profile.requirements if item.requirement.value == "REQUIRED")
    facts = {
        (item.capability_id, item.provider_reference): CurrentQualificationFacts(
            profile_version=item.qualification_profile_version,
            provider_fingerprint="provider-fingerprint",
            dependency_fingerprint="dependency-fingerprint",
            worker_fingerprint="worker-fingerprint", explicit_requalification=False,
        ) for item in records
    }
    return verifier_module().ReadinessContext(
        system_identity_id=SYSTEM_ID, worker_id=WORKER_ID,
        identity=_snapshot(SYSTEM_ID, IdentityType.SYSTEM), identity_continuity_valid=True,
        security=SecurityContext(trust_state=TrustState.DEGRADED, identity_integrity=True, provenance=()),
        workers=(_worker(),), worker_identity_id=WORKER_IDENTITY_ID,
        worker_continuity_valid=True, config=config, profile_catalog=catalog,
        profile=profile, capability_records=records, qualification_facts=facts,
        provider_reference="postgresql",
    )


def _clock():
    moments = iter((NOW, NOW + timedelta(seconds=1), NOW + timedelta(seconds=2)))
    return lambda: next(moments)


def _ids():
    values = iter((RUN_ID, UUID("00000000-0000-0000-0000-000000000506"), REPORT_ID))
    return lambda: next(values)


def make_verifier(*, available=True, lose_ownership=False, claim_error=None, bus=None):
    trace = []
    repository = _ReadinessRepository(trace, lose_ownership=lose_ownership, claim_error=claim_error)
    uow_factory = _UowFactory(trace, repository)
    probe = _ConnectionProbe(available)
    logger = _Logger()
    active_bus = bus or EventBus()

    async def record_check(_event):
        assert "commit" in trace
        assert trace[-1] == "uow_exit"
        trace.append("checks_without_claim_transaction")

    asyncio.run(active_bus.subscribe("operational.readiness.checked", record_check))
    verifier = verifier_module().OperationalReadinessVerifier(
        uow_factory=uow_factory,
        connection_probe=probe,
        schema_reader=_SchemaReader(),
        integrity_probe=_IntegrityProbe(),
        event_bus=active_bus,
        clock=_clock(),
        uuid_factory=_ids(),
        logger=logger,
    )
    return verifier, repository, uow_factory, probe, trace, logger


def test_claim_is_committed_before_checks_and_report_persists_after() -> None:
    verifier, repository, _uow_factory, probe, trace, _logger = make_verifier()
    context = _context()
    report = verifier.evaluate(context)
    assert report.overall_status is OperationalReadinessStatus.READY_WITH_WARNINGS
    assert set(check.check_id for check in report.checks if check.check_id in FIXED_READINESS_CHECK_IDS) == set(FIXED_READINESS_CHECK_IDS)
    assert tuple(check.check_id for check in report.checks if check.check_id.startswith("optional_capability.")) == (
        "optional_capability.container.docker",
        "optional_capability.editor.vscode",
        "optional_capability.runtime.node",
        "optional_capability.runtime.npm",
    )
    assert repository.report is not None and repository.report.report_id == report.report_id
    assert repository.exists_args == [REPORT_ID]
    assert trace.index("commit") < trace.index("add_report") < trace.index("complete")
    assert trace.count("commit") == 2
    assert probe.trace == ["connect", "begin", "select", "rollback", "close"]
    assert repository.claim_args[6] == repository.claim_args[5] + timedelta(seconds=120)


def test_duplicate_active_claim_stops_before_checks_or_report_write() -> None:
    from orchestrator.operational.ports.persistence import ClaimUnavailableError
    verifier, repository, _uow_factory, _probe, trace, _logger = make_verifier(
        claim_error=ClaimUnavailableError("readiness claim unavailable"),
    )
    with pytest.raises(ClaimUnavailableError):
        verifier.evaluate(_context())
    assert "add_report" not in trace
    assert repository.report is None


def test_lost_claim_before_final_commit_does_not_persist_report() -> None:
    verifier, repository, _uow_factory, _probe, trace, _logger = make_verifier(lose_ownership=True)
    from orchestrator.operational.ports.persistence import ClaimUnavailableError
    with pytest.raises(ClaimUnavailableError):
        verifier.evaluate(_context())
    assert "add_report" not in trace
    assert repository.report is None


def test_unexpected_capability_check_failure_is_sanitized(monkeypatch) -> None:
    module = verifier_module()

    def fail(*_args, **_kwargs):
        raise RuntimeError("private provider details")

    monkeypatch.setattr(module, "capability_checks", fail)
    verifier, _repository, _uow_factory, _probe, _trace, _logger = make_verifier()
    report = verifier.evaluate(_context())
    checks = {check.check_id: check for check in report.checks}
    assert checks["required_capabilities"].failure_code is ReadinessFailureCode.CHECK_EXECUTION_FAILED
    assert checks["qualification_freshness"].failure_code is ReadinessFailureCode.CHECK_EXECUTION_FAILED
    assert all(checks[f"optional_capability.{item}"].status is ReadinessCheckStatus.WARNING
               for item in ("container.docker", "editor.vscode", "runtime.node", "runtime.npm"))
    assert "private provider details" not in repr(report)

