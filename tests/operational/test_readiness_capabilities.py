from datetime import datetime, timedelta, timezone
from importlib import import_module
from uuid import UUID

import pytest

from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.common import EvidenceEntry, RequirementLevel
from orchestrator.operational.contracts.readiness import (
    ReadinessCheckStatus,
    ReadinessFailureCode,
)
from orchestrator.operational.profiles import create_initial_profile_catalog
from orchestrator.operational.qualification_freshness import CurrentQualificationFacts
from orchestrator.operational.readiness_policy import INITIAL_READINESS_POLICY

NOW = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000301")


def capability_readiness_module():
    return import_module("orchestrator.operational.readiness_checks")


def profile():
    return create_initial_profile_catalog().operational_profiles[0]


def record(
    capability_id: str,
    provider_reference: str = "provider-a",
    status: CapabilityRecordStatus = CapabilityRecordStatus.QUALIFIED,
    *,
    valid_until: datetime | None = None,
    profile_version: str | None = None,
    evidence: tuple[EvidenceEntry, ...] = (),
) -> CapabilityRecord:
    qualified = status is CapabilityRecordStatus.QUALIFIED
    failure_codes = {
        CapabilityRecordStatus.DEGRADED: CapabilityFailureCode.QUALIFICATION_DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE: CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
        CapabilityRecordStatus.REVOKED: CapabilityFailureCode.ELIGIBILITY_REVOKED,
    }
    return CapabilityRecord(
        capability_id=capability_id,
        worker_id=WORKER_ID,
        status=status,
        provider_reference=provider_reference,
        provider_fingerprint="provider-fingerprint" if status is not CapabilityRecordStatus.UNAVAILABLE else None,
        observed_at=NOW - timedelta(minutes=1),
        qualified_at=NOW - timedelta(minutes=1) if qualified else None,
        valid_until=(valid_until or NOW + timedelta(minutes=1)) if qualified else None,
        qualification_profile_version=(profile_version or "1") if qualified else None,
        dependency_fingerprint="dependency-fingerprint",
        worker_fingerprint="worker-fingerprint",
        evidence=evidence,
        failure_code=failure_codes.get(status),
        revision=1,
        provenance=(),
    )


def facts_for(records: tuple[CapabilityRecord, ...], versions: dict[str, str] | None = None):
    versions = versions or {}
    return {
        (item.capability_id, item.provider_reference): CurrentQualificationFacts(
            profile_version=versions.get(item.capability_id, "1"),
            provider_fingerprint="provider-fingerprint",
            dependency_fingerprint="dependency-fingerprint",
            worker_fingerprint="worker-fingerprint",
            explicit_requalification=False,
        )
        for item in records
    }


def evidence_entry(key: str) -> EvidenceEntry:
    return EvidenceEntry(
        source="readiness-test",
        key=key,
        normalized_value=key,
        output_digest=None,
        diagnostic_excerpt=None,
        observed_at=NOW,
        provenance=(ProvenanceEntry(key="source", value="test"),),
    )


def find(checks, check_id: str):
    return next(check for check in checks if check.check_id == check_id)


def test_every_required_capability_must_be_qualified_and_fresh() -> None:
    current_profile = profile()
    required = tuple(item for item in current_profile.requirements if item.requirement is RequirementLevel.REQUIRED)
    records = tuple(
        record(item.capability_id, valid_until=NOW if item.capability_id == required[0].capability_id else None)
        for item in required
    )
    checks = capability_readiness_module().capability_checks(
        current_profile, records, facts_for(records), INITIAL_READINESS_POLICY, now=NOW,
    )
    assert find(checks, "required_capabilities").status is ReadinessCheckStatus.PASS
    assert find(checks, "qualification_freshness").status is ReadinessCheckStatus.FAIL
    assert find(checks, "qualification_freshness").failure_code is ReadinessFailureCode.QUALIFICATION_EXPIRED


@pytest.mark.parametrize(
    "status",
    (
        CapabilityRecordStatus.OBSERVED,
        CapabilityRecordStatus.QUALIFICATION_PENDING,
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE,
        CapabilityRecordStatus.REVOKED,
    ),
)
def test_every_nonqualified_required_status_blocks_readiness(status: CapabilityRecordStatus) -> None:
    current_profile = profile()
    requirement = next(item for item in current_profile.requirements if item.requirement is RequirementLevel.REQUIRED)
    current = record(requirement.capability_id, status=status)
    checks = capability_readiness_module().capability_checks(
        current_profile, (current,), facts_for((current,)), INITIAL_READINESS_POLICY, now=NOW,
    )
    assert find(checks, "required_capabilities").status is ReadinessCheckStatus.FAIL
    assert find(checks, "required_capabilities").failure_code is ReadinessFailureCode.REQUIRED_CAPABILITY_NOT_QUALIFIED
    assert find(checks, "qualification_freshness").status is ReadinessCheckStatus.FAIL


def test_historical_record_missing_from_current_providers_is_not_eligible() -> None:
    current_profile = profile()
    checks = capability_readiness_module().capability_checks(
        current_profile, (), {}, INITIAL_READINESS_POLICY, now=NOW,
    )
    assert find(checks, "required_capabilities").status is ReadinessCheckStatus.FAIL
    assert find(checks, "qualification_freshness").status is ReadinessCheckStatus.FAIL


def test_multiple_providers_use_any_current_qualified_fresh_provider() -> None:
    current_profile = profile()
    required = tuple(item for item in current_profile.requirements if item.requirement is RequirementLevel.REQUIRED)
    requirement = required[0]
    records = tuple(record(item.capability_id) for item in required) + (
        record(requirement.capability_id, "provider-stale", CapabilityRecordStatus.DEGRADED),
    )
    checks = capability_readiness_module().capability_checks(
        current_profile, records, facts_for(records), INITIAL_READINESS_POLICY, now=NOW,
    )
    assert find(checks, "required_capabilities").status is ReadinessCheckStatus.PASS
    assert find(checks, "qualification_freshness").status is ReadinessCheckStatus.PASS


def test_requirement_profile_version_must_match_qualified_record() -> None:
    current_profile = profile()
    requirement = next(item for item in current_profile.requirements if item.requirement is RequirementLevel.REQUIRED)
    current = record(requirement.capability_id, profile_version="9")
    checks = capability_readiness_module().capability_checks(
        current_profile, (current,), facts_for((current,)), INITIAL_READINESS_POLICY, now=NOW,
    )
    assert find(checks, "required_capabilities").status is ReadinessCheckStatus.FAIL


def test_optional_missing_or_expired_capability_is_warning_only() -> None:
    current_profile = profile()
    optional = next(item for item in current_profile.requirements if item.requirement is RequirementLevel.OPTIONAL)
    expired = record(optional.capability_id, valid_until=NOW)
    checks = capability_readiness_module().capability_checks(
        current_profile, (expired,), facts_for((expired,)), INITIAL_READINESS_POLICY, now=NOW,
    )
    optional_check = find(checks, f"optional_capability.{optional.capability_id}")
    assert optional_check.status is ReadinessCheckStatus.WARNING
    assert optional_check.failure_code is ReadinessFailureCode.QUALIFICATION_EXPIRED
    assert all(check.requirement is not RequirementLevel.REQUIRED or check.status is not ReadinessCheckStatus.FAIL
               for check in checks if check.check_id.startswith("optional_capability."))


def test_capability_checks_and_evidence_are_canonical() -> None:
    current_profile = profile()
    optional = next(item for item in current_profile.requirements if item.requirement is RequirementLevel.OPTIONAL)
    current = record(
        optional.capability_id,
        valid_until=NOW,
        evidence=(evidence_entry("z"), evidence_entry("a"), evidence_entry("z")),
    )
    checks = capability_readiness_module().capability_checks(
        current_profile, (current,), facts_for((current,)), INITIAL_READINESS_POLICY, now=NOW,
    )
    assert tuple(item.check_id for item in checks) == tuple(sorted(item.check_id for item in checks))
    warning = find(checks, f"optional_capability.{optional.capability_id}")
    assert tuple(item.key for item in warning.evidence) == ("a", "z")
