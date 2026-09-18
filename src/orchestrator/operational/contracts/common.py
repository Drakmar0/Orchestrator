"""Common deeply immutable contracts for the operational core."""

import json
import math
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, TypeAlias

from pydantic import ConfigDict, Field, field_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.security import ProvenanceEntry, ScalarValue


Sha256Digest: TypeAlias = Annotated[
    str,
    Field(pattern=r"^sha256:[0-9a-f]{64}$"),
]


def require_utc_datetime(value: datetime) -> datetime:
    """Require a timezone-aware datetime whose UTC offset is zero."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    if value.utcoffset() != timedelta(0):
        raise ValueError("datetime must use UTC")
    return value


def _require_finite_scalar(value: ScalarValue) -> ScalarValue:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("scalar float must be finite")
    return value


def _canonical_json(value: object) -> str:
    if isinstance(value, ContractModel):
        value = value.model_dump(mode="json")
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _canonical_provenance(
    entries: tuple[ProvenanceEntry, ...],
) -> tuple[ProvenanceEntry, ...]:
    for entry in entries:
        _require_finite_scalar(entry.value)
    return tuple(sorted(entries, key=_canonical_json))


class EvidenceEntry(ContractModel):
    source: str
    key: str
    normalized_value: ScalarValue
    output_digest: Sha256Digest | None
    diagnostic_excerpt: str | None = Field(max_length=512)
    observed_at: datetime
    provenance: tuple[ProvenanceEntry, ...]

    _validate_normalized_value = field_validator("normalized_value")(
        _require_finite_scalar,
    )
    _validate_observed_at = field_validator("observed_at")(require_utc_datetime)
    _sort_provenance = field_validator("provenance")(_canonical_provenance)


class SecretReference(ContractModel):
    # Local hardening: the opaque reference key is not a secret, but rejected
    # inputs must never echo back through ValidationError rendering.
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    provider: str
    key: str


class RequirementLevel(StrEnum):
    REQUIRED = "REQUIRED"
    OPTIONAL = "OPTIONAL"


class SchemaCompatibilityPolicy(StrEnum):
    EXACT_REVISION = "EXACT_REVISION"


class ThresholdEntry(ContractModel):
    key: str
    value: ScalarValue

    _validate_value = field_validator("value")(_require_finite_scalar)


class ProviderConstraint(ContractModel):
    key: str
    value: ScalarValue

    _validate_value = field_validator("value")(_require_finite_scalar)


class ProfileReference(ContractModel):
    profile_id: str
    profile_version: str


def canonical_evidence(
    entries: tuple[EvidenceEntry, ...],
) -> tuple[EvidenceEntry, ...]:
    """Deduplicate exact evidence and return canonical JSON order."""
    by_canonical_json = {_canonical_json(entry): entry for entry in entries}
    return tuple(by_canonical_json[key] for key in sorted(by_canonical_json))
