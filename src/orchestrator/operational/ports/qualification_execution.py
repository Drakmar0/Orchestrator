"""Ports for deterministic qualification probe execution."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from orchestrator.operational.contracts.providers import ProviderHandle
from orchestrator.operational.contracts.qualification import (
    ProbeDefinition,
    ProbeResult,
    QualificationRun,
)
from orchestrator.operational.probe_environment import EnvironmentEntry

__all__ = (
    "QualificationExecutionError",
    "QualificationProbeDispatcher",
    "ProbeExecutionContextProvider",
)


class QualificationExecutionError(RuntimeError):
    """Qualification execution cannot continue through the approved surface."""


class QualificationProbeDispatcher(Protocol):
    def run(
        self,
        *,
        run: QualificationRun,
        definition: ProbeDefinition,
    ) -> ProbeResult: ...


class ProbeExecutionContextProvider(Protocol):
    def require_provider(
        self,
        *,
        worker_id: UUID,
        provider_reference: str,
    ) -> ProviderHandle: ...

    def environment(
        self,
        *,
        worker_id: UUID,
        policy: str,
    ) -> tuple[EnvironmentEntry, ...]: ...
