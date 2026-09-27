"""Fixed ownership dispatcher for approved qualification probes."""

from __future__ import annotations

from orchestrator.infrastructure.operational.postgresql.integrity_probe import (
    PostgreSQLIntegrityProbe,
)
from orchestrator.infrastructure.operational.probes import SafeProbeRunner
from orchestrator.infrastructure.operational.storage_probe import LocalStorageProbe
from orchestrator.operational.contracts.qualification import (
    ProbeDefinition,
    ProbeResult,
    QualificationRun,
)
from orchestrator.operational.ports.qualification_execution import (
    ProbeExecutionContextProvider,
    QualificationExecutionError,
)

__all__ = ("FixedQualificationProbeDispatcher",)

_SAFE_PROBE_IDS = frozenset(
    {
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
    },
)
_STORAGE_RESOURCE_CHECK = "storage.local.resource_check"
_STORAGE_SELF_CLEANING_WRITE = "storage.local.self_cleaning_write"
_POSTGRESQL_INTEGRITY = "postgresql.integrity"


class FixedQualificationProbeDispatcher:
    """Route each approved probe ID to its statically assigned owner."""

    def __init__(
        self,
        *,
        safe_runner: SafeProbeRunner,
        context_provider: ProbeExecutionContextProvider,
        storage_probe: LocalStorageProbe,
        postgresql_probe: PostgreSQLIntegrityProbe,
    ) -> None:
        self._safe_runner = safe_runner
        self._context_provider = context_provider
        self._storage_probe = storage_probe
        self._postgresql_probe = postgresql_probe

    def run(
        self,
        *,
        run: QualificationRun,
        definition: ProbeDefinition,
    ) -> ProbeResult:
        probe_id = definition.probe_id
        if probe_id in _SAFE_PROBE_IDS:
            provider = self._context_provider.require_provider(
                worker_id=run.worker_id,
                provider_reference=run.provider_reference,
            )
            environment = self._context_provider.environment(
                worker_id=run.worker_id,
                policy=definition.environment_policy,
            )
            return self._safe_runner.run(definition, provider, environment)
        if probe_id == _STORAGE_RESOURCE_CHECK:
            return self._storage_probe.resource_check()
        if probe_id == _STORAGE_SELF_CLEANING_WRITE:
            return self._storage_probe.self_cleaning_write()
        if probe_id == _POSTGRESQL_INTEGRITY:
            return self._postgresql_probe.run(
                worker_id=run.worker_id,
                provider_reference=run.provider_reference,
            )
        raise QualificationExecutionError(
            f"qualification probe is not supported: {probe_id}",
        ) from None
