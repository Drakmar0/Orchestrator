"""Task 22 Phase C fixed qualification probe dispatcher tests."""

from __future__ import annotations

import importlib
import inspect
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from uuid import UUID

import pytest

from orchestrator.operational.contracts.providers import ProviderHandle, ProviderKind
from orchestrator.operational.contracts.qualification import (
    ProbeDefinition,
    ProbeOutcome,
    ProbeResult,
    ProbeSafetyClass,
    ProbeType,
    QualificationRun,
    QualificationRunStatus,
)
from orchestrator.operational.probe_environment import EnvironmentEntry
from orchestrator.operational.profiles import create_initial_profile_catalog

WORKER_ID = UUID("00000000-0000-0000-0000-000000000401")
RUN_ID = UUID("00000000-0000-0000-0000-000000000402")
RESULT_ID = UUID("00000000-0000-0000-0000-000000000403")
NOW = datetime(2026, 9, 27, 10, 0, tzinfo=timezone.utc)
PROVIDER_REFERENCE = "provider://python/current"

SAFE_PROBE_IDS = (
    "runtime.python.presence",
    "runtime.python.version",
    "runtime.python.runtime_smoke",
    "vcs.git.presence",
    "vcs.git.version",
    "shell.powershell.presence",
    "shell.powershell.version",
    "runtime.node.presence",
    "runtime.node.version",
    "runtime.npm.presence",
    "runtime.npm.version",
    "editor.vscode.presence",
    "editor.vscode.version",
    "container.docker.presence",
    "container.docker.cli_version",
)


def dispatch_module() -> ModuleType:
    return importlib.import_module(
        "orchestrator.infrastructure.operational.qualification_dispatch",
    )


def run() -> QualificationRun:
    return QualificationRun(
        qualification_run_id=RUN_ID,
        capability_id="runtime.python",
        worker_id=WORKER_ID,
        provider_reference=PROVIDER_REFERENCE,
        profile_version="1",
        status=QualificationRunStatus.CLAIMED,
        started_at=NOW,
        completed_at=None,
        lease_expires_at=NOW + timedelta(seconds=120),
        probe_result_ids=(),
        failure_code=None,
        revision=1,
    )


def result(definition: ProbeDefinition, owned_run: QualificationRun) -> ProbeResult:
    return ProbeResult(
        probe_result_id=RESULT_ID,
        probe_id=definition.probe_id,
        capability_id=definition.capability_id,
        worker_id=owned_run.worker_id,
        provider_reference=owned_run.provider_reference,
        started_at=NOW,
        completed_at=NOW,
        outcome=ProbeOutcome.PASS,
        normalized_value="ok",
        failure_code=None,
        evidence=(),
    )


class SafeRunnerDouble:
    def __init__(self) -> None:
        self.calls: list[tuple[ProbeDefinition, ProviderHandle, tuple[EnvironmentEntry, ...]]] = []

    def run(
        self,
        definition: ProbeDefinition,
        provider: ProviderHandle,
        environment: tuple[EnvironmentEntry, ...],
    ) -> ProbeResult:
        self.calls.append((definition, provider, environment))
        return result(definition, run())


class ContextDouble:
    def __init__(self) -> None:
        self.provider = ProviderHandle(
            worker_id=WORKER_ID,
            provider_reference=PROVIDER_REFERENCE,
            executable_path=Path("C:/resolved/python.exe"),
            provider_kind=ProviderKind.EXECUTABLE,
        )
        self.environment_value = (EnvironmentEntry("PATH", "resolved-path"),)
        self.provider_calls: list[tuple[UUID, str]] = []
        self.environment_calls: list[tuple[UUID, str]] = []

    def require_provider(
        self,
        *,
        worker_id: UUID,
        provider_reference: str,
    ) -> ProviderHandle:
        self.provider_calls.append((worker_id, provider_reference))
        return self.provider

    def environment(
        self,
        *,
        worker_id: UUID,
        policy: str,
    ) -> tuple[EnvironmentEntry, ...]:
        self.environment_calls.append((worker_id, policy))
        return self.environment_value


class StorageDouble:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def resource_check(self) -> ProbeResult:
        self.calls.append("resource_check")
        definition = create_initial_profile_catalog().probe(
            "storage.local.resource_check",
        )
        return result(definition, run())

    def self_cleaning_write(self) -> ProbeResult:
        self.calls.append("self_cleaning_write")
        definition = create_initial_profile_catalog().probe(
            "storage.local.self_cleaning_write",
        )
        return result(definition, run())


class PostgreSQLDouble:
    def __init__(self) -> None:
        self.calls: list[tuple[UUID, str]] = []

    def run(self, *, worker_id: UUID, provider_reference: str) -> ProbeResult:
        self.calls.append((worker_id, provider_reference))
        definition = postgresql_definition()
        return result(definition, run())


def postgresql_definition() -> ProbeDefinition:
    return ProbeDefinition(
        probe_id="postgresql.integrity",
        capability_id="postgresql",
        probe_type=ProbeType.TRANSACTION_ROLLBACK_PROBE,
        safety_class=ProbeSafetyClass.TRANSACTION_ROLLBACK_PROBE,
        command_id=None,
        timeout_seconds=10,
        max_output_bytes=4096,
        working_directory_policy="NOT_APPLICABLE",
        environment_policy="NOT_APPLICABLE",
    )


def unknown_definition() -> ProbeDefinition:
    return ProbeDefinition(
        probe_id="unknown.probe",
        capability_id="runtime.python",
        probe_type=ProbeType.READ_ONLY_OPERATION,
        safety_class=ProbeSafetyClass.SAFE_READ_ONLY,
        command_id="unknown.probe",
        timeout_seconds=5,
        max_output_bytes=4096,
        working_directory_policy="NO_WORKDIR",
        environment_policy="SANITIZED_MINIMAL",
    )


def build_dispatcher() -> tuple[object, SafeRunnerDouble, ContextDouble, StorageDouble, PostgreSQLDouble]:
    safe = SafeRunnerDouble()
    context = ContextDouble()
    storage = StorageDouble()
    postgresql = PostgreSQLDouble()
    dispatcher = dispatch_module().FixedQualificationProbeDispatcher(
        safe_runner=safe,
        context_provider=context,
        storage_probe=storage,
        postgresql_probe=postgresql,
    )
    return dispatcher, safe, context, storage, postgresql


@pytest.mark.parametrize("probe_id", SAFE_PROBE_IDS)
def test_every_task17_probe_routes_only_through_safe_runner(probe_id: str) -> None:
    dispatcher, safe, context, storage, postgresql = build_dispatcher()
    definition = create_initial_profile_catalog().probe(probe_id)

    observed = dispatcher.run(run=run(), definition=definition)

    assert observed.probe_result_id == RESULT_ID
    assert safe.calls == [(definition, context.provider, context.environment_value)]
    assert context.provider_calls == [(WORKER_ID, PROVIDER_REFERENCE)]
    assert context.environment_calls == [(WORKER_ID, definition.environment_policy)]
    assert type(safe.calls[0][2]) is tuple
    assert storage.calls == []
    assert postgresql.calls == []


@pytest.mark.parametrize(
    ("probe_id", "method"),
    (
        ("storage.local.resource_check", "resource_check"),
        ("storage.local.self_cleaning_write", "self_cleaning_write"),
    ),
)
def test_storage_probes_route_only_to_their_fixed_methods(
    probe_id: str,
    method: str,
) -> None:
    dispatcher, safe, context, storage, postgresql = build_dispatcher()
    definition = create_initial_profile_catalog().probe(probe_id)

    observed = dispatcher.run(run=run(), definition=definition)

    assert observed.probe_result_id == RESULT_ID
    assert storage.calls == [method]
    assert safe.calls == []
    assert context.provider_calls == []
    assert context.environment_calls == []
    assert postgresql.calls == []


def test_postgresql_probe_receives_only_run_identity_context() -> None:
    dispatcher, safe, context, storage, postgresql = build_dispatcher()

    observed = dispatcher.run(run=run(), definition=postgresql_definition())

    assert observed.probe_result_id == RESULT_ID
    assert postgresql.calls == [(WORKER_ID, PROVIDER_REFERENCE)]
    assert safe.calls == []
    assert context.provider_calls == []
    assert context.environment_calls == []
    assert storage.calls == []


def test_provider_reference_is_lookup_identity_and_never_a_reconstructed_path() -> None:
    dispatcher, safe, context, _, _ = build_dispatcher()
    definition = create_initial_profile_catalog().probe("runtime.python.version")

    dispatcher.run(run=run(), definition=definition)

    assert context.provider_calls == [(WORKER_ID, "provider://python/current")]
    assert safe.calls[0][1].executable_path == Path("C:/resolved/python.exe")
    assert str(safe.calls[0][1].executable_path) not in PROVIDER_REFERENCE


def test_unknown_probe_fails_sanitized_without_any_fallback() -> None:
    dispatcher, safe, context, storage, postgresql = build_dispatcher()

    with pytest.raises(
        dispatch_module().QualificationExecutionError,
        match=r"^qualification probe is not supported: unknown\.probe$",
    ) as captured:
        dispatcher.run(run=run(), definition=unknown_definition())

    assert captured.value.__cause__ is None
    assert safe.calls == []
    assert context.provider_calls == []
    assert context.environment_calls == []
    assert storage.calls == []
    assert postgresql.calls == []


def test_dispatcher_has_no_dynamic_registration_or_environment_read() -> None:
    module = dispatch_module()
    source = inspect.getsource(module)
    assert "os.environ" not in source
    assert "register" not in source
    assert "dict[str, Callable" not in source
    assert not hasattr(module.FixedQualificationProbeDispatcher, "register")
