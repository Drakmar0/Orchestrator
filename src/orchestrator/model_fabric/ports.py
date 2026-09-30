"""Inference and audit ports; no provider or transport types cross this boundary."""

from __future__ import annotations

from typing import Protocol

from orchestrator.model_fabric.contracts import (
    ModelInvocationRecord,
    ModelRequest,
    ModelResponse,
)


class ModelProviderPort(Protocol):
    def prepare(self) -> None: ...

    def generate(self, request: ModelRequest) -> ModelResponse: ...


class ModelAuditPort(Protocol):
    def append(self, record: ModelInvocationRecord) -> None: ...
