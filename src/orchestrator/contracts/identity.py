from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import Field

from orchestrator.contracts.base import ContractModel


class IdentityType(StrEnum):
    SYSTEM = "SYSTEM"
    USER = "USER"
    WORKER = "WORKER"
    AGENT = "AGENT"
    PROVIDER = "PROVIDER"
    TOOL = "TOOL"
    MODEL = "MODEL"
    SERVICE = "SERVICE"
    DEVICE = "DEVICE"
    EXTERNAL_ENTITY = "EXTERNAL_ENTITY"


class Identity(ContractModel):
    identity_id: UUID = Field(default_factory=uuid4)
    identity_type: IdentityType
    name: str
    owner: str
    origin: str
    trust_level: int = Field(ge=0, le=100)
    status: str
    provenance: dict[str, Any]
