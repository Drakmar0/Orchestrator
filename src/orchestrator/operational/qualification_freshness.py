"""Pure qualification freshness and deterministic requalification reasons."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from orchestrator.operational.contracts.capabilities import (
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import require_utc_datetime

__all__ = (
    "CurrentQualificationFacts",
    "RequalificationReason",
    "is_qualification_fresh",
    "requalification_reasons",
)


@dataclass(frozen=True, slots=True)
class CurrentQualificationFacts:
    """Current material facts compared with one durable qualification."""

    profile_version: str
    provider_fingerprint: str | None
    dependency_fingerprint: str | None
    worker_fingerprint: str
    explicit_requalification: bool


class RequalificationReason(StrEnum):
    """Canonical reasons why an eligible capability needs qualification."""

    NOT_QUALIFIED = "NOT_QUALIFIED"
    QUALIFICATION_EXPIRED = "QUALIFICATION_EXPIRED"
    PROFILE_VERSION_CHANGED = "PROFILE_VERSION_CHANGED"
    PROVIDER_CHANGED = "PROVIDER_CHANGED"
    DEPENDENCY_CHANGED = "DEPENDENCY_CHANGED"
    WORKER_CHANGED = "WORKER_CHANGED"
    EXPLICIT_REQUALIFICATION = "EXPLICIT_REQUALIFICATION"


def requalification_reasons(
    record: CapabilityRecord,
    facts: CurrentQualificationFacts,
    now: datetime,
) -> tuple[RequalificationReason, ...]:
    """Return all applicable reasons in one stable policy order.

    Revocation is an administrative exclusion. It cannot be cleared by the
    automatic requalification path, even when an explicit request is present.
    """

    require_utc_datetime(now)
    if record.status is CapabilityRecordStatus.REVOKED:
        return ()
    if record.status is not CapabilityRecordStatus.QUALIFIED:
        return (RequalificationReason.NOT_QUALIFIED,)

    reasons: list[RequalificationReason] = []
    if record.valid_until is None or now >= record.valid_until:
        reasons.append(RequalificationReason.QUALIFICATION_EXPIRED)
    if record.qualification_profile_version != facts.profile_version:
        reasons.append(RequalificationReason.PROFILE_VERSION_CHANGED)
    if record.provider_fingerprint != facts.provider_fingerprint:
        reasons.append(RequalificationReason.PROVIDER_CHANGED)
    if record.dependency_fingerprint != facts.dependency_fingerprint:
        reasons.append(RequalificationReason.DEPENDENCY_CHANGED)
    if record.worker_fingerprint != facts.worker_fingerprint:
        reasons.append(RequalificationReason.WORKER_CHANGED)
    if facts.explicit_requalification:
        reasons.append(RequalificationReason.EXPLICIT_REQUALIFICATION)
    return tuple(reasons)


def is_qualification_fresh(
    record: CapabilityRecord,
    facts: CurrentQualificationFacts,
    now: datetime,
) -> bool:
    """Return whether the durable qualification matches every current fact."""

    require_utc_datetime(now)
    return (
        record.status is CapabilityRecordStatus.QUALIFIED
        and record.valid_until is not None
        and now < record.valid_until
        and record.qualification_profile_version == facts.profile_version
        and record.provider_fingerprint == facts.provider_fingerprint
        and record.dependency_fingerprint == facts.dependency_fingerprint
        and record.worker_fingerprint == facts.worker_fingerprint
        and not facts.explicit_requalification
    )
