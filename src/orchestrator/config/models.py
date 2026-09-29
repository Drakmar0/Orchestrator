from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import ConfigDict, Field, field_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.operational.contracts import SecretReference


class SystemConfig(ContractModel):
    name: str = "Orchestrator"
    owner: str = "local-user"
    schema_version: int = 1


class DiscoveryConfig(ContractModel):
    enabled_collectors: tuple[str, ...] = (
        "environment",
        "hardware",
        "software",
        "runtime",
        "resources",
    )
    timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    max_output_chars: int = Field(default=65536, ge=1024, le=1048576)


class SecurityConfig(ContractModel):
    identity_corruption_state: Literal["LOCKED", "FAILED"] = "LOCKED"


class WorkerConfig(ContractModel):
    display_name: str = Field(default="Worker-001", min_length=1, max_length=128)
    worker_type: Literal["LOCAL_MACHINE"] = "LOCAL_MACHINE"


def _reject_credential_targets(target: str) -> str:
    """Reject targets that embed user-info or password material."""
    parsed = urlsplit(target)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("target must not embed user-info credentials")
    if any(name.lower() == "password" for name, _ in parse_qsl(parsed.query)):
        raise ValueError("target must not embed password query parameters")
    return target


class PostgreSQLConfig(ContractModel):
    """Credential-free PostgreSQL target paired with its secret reference.

    The target carries no credentials and the secret stays a reference:
    resolution happens only in the persistence adapter at connection time.
    """

    # Local hardening: rejected inputs must never echo back through
    # ValidationError rendering; ContractModel stays unchanged.
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    target: str = Field(min_length=1)
    secret: SecretReference
    # Alembic is the schema version authority; the build requires exactly one
    # revision. The operational healthcheck migration widens its column to 64.
    required_revision: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$",
    )

    _validate_target = field_validator("target")(_reject_credential_targets)


class OperationalConfig(ContractModel):
    # Nested errors are rendered by the outermost model, so this model needs
    # hide_input_in_errors itself; ContractModel stays unchanged.
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    postgresql: PostgreSQLConfig


class RuntimeConfig(ContractModel):
    state_directory: Path = Path("data/runtime")
    system: SystemConfig = SystemConfig()
    discovery: DiscoveryConfig = DiscoveryConfig()
    security: SecurityConfig = SecurityConfig()
    worker: WorkerConfig = WorkerConfig()
    operational: OperationalConfig | None = None
