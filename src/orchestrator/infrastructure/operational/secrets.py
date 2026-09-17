"""Environment-backed late resolution of operational secret references."""

from collections.abc import Mapping
from types import MappingProxyType

from orchestrator.operational.contracts import SecretReference
from orchestrator.operational.ports.secrets import SecretResolutionError

_ENVIRONMENT_PROVIDER = "environment"


class EnvironmentSecretResolver:
    """Resolve secret references against one injected environment mapping.

    The mapping is copied at construction and exposed only as a read-only
    view: resolution never reads ``os.environ`` implicitly, resolves only
    the exact requested key, and never retains a resolved secret value.
    """

    def __init__(self, environment: Mapping[str, str]) -> None:
        self._environment: Mapping[str, str] = MappingProxyType(dict(environment))

    def resolve(self, reference: SecretReference) -> str:
        if reference.provider != _ENVIRONMENT_PROVIDER:
            raise SecretResolutionError(
                f"unsupported secret provider: {reference.provider}",
            )
        try:
            value = self._environment[reference.key]
        except KeyError:
            raise SecretResolutionError(
                f"secret key not found in environment mapping: {reference.key}",
            ) from None
        if not isinstance(value, str):
            raise SecretResolutionError(
                f"secret value must be a string: {reference.key}",
            )
        return value
