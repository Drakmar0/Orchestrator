"""Deeply immutable security and identity snapshot contracts."""

from enum import StrEnum
from typing import TypeAlias
from uuid import UUID

from pydantic import Field

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.identity import Identity, IdentityType


ScalarValue: TypeAlias = str | int | float | bool | None


class ProvenanceEntry(ContractModel):
    key: str
    value: ScalarValue


class IdentitySnapshot(ContractModel):
    identity_id: UUID
    identity_type: IdentityType
    name: str
    owner: str
    origin: str
    trust_level: int = Field(ge=0, le=100)
    status: str
    provenance: tuple[ProvenanceEntry, ...]


class TrustState(StrEnum):
    UNVERIFIED = "UNVERIFIED"
    VERIFIED = "VERIFIED"
    DEGRADED = "DEGRADED"
    REVOKED = "REVOKED"


class SecurityContext(ContractModel):
    trust_state: TrustState
    identity_integrity: bool
    provenance: tuple[ProvenanceEntry, ...]


def identity_to_snapshot(identity: Identity) -> IdentitySnapshot:
    entries: list[ProvenanceEntry] = []
    for key, value in sorted(identity.provenance.items()):
        if value is not None and type(value) not in (str, int, float, bool):
            raise ValueError("Identity provenance values must be scalar")
        entries.append(ProvenanceEntry(key=key, value=value))
    return IdentitySnapshot(
        identity_id=identity.identity_id,
        identity_type=identity.identity_type,
        name=identity.name,
        owner=identity.owner,
        origin=identity.origin,
        trust_level=identity.trust_level,
        status=identity.status,
        provenance=tuple(entries),
    )
