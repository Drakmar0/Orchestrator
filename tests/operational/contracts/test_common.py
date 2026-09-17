import json
from datetime import datetime, timedelta, timezone
from typing import Any, get_args, get_origin

import pytest
from pydantic import BaseModel, ValidationError

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.audit import OperationalAuditRecord
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityRecord,
    OperationalCapabilityRequirement,
    OperationalProfile,
)
from orchestrator.operational.contracts.common import (
    EvidenceEntry,
    ProfileReference,
    ProviderConstraint,
    RequirementLevel,
    SchemaCompatibilityPolicy,
    SecretReference,
    ThresholdEntry,
    canonical_evidence,
    require_utc_datetime,
)
from orchestrator.operational.contracts.qualification import (
    ProbeDefinition,
    ProbeResult,
    QualificationProfile,
    QualificationRun,
)
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessPolicy,
    OperationalReadinessReport,
    ReadinessCheck,
    ReadinessEvaluationRecord,
)
from orchestrator.operational.contracts.ready_gate import (
    ReadyGateDecision,
    ReadyTransitionRecord,
)


UTC_NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)
VALID_DIGEST = "sha256:" + "a" * 64
FORBIDDEN_ANNOTATIONS = {Any, object, dict, list, set}
COMMON_MODELS = (
    EvidenceEntry,
    SecretReference,
    ThresholdEntry,
    ProviderConstraint,
    ProfileReference,
    CapabilityRecord,
    CapabilityAssessment,
    OperationalCapabilityRequirement,
    OperationalProfile,
    QualificationRun,
    QualificationProfile,
    ProbeDefinition,
    ProbeResult,
    ReadinessCheck,
    OperationalReadinessPolicy,
    ReadinessEvaluationRecord,
    OperationalReadinessReport,
    ReadyGateDecision,
    ReadyTransitionRecord,
    OperationalAuditRecord,
)


def evidence(
    *,
    source: str = "qualification",
    key: str = "runtime.version",
    normalized_value: str | int | float | bool | None = "3.14.6",
    output_digest: str | None = None,
    diagnostic_excerpt: str | None = None,
    observed_at: datetime = UTC_NOW,
    provenance: tuple[ProvenanceEntry, ...] = (
        ProvenanceEntry(key="method", value="probe"),
    ),
) -> EvidenceEntry:
    return EvidenceEntry(
        source=source,
        key=key,
        normalized_value=normalized_value,
        output_digest=output_digest,
        diagnostic_excerpt=diagnostic_excerpt,
        observed_at=observed_at,
        provenance=provenance,
    )


def canonical_key(item: EvidenceEntry) -> str:
    return json.dumps(
        item.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def assert_annotation_is_deeply_immutable(annotation: object) -> None:
    origin = get_origin(annotation)
    assert annotation not in FORBIDDEN_ANNOTATIONS
    assert origin not in FORBIDDEN_ANNOTATIONS
    for argument in get_args(annotation):
        if argument is not type(None):
            assert_annotation_is_deeply_immutable(argument)


def assert_value_is_deeply_immutable(value: object) -> None:
    assert not isinstance(value, (dict, list, set))
    if isinstance(value, BaseModel):
        for field_name in type(value).model_fields:
            assert_value_is_deeply_immutable(getattr(value, field_name))
    elif isinstance(value, tuple):
        for item in value:
            assert_value_is_deeply_immutable(item)


def test_evidence_is_deeply_immutable_and_canonical() -> None:
    duplicate = evidence()
    earlier = evidence(key="architecture", normalized_value="x86_64")
    entries = canonical_evidence((duplicate, earlier, duplicate))

    assert entries == tuple(sorted((duplicate, earlier), key=canonical_key))
    assert_value_is_deeply_immutable(entries)
    with pytest.raises(ValidationError):
        duplicate.key = "changed"


def test_evidence_canonicalizes_provenance() -> None:
    entry = evidence(
        provenance=(
            ProvenanceEntry(key="zeta", value=2),
            ProvenanceEntry(key="alpha", value=True),
        ),
    )

    assert entry.provenance == (
        ProvenanceEntry(key="alpha", value=True),
        ProvenanceEntry(key="zeta", value=2),
    )


@pytest.mark.parametrize(
    "value",
    ("text", 1, 1.5, True, None),
)
def test_evidence_accepts_only_scalar_normalized_values(value) -> None:
    assert evidence(normalized_value=value).normalized_value == value


@pytest.mark.parametrize("value", ({"open": "mapping"}, ["mutable"], {"set"}))
def test_evidence_rejects_open_or_mutable_normalized_values(value) -> None:
    with pytest.raises(ValidationError):
        evidence(normalized_value=value)


@pytest.mark.parametrize("value", (float("nan"), float("inf"), float("-inf")))
def test_common_scalar_values_reject_non_finite_floats(value: float) -> None:
    with pytest.raises(ValidationError, match="finite"):
        evidence(normalized_value=value)
    with pytest.raises(ValidationError, match="finite"):
        ThresholdEntry(key="threshold", value=value)
    with pytest.raises(ValidationError, match="finite"):
        ProviderConstraint(key="constraint", value=value)


def test_evidence_rejects_non_finite_provenance_values() -> None:
    with pytest.raises(ValidationError, match="finite"):
        evidence(provenance=(ProvenanceEntry(key="confidence", value=float("nan")),))


def test_evidence_requires_utc_datetime() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        evidence(observed_at=datetime(2026, 9, 15, 12, 0))

    non_utc = datetime(2026, 9, 15, 12, 0, tzinfo=timezone(timedelta(hours=-3)))
    with pytest.raises(ValidationError, match="UTC"):
        evidence(observed_at=non_utc)

    assert require_utc_datetime(UTC_NOW) == UTC_NOW


@pytest.mark.parametrize(
    "digest",
    (
        "sha256:short",
        "SHA256:" + "a" * 64,
        "sha256:" + "A" * 64,
        "md5:" + "a" * 64,
    ),
)
def test_output_digest_requires_canonical_sha256(digest: str) -> None:
    with pytest.raises(ValidationError, match="sha256"):
        evidence(output_digest=digest)

    assert evidence(output_digest=VALID_DIGEST).output_digest == VALID_DIGEST


def test_diagnostic_excerpt_is_limited_to_512_characters() -> None:
    assert len(evidence(diagnostic_excerpt="x" * 512).diagnostic_excerpt or "") == 512
    with pytest.raises(ValidationError):
        evidence(diagnostic_excerpt="x" * 513)


def test_secret_reference_never_contains_secret_value() -> None:
    reference = SecretReference(provider="windows-credential-manager", key="postgresql")

    assert reference.model_dump() == {
        "provider": "windows-credential-manager",
        "key": "postgresql",
    }
    with pytest.raises(ValidationError):
        SecretReference(provider="environment", key="postgresql", value="secret")


def test_common_pair_and_profile_contracts_are_scalar_and_immutable() -> None:
    threshold = ThresholdEntry(key="minimum_free_bytes", value=104857600)
    constraint = ProviderConstraint(key="extension", value=".exe")
    profile = ProfileReference(profile_id="x13-windows-local-v0.1-c", profile_version="1")

    assert threshold.value == 104857600
    assert constraint.value == ".exe"
    assert profile.profile_version == "1"
    for model in COMMON_MODELS:
        for field in model.model_fields.values():
            assert_annotation_is_deeply_immutable(field.annotation)


def test_common_enums_have_exact_initial_values() -> None:
    assert tuple(RequirementLevel) == (
        RequirementLevel.REQUIRED,
        RequirementLevel.OPTIONAL,
    )
    assert tuple(SchemaCompatibilityPolicy) == (
        SchemaCompatibilityPolicy.EXACT_REVISION,
    )
