"""Operational probe execution port."""

from __future__ import annotations

from typing import Protocol

from orchestrator.operational.contracts.qualification import (
    ProbeDefinition,
    ProbeResult,
)


class ProbeRunner(Protocol):
    def run(
        self,
        definition: ProbeDefinition,
        provider: str,
        environment: tuple[str, ...],
    ) -> ProbeResult: ...
