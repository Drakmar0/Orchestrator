"""Pure deterministic qualification decision policy (Task 20).

``DeterministicQualificationPolicy`` is the only owner of the mapping from a
canonical probe result set to a capability-level qualification outcome. The
same profile, the same current record and the same canonical result set always
produce an equal decision; the order of the result tuple is irrelevant.

The module is pure. It reads no wall clock, generates no identifiers, opens no
files, resolves no ambient host state, starts no external process, reaches no
database, network or model provider, writes no log and mutates no input. It
only reads declarative contracts.

The internal ``QualificationDecision`` is a frozen, slotted value with exactly
the three facts a later engine needs to build the resulting record and its
assessment: the resulting ``CapabilityRecordStatus``, the capability-level
failure classification drawn from the existing capability taxonomy, and the
per-profile qualification TTL. Probe failure codes never leak into it, and no
timestamp or identifier is produced here.
"""

from __future__ import annotations

from dataclasses import dataclass

from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.qualification import (
    OptionalFailureEffect,
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
    QualificationProfile,
)

_UNKNOWN_PROBE_ERROR = "qualification result references an unknown probe"
_MISSING_REQUIRED_ERROR = "qualification result is missing a required probe"
_MISSING_OPTIONAL_ERROR = (
    "qualification result is missing a requested optional probe"
)
_DUPLICATE_RESULT_ERROR = "qualification result is duplicated for a probe"
_FOREIGN_CAPABILITY_ERROR = (
    "qualification result belongs to another capability"
)
_FOREIGN_WORKER_ERROR = "qualification result belongs to another worker"
_FOREIGN_PROVIDER_ERROR = (
    "qualification result belongs to another provider reference"
)
_PROFILE_CAPABILITY_ERROR = (
    "qualification profile does not match the current capability record"
)

_NON_PASS_OUTCOMES = frozenset(
    {
        ProbeOutcome.FAIL,
        ProbeOutcome.UNSUPPORTED,
        ProbeOutcome.TIMEOUT,
        ProbeOutcome.ERROR,
    },
)


class QualificationPolicyError(ValueError):
    """A probe result set cannot be interpreted by the qualification policy.

    Every message is a fixed sanitized constant. It never echoes a probe id, a
    provider path, a normalized value, evidence prose or exception text.
    """


@dataclass(frozen=True, slots=True)
class QualificationDecision:
    """The minimal immutable internal qualification outcome."""

    status: CapabilityRecordStatus
    failure_code: CapabilityFailureCode | None
    ttl_seconds: int | None


_DEGRADED = QualificationDecision(
    status=CapabilityRecordStatus.DEGRADED,
    failure_code=CapabilityFailureCode.QUALIFICATION_DEGRADED,
    ttl_seconds=None,
)
_UNAVAILABLE = QualificationDecision(
    status=CapabilityRecordStatus.UNAVAILABLE,
    failure_code=CapabilityFailureCode.QUALIFICATION_FAILED,
    ttl_seconds=None,
)
_REVOKED = QualificationDecision(
    status=CapabilityRecordStatus.REVOKED,
    failure_code=CapabilityFailureCode.ELIGIBILITY_REVOKED,
    ttl_seconds=None,
)


def _qualified(ttl_seconds: int) -> QualificationDecision:
    """QUALIFIED carries the per-profile TTL; there is no global TTL."""
    return QualificationDecision(
        status=CapabilityRecordStatus.QUALIFIED,
        failure_code=None,
        ttl_seconds=ttl_seconds,
    )


def _index_results(
    profile: QualificationProfile,
    results: tuple[ProbeResult, ...],
    current: CapabilityRecord,
) -> dict[str, ProbeResult]:
    """Validate the result set against the profile and the current record."""
    requested = frozenset(profile.required_probe_ids) | frozenset(
        profile.optional_probe_ids,
    )
    indexed: dict[str, ProbeResult] = {}
    for result in results:
        if result.capability_id != profile.capability_id:
            raise QualificationPolicyError(_FOREIGN_CAPABILITY_ERROR)
        if result.probe_id not in requested:
            raise QualificationPolicyError(_UNKNOWN_PROBE_ERROR)
        if result.worker_id != current.worker_id:
            raise QualificationPolicyError(_FOREIGN_WORKER_ERROR)
        if result.provider_reference != current.provider_reference:
            raise QualificationPolicyError(_FOREIGN_PROVIDER_ERROR)
        if result.probe_id in indexed:
            raise QualificationPolicyError(_DUPLICATE_RESULT_ERROR)
        indexed[result.probe_id] = result
    return indexed


def _decide(
    profile: QualificationProfile,
    indexed: dict[str, ProbeResult],
) -> QualificationDecision:
    """Apply the required-then-optional decision table in explicit order."""
    required = tuple(
        indexed[probe_id] for probe_id in profile.required_probe_ids
    )
    if any(
        result.failure_code is ProbeFailureCode.EXECUTABLE_NOT_FOUND
        for result in required
    ):
        return _UNAVAILABLE
    if any(result.outcome in _NON_PASS_OUTCOMES for result in required):
        return _DEGRADED
    if profile.optional_failure_effect is OptionalFailureEffect.IGNORE:
        return _qualified(profile.ttl_seconds)
    if any(
        indexed[probe_id].outcome in _NON_PASS_OUTCOMES
        for probe_id in profile.optional_probe_ids
    ):
        return _DEGRADED
    return _qualified(profile.ttl_seconds)


class DeterministicQualificationPolicy:
    """Pure qualification decision policy with no external collaborators."""

    def evaluate(
        self,
        profile: QualificationProfile,
        results: tuple[ProbeResult, ...],
        current: CapabilityRecord,
    ) -> QualificationDecision:
        """Decide the qualification outcome for one capability and provider.

        A ``REVOKED`` record short-circuits: the decision stays ``REVOKED``
        without inspecting, validating or depending on probe execution. Any
        other record must be evaluated against a complete, canonical and
        foreign-free result set or the policy fails closed.
        """
        if current.status is CapabilityRecordStatus.REVOKED:
            return _REVOKED
        if current.capability_id != profile.capability_id:
            raise QualificationPolicyError(_PROFILE_CAPABILITY_ERROR)
        indexed = _index_results(profile, tuple(results), current)
        for probe_id in profile.required_probe_ids:
            if probe_id not in indexed:
                raise QualificationPolicyError(_MISSING_REQUIRED_ERROR)
        for probe_id in profile.optional_probe_ids:
            if probe_id not in indexed:
                raise QualificationPolicyError(_MISSING_OPTIONAL_ERROR)
        return _decide(profile, indexed)
