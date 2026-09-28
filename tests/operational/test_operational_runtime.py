from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from orchestrator.operational.profiles import create_initial_profile_catalog
from orchestrator.operational.contracts.capabilities import CapabilityRecordStatus
from orchestrator.operational.readiness_policy import INITIAL_READINESS_POLICY

NOW = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000821")
WORKER_ID = UUID("00000000-0000-0000-0000-000000000822")
BOOT_ID = UUID("00000000-0000-0000-0000-000000000823")
REPORT_ID = UUID("00000000-0000-0000-0000-000000000824")


def runtime_module():
    return import_module("orchestrator.operational.runtime")


class Trace:
    def __init__(self):
        self.calls = []


class Reconciler:
    def __init__(self, trace):
        self.trace = trace

    def reconcile(self, boot_id):
        assert boot_id == BOOT_ID
        self.trace.calls.append("reconcile")


class Ingestor:
    def __init__(self, trace):
        self.trace = trace

    def ingest(self, snapshot, state_directory, existing):
        assert state_directory == Path("runtime")
        self.trace.calls.append("ingest")
        return existing


class Registry:
    def __init__(self, trace, records=()):
        self.trace = trace
        self.records = records

    def list_current(self, worker_id):
        assert worker_id == WORKER_ID
        return self.records

    def ingest(self, records):
        self.trace.calls.append("registry_ingest")
        return records


class Uow:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    class Readiness:
        def exists(self, report_id):
            return True

    readiness = Readiness()


def snapshot():
    return SimpleNamespace(
        system_identity=SimpleNamespace(identity_id=SYSTEM_ID),
        worker=SimpleNamespace(
            worker_id=WORKER_ID,
            system_identity_id=SYSTEM_ID,
            status="ACTIVE",
            identity=SimpleNamespace(identity_id=UUID("00000000-0000-0000-0000-000000000825")),
        ),
        security_context=object(),
        health=object(),
        environment=object(),
        hardware=object(),
        software=object(),
        runtimes=object(),
        resources=object(),
        capabilities=(),
        evidence=(),
        created_at=NOW,
    )


def test_operational_runtime_orders_reconcile_ingest_qualify_readiness_and_gate():
    trace = Trace()
    profile = create_initial_profile_catalog().operational_profiles[0]
    required = next(
        item for item in profile.requirements
        if item.requirement.value == "REQUIRED"
    )
    capability = SimpleNamespace(
        capability_id=required.capability_id,
        worker_id=WORKER_ID,
        provider_reference="provider-a",
        status=CapabilityRecordStatus.OBSERVED,
        revision=1,
        worker_fingerprint="worker-fingerprint",
        provider_fingerprint="provider-fingerprint",
        dependency_fingerprint="dependency-fingerprint",
    )

    class QualificationEngine:
        def start(self, *_args, **_kwargs):
            trace.calls.append("qualify_required")
            return SimpleNamespace(qualification_run_id=UUID(int=831))

    class QualificationExecutor:
        def execute(self, *_args, **_kwargs):
            return None

    class Verifier:
        def evaluate(self, context):
            assert context.system_identity_id == SYSTEM_ID
            trace.calls.append("verify_readiness")
            return SimpleNamespace(report_id=REPORT_ID, overall_status="READY_ELIGIBLE")

    class Gate:
        def evaluate(self, report, context):
            assert report.report_id == REPORT_ID
            assert context.system_identity_id == SYSTEM_ID
            trace.calls.append("ready_gate")

    runtime = runtime_module().OperationalRuntime(
        foundation_runtime=SimpleNamespace(state="INITIALIZING"),
        transition_reconciler=Reconciler(trace),
        capability_ingestor=Ingestor(trace),
        capability_registry=Registry(trace, (capability,)),
        qualification_engine=QualificationEngine(),
        qualification_executor=QualificationExecutor(),
        readiness_verifier=Verifier(),
        ready_gate=Gate(),
        uow_factory=Uow,
        profile_catalog=create_initial_profile_catalog(),
        profile=profile,
        policy=INITIAL_READINESS_POLICY,
        state_directory=Path("runtime"),
        config=None,
        boot_id=BOOT_ID,
        clock=lambda: NOW,
    )

    report = runtime.evaluate(snapshot())

    assert report.report_id == REPORT_ID
    assert trace.calls == [
        "reconcile",
        "ingest",
        "registry_ingest",
        "qualify_required",
        "verify_readiness",
        "ready_gate",
    ]


def test_database_unavailable_readiness_is_returned_without_calling_ready_gate():
    trace = Trace()

    class Verifier:
        def evaluate(self, _context):
            return SimpleNamespace(report_id=REPORT_ID, overall_status="BLOCKED")

    class Gate:
        def evaluate(self, *_args):
            trace.calls.append("ready_gate")

    class UowFactory:
        def __call__(self):
            uow = Uow()
            uow.readiness.exists = lambda _report_id: False
            return uow

    runtime = runtime_module().OperationalRuntime(
        foundation_runtime=SimpleNamespace(state="INITIALIZING"),
        transition_reconciler=Reconciler(trace),
        capability_ingestor=Ingestor(trace),
        capability_registry=Registry(trace),
        qualification_engine=SimpleNamespace(),
        qualification_executor=SimpleNamespace(),
        readiness_verifier=Verifier(),
        ready_gate=Gate(),
        uow_factory=UowFactory(),
        profile_catalog=create_initial_profile_catalog(),
        profile=create_initial_profile_catalog().operational_profiles[0],
        policy=INITIAL_READINESS_POLICY,
        state_directory=Path("runtime"),
        config=None,
        boot_id=BOOT_ID,
        clock=lambda: NOW,
    )

    runtime.evaluate(snapshot())

    assert "ready_gate" not in trace.calls


def test_reconciliation_failure_propagates_without_ingestion_or_state_change():
    trace = Trace()
    foundation = SimpleNamespace(state="INITIALIZING")

    class FailingReconciler:
        def reconcile(self, _boot_id):
            trace.calls.append("reconcile")
            raise RuntimeError("reconciliation failed")

    runtime = runtime_module().OperationalRuntime(
        foundation_runtime=foundation,
        transition_reconciler=FailingReconciler(),
        capability_ingestor=Ingestor(trace),
        capability_registry=Registry(trace),
        qualification_engine=SimpleNamespace(),
        qualification_executor=SimpleNamespace(),
        readiness_verifier=SimpleNamespace(),
        ready_gate=SimpleNamespace(),
        uow_factory=Uow,
        profile_catalog=create_initial_profile_catalog(),
        profile=create_initial_profile_catalog().operational_profiles[0],
        policy=INITIAL_READINESS_POLICY,
        state_directory=Path("runtime"),
        config=None,
        boot_id=BOOT_ID,
        clock=lambda: NOW,
    )

    try:
        runtime.evaluate(snapshot())
    except RuntimeError as error:
        assert str(error) == "reconciliation failed"
    else:
        raise AssertionError("reconciliation failure must propagate")

    assert trace.calls == ["reconcile"]
    assert foundation.state == "INITIALIZING"
