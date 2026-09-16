import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from pydantic import ValidationError

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
    OperationalCapabilityRequirement,
    OperationalProfile,
)
from orchestrator.operational.contracts.common import EvidenceEntry, RequirementLevel


UTC_NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000101")
ASSESSMENT_ID = UUID("00000000-0000-0000-0000-000000000201")
RUN_ID = UUID("00000000-0000-0000-0000-000000000301")
PROBE_A = UUID("00000000-0000-0000-0000-000000000401")
PROBE_B = UUID("00000000-0000-0000-0000-000000000402")
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64


def evidence(*, key: str = "runtime.version") -> EvidenceEntry:
    return EvidenceEntry(
        source="qualification",
        key=key,
        normalized_value="3.14.6",
        output_digest=None,
        diagnostic_excerpt=None,
        observed_at=UTC_NOW,
        provenance=(ProvenanceEntry(key="method", value="probe"),),
    )


def record_fields(
    *,
    status: CapabilityRecordStatus = CapabilityRecordStatus.OBSERVED,
) -> dict[str, object]:
    failure_by_status = {
        CapabilityRecordStatus.DEGRADED: CapabilityFailureCode.QUALIFICATION_DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE: CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
        CapabilityRecordStatus.REVOKED: CapabilityFailureCode.ELIGIBILITY_REVOKED,
    }
    qualified = status is CapabilityRecordStatus.QUALIFIED
    return {
        "capability_id": "runtime.python",
        "worker_id": WORKER_ID,
        "status": status,
        "provider_reference": DIGEST_A,
        "provider_fingerprint": DIGEST_B,
        "observed_at": UTC_NOW,
        "qualified_at": UTC_NOW if qualified else None,
        "valid_until": UTC_NOW + timedelta(hours=24) if qualified else None,
        "qualification_profile_version": "1" if qualified else None,
        "dependency_fingerprint": None,
        "worker_fingerprint": DIGEST_A,
        "evidence": (evidence(),),
        "failure_code": failure_by_status.get(status),
        "revision": 1,
        "provenance": (ProvenanceEntry(key="source", value="test"),),
    }


def capability_record(
    *,
    status: CapabilityRecordStatus = CapabilityRecordStatus.OBSERVED,
    **overrides: object,
) -> CapabilityRecord:
    fields = record_fields(status=status)
    fields.update(overrides)
    return CapabilityRecord(**fields)


def assessment_fields(
    *,
    resulting_status: CapabilityRecordStatus = CapabilityRecordStatus.QUALIFIED,
) -> dict[str, object]:
    qualified = resulting_status is CapabilityRecordStatus.QUALIFIED
    failure_by_status = {
        CapabilityRecordStatus.DEGRADED: CapabilityFailureCode.QUALIFICATION_DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE: CapabilityFailureCode.QUALIFICATION_FAILED,
        CapabilityRecordStatus.REVOKED: CapabilityFailureCode.ELIGIBILITY_REVOKED,
    }
    return {
        "assessment_id": ASSESSMENT_ID,
        "qualification_run_id": RUN_ID,
        "capability_id": "runtime.python",
        "worker_id": WORKER_ID,
        "provider_reference": DIGEST_A,
        "profile_version": "1",
        "previous_status": CapabilityRecordStatus.QUALIFICATION_PENDING,
        "resulting_status": resulting_status,
        "assessed_at": UTC_NOW,
        "valid_until": UTC_NOW + timedelta(hours=24) if qualified else None,
        "probe_result_ids": (PROBE_A,),
        "failure_code": failure_by_status.get(resulting_status),
        "evidence": (evidence(),),
        "provenance": (ProvenanceEntry(key="source", value="test"),),
    }


def capability_assessment(
    *,
    resulting_status: CapabilityRecordStatus = CapabilityRecordStatus.QUALIFIED,
    **overrides: object,
) -> CapabilityAssessment:
    fields = assessment_fields(resulting_status=resulting_status)
    fields.update(overrides)
    return CapabilityAssessment(**fields)


def canonical_evidence_key(item: EvidenceEntry) -> str:
    return json.dumps(
        item.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def test_capability_enums_have_exact_values_and_no_authorized_state() -> None:
    assert tuple(CapabilityRecordStatus) == (
        CapabilityRecordStatus.OBSERVED,
        CapabilityRecordStatus.QUALIFICATION_PENDING,
        CapabilityRecordStatus.QUALIFIED,
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE,
        CapabilityRecordStatus.REVOKED,
    )
    assert "AUTHORIZED" not in CapabilityRecordStatus.__members__
    assert tuple(CapabilityFailureCode) == (
        CapabilityFailureCode.OBSERVATION_INCOMPLETE,
        CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
        CapabilityFailureCode.QUALIFICATION_FAILED,
        CapabilityFailureCode.QUALIFICATION_DEGRADED,
        CapabilityFailureCode.ELIGIBILITY_REVOKED,
    )


@pytest.mark.parametrize("status", tuple(CapabilityRecordStatus))
def test_each_capability_status_has_a_valid_contract_shape(status) -> None:
    assert capability_record(status=status).status is status


@pytest.mark.parametrize(
    "status",
    (
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE,
        CapabilityRecordStatus.REVOKED,
    ),
)
def test_failure_status_requires_failure_code(status) -> None:
    with pytest.raises(ValidationError, match="failure_code"):
        capability_record(status=status, failure_code=None)


def test_revoked_record_requires_exclusive_eligibility_failure_code() -> None:
    with pytest.raises(ValidationError, match="ELIGIBILITY_REVOKED"):
        capability_record(
            status=CapabilityRecordStatus.REVOKED,
            failure_code=CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
        )
    with pytest.raises(ValidationError, match="ELIGIBILITY_REVOKED"):
        capability_record(
            status=CapabilityRecordStatus.UNAVAILABLE,
            failure_code=CapabilityFailureCode.ELIGIBILITY_REVOKED,
        )


@pytest.mark.parametrize(
    "status",
    (
        CapabilityRecordStatus.OBSERVED,
        CapabilityRecordStatus.QUALIFICATION_PENDING,
        CapabilityRecordStatus.QUALIFIED,
    ),
)
def test_non_failure_status_rejects_failure_code(status) -> None:
    with pytest.raises(ValidationError, match="failure_code"):
        capability_record(
            status=status,
            failure_code=CapabilityFailureCode.QUALIFICATION_FAILED,
        )


@pytest.mark.parametrize(
    "field,value",
    (
        ("provider_fingerprint", None),
        ("qualified_at", None),
        ("valid_until", None),
        ("qualification_profile_version", None),
    ),
)
def test_qualified_record_requires_complete_freshness_metadata(field, value) -> None:
    with pytest.raises(ValidationError):
        capability_record(
            status=CapabilityRecordStatus.QUALIFIED,
            **{field: value},
        )


@pytest.mark.parametrize(
    "field,value",
    (
        ("qualified_at", UTC_NOW),
        ("valid_until", UTC_NOW + timedelta(minutes=5)),
        ("qualification_profile_version", "1"),
    ),
)
def test_non_qualified_record_rejects_qualification_metadata(field, value) -> None:
    with pytest.raises(ValidationError):
        capability_record(**{field: value})


def test_qualified_record_requires_valid_until_after_qualified_at() -> None:
    with pytest.raises(ValidationError):
        capability_record(
            status=CapabilityRecordStatus.QUALIFIED,
            valid_until=UTC_NOW,
        )


def test_missing_provider_fingerprint_is_only_valid_when_unavailable() -> None:
    with pytest.raises(ValidationError):
        capability_record(provider_fingerprint=None)

    unavailable = capability_record(
        status=CapabilityRecordStatus.UNAVAILABLE,
        provider_fingerprint=None,
    )
    assert unavailable.provider_fingerprint is None


def test_capability_record_requires_positive_revision() -> None:
    with pytest.raises(ValidationError):
        capability_record(revision=0)


@pytest.mark.parametrize("field", ("observed_at", "qualified_at", "valid_until"))
def test_capability_record_timestamps_require_utc(field) -> None:
    with pytest.raises(ValidationError, match="UTC|timezone-aware"):
        capability_record(
            status=CapabilityRecordStatus.QUALIFIED,
            **{field: datetime(2026, 9, 15, 12, 0, tzinfo=timezone(timedelta(hours=2)))},
        )


def test_capability_record_canonicalizes_evidence_and_provenance() -> None:
    shared = evidence(key="zeta")
    earlier = evidence(key="alpha")
    record = capability_record(
        evidence=(shared, earlier, shared),
        provenance=(
            ProvenanceEntry(key="zeta", value=2),
            ProvenanceEntry(key="alpha", value=1),
        ),
    )

    assert record.evidence == tuple(sorted((shared, earlier), key=canonical_evidence_key))
    assert tuple(item.key for item in record.provenance) == ("alpha", "zeta")


@pytest.mark.parametrize(
    "status",
    (
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE,
        CapabilityRecordStatus.REVOKED,
    ),
)
def test_assessment_failure_result_requires_failure_code(status) -> None:
    with pytest.raises(ValidationError, match="failure_code"):
        capability_assessment(resulting_status=status, failure_code=None)


def test_assessment_rejects_observational_or_active_result_status() -> None:
    for status in (
        CapabilityRecordStatus.OBSERVED,
        CapabilityRecordStatus.QUALIFICATION_PENDING,
    ):
        with pytest.raises(ValidationError, match="resulting_status"):
            capability_assessment(resulting_status=status)


def test_revoked_assessment_cannot_publish_a_non_revoked_result() -> None:
    with pytest.raises(ValidationError, match="REVOKED"):
        capability_assessment(
            previous_status=CapabilityRecordStatus.REVOKED,
            resulting_status=CapabilityRecordStatus.QUALIFIED,
        )


def test_revoked_assessment_requires_exclusive_eligibility_failure_code() -> None:
    with pytest.raises(ValidationError, match="ELIGIBILITY_REVOKED"):
        capability_assessment(
            resulting_status=CapabilityRecordStatus.REVOKED,
            failure_code=CapabilityFailureCode.QUALIFICATION_FAILED,
        )
    with pytest.raises(ValidationError, match="ELIGIBILITY_REVOKED"):
        capability_assessment(
            resulting_status=CapabilityRecordStatus.UNAVAILABLE,
            failure_code=CapabilityFailureCode.ELIGIBILITY_REVOKED,
        )


def test_qualified_assessment_requires_future_valid_until_and_no_failure() -> None:
    with pytest.raises(ValidationError):
        capability_assessment(valid_until=None)
    with pytest.raises(ValidationError):
        capability_assessment(valid_until=UTC_NOW)
    with pytest.raises(ValidationError, match="failure_code"):
        capability_assessment(failure_code=CapabilityFailureCode.QUALIFICATION_FAILED)


def test_assessment_is_immutable_and_canonicalizes_probe_ids() -> None:
    assessment = capability_assessment(
        probe_result_ids=(PROBE_B, PROBE_A, PROBE_B),
    )

    assert assessment.probe_result_ids == (PROBE_A, PROBE_B)
    with pytest.raises(ValidationError):
        assessment.resulting_status = CapabilityRecordStatus.REVOKED


def test_assessment_requires_utc_timestamp() -> None:
    with pytest.raises(ValidationError, match="UTC"):
        capability_assessment(
            assessed_at=datetime(
                2026,
                9,
                15,
                12,
                0,
                tzinfo=timezone(timedelta(hours=-3)),
            ),
        )


def test_operational_profile_rejects_duplicate_capabilities() -> None:
    requirement = OperationalCapabilityRequirement(
        capability_id="runtime.python",
        requirement=RequirementLevel.REQUIRED,
        qualification_profile_version="1",
    )
    with pytest.raises(ValidationError, match="duplicate"):
        OperationalProfile(
            profile_id="x13-windows-local-v0.1-c",
            profile_version="1",
            requirements=(requirement, requirement),
        )


def test_operational_profile_orders_requirements_by_capability_id() -> None:
    profile = OperationalProfile(
        profile_id="x13-windows-local-v0.1-c",
        profile_version="1",
        requirements=(
            OperationalCapabilityRequirement(
                capability_id="vcs.git",
                requirement=RequirementLevel.REQUIRED,
                qualification_profile_version="1",
            ),
            OperationalCapabilityRequirement(
                capability_id="runtime.python",
                requirement=RequirementLevel.REQUIRED,
                qualification_profile_version="1",
            ),
        ),
    )

    assert tuple(item.capability_id for item in profile.requirements) == (
        "runtime.python",
        "vcs.git",
    )
