"""Port for late resolution of secret references outside contracts and evidence."""

from typing import Protocol

from orchestrator.operational.contracts import SecretReference


class SecretResolutionError(RuntimeError):
    """Raised when a secret reference cannot be resolved safely."""


class SecretResolver(Protocol):
    def resolve(self, reference: SecretReference) -> str:
        raise NotImplementedError
