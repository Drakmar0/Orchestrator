"""Availability and decision-audit boundaries for model routing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from orchestrator.model_fabric.contracts import ModelSelection
from orchestrator.model_fabric.routing_contracts import (
    CandidateAvailability,
    ModelRouteRecord,
)


class ModelAvailabilityPort(Protocol):
    def snapshot(
        self, selections: tuple[ModelSelection, ...]
    ) -> Mapping[ModelSelection, CandidateAvailability]: ...


class ModelRouteAuditPort(Protocol):
    def append(self, record: ModelRouteRecord) -> None: ...
