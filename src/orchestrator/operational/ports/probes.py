"""Operational probe runner port."""

from __future__ import annotations

from typing import Protocol

from orchestrator.operational.contracts.qualification import ProbeDefinition


class ProbeRunner(Protocol):
    """Approved probe execution port."""

    def run(
        self,
        definition: ProbeDefinition,
        provider: str,
        environment: tuple[str, ...],
    ) -> ProbeDefinition: ...


class ProbeExecutionError(RuntimeError):
    """Raised when a probe fails outside the defined outcome taxonomy."""
