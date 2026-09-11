from pathlib import Path
from typing import Literal

from pydantic import Field

from orchestrator.contracts.base import ContractModel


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


class RuntimeConfig(ContractModel):
    state_directory: Path = Path("data/runtime")
    system: SystemConfig = SystemConfig()
    discovery: DiscoveryConfig = DiscoveryConfig()
    security: SecurityConfig = SecurityConfig()
    worker: WorkerConfig = WorkerConfig()
