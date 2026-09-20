"""Task 8 port and contract tests.

Run RED first when port modules are absent, then GREEN once the approved
orchestrator.operational.ports modules exist.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from dataclasses import FrozenInstanceError

from orchestrator.operational.contracts.audit import OperationalAuditRecord
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityAssessment,
    CapabilityRecord,
    CapabilityRecordStatus,
    CapabilityFailureCode,
)
from orchestrator.operational.contracts.qualification import (
    ProbeDefinition,
    ProbeOutcome,
    ProbeSafetyClass,
    ProbeType,
    QualificationRun,
    QualificationRunStatus,
)
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessPolicy,
    OperationalReadinessReport,
    OperationalReadinessStatus,
    ReadinessCheck,
    ReadinessCheckStatus,
    ReadinessEvaluationFailureCode,
    ReadinessFailureCode,
    ReadinessEvaluationRecord,
    ReadinessEvaluationStatus,
)
from orchestrator.operational.contracts.ready_gate import (
    ReadyGateDecision,
    ReadyTransitionRecord,
)
from orchestrator.operational.contracts.common import (
    EvidenceEntry,
    Sha256Digest,
    ProfileReference,
    RequirementLevel,
    SchemaCompatibilityPolicy,
    ThresholdEntry,
    ProviderConstraint,
)
from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.ports.persistence import (
    CapabilityKey,
    CapabilityRepository,
    ClaimUnavailableError,
    OperationalAuditRepository,
    OperationalPersistenceError,
    OperationalUnitOfWork,
    OperationalUnitOfWorkFactory,
    OptimisticConcurrencyError,
    AppendOnlyConflictError,
    ProbeRunner,
    QualificationRepository,
    ReadinessRepository,
    ReadyGateRepository,
    SchemaRevisionReader,
    FakeCapabilityRepository,
)
from orchestrator.operational.ports.probes import ProbeRunner as ProbeRunnerPort
from orchestrator.operational.ports.schema import SchemaRevisionReader as SchemaRevisionReaderPort
from orchestrator.operational.ports.secrets import SecretResolver
from orchestrator.operational.ports import (
    CapabilityKey as PortsCapabilityKey,
    OperationalPersistenceError as PortsOperationalPersistenceError,
    OptimisticConcurrencyError as PortsOptimisticConcurrencyError,
    ClaimUnavailableError as PortsClaimUnavailableError,
    AppendOnlyConflictError as PortsAppendOnlyConflictError,
    OperationalUnitOfWork as PortsOperationalUnitOfWork,
    OperationalUnitOfWorkFactory as PortsOperationalUnitOfWorkFactory,
    ProbeRunner as PortsProbeRunner,
    SchemaRevisionReader as PortsSchemaRevisionReader,
)

UTC_NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000101")
CAPABILITY_ID = "runtime.python"
PROVIDER_REFERENCE_LITERAL = "sha256:" + "a" * 64


@pytest.fixture
def probe_definition() -> ProbeDefinition:
    return ProbeDefinition(
        probe_id="runtime.python.presence",
        capability_id=CAPABILITY_ID,
        probe_type=ProbeType.PRESENCE,
        safety_class=ProbeSafetyClass.SAFE_READ_ONLY,
        command_id="python.presence",
        timeout_seconds=5,
        max_output_bytes=4096,
        working_directory_policy="orchestrator_data",
        environment_policy="minimal_allowlist",
    )


def test_capability_key_immutability_and_equality() -> None:
    key_a = CapabilityKey(worker_id=WORKER_ID, capability_id=CAPABILITY_ID, provider_reference=PROVIDER_REFERENCE_LITERAL)
    key_b = CapabilityKey(worker_id=WORKER_ID, capability_id=CAPABILITY_ID, provider_reference=PROVIDER_REFERENCE_LITERAL)
    key_c = CapabilityKey(worker_id=WORKER_ID, capability_id="runtime.git", provider_reference=PROVIDER_REFERENCE_LITERAL)

    assert key_a == key_b
    assert key_a != key_c
    assert hash(key_a) == hash(key_b)

    # Frozen dataclass prevents mutation through normal attribute access.
    with pytest.raises(FrozenInstanceError, match="cannot assign to field"):
        key_a.capability_id = "runtime.git"


def test_capability_key_rejects_empty_capability_id() -> None:
    with pytest.raises(ValueError, match="capability_id must not be empty"):
        CapabilityKey(worker_id=WORKER_ID, capability_id="", provider_reference=PROVIDER_REFERENCE_LITERAL)


def test_capability_key_rejects_empty_provider_reference() -> None:
    with pytest.raises(ValueError, match="provider_reference must not be empty"):
        CapabilityKey(worker_id=WORKER_ID, capability_id=CAPABILITY_ID, provider_reference="")


def test_fake_capability_repository_put_requires_expected_revision() -> None:
    record = CapabilityRecord(
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        status=CapabilityRecordStatus.UNAVAILABLE,
        provider_reference=PROVIDER_REFERENCE_LITERAL,
        provider_fingerprint="fingerprints-are-optional-but-here",
        observed_at=UTC_NOW,
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=None,
        worker_fingerprint="worker-fingerprint",
        evidence=(),
        failure_code=CapabilityFailureCode.OBSERVATION_INCOMPLETE,
        revision=1,
        provenance=(ProvenanceEntry(key="source", value="ingestion"),),
    )

    repository = FakeCapabilityRepository((record,))
    updated = repository.put(record.model_copy(update={"revision": 1}), expected_revision=1)
    assert updated.revision == 2

    with pytest.raises(OptimisticConcurrencyError):
        repository.put(record.model_copy(update={"revision": 1}), expected_revision=99)


def test_fake_capability_repository_duplicate_assessment_with_different_result_raises() -> None:
    assessment = CapabilityAssessment(
        assessment_id=UUID("00000000-0000-0000-0000-000000000402"),
        qualification_run_id=UUID("00000000-0000-0000-0000-000000000301"),
        capability_id=CAPABILITY_ID,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER_REFERENCE_LITERAL,
        profile_version="1",
        previous_status=CapabilityRecordStatus.QUALIFIED,
        resulting_status=CapabilityRecordStatus.DEGRADED,
        assessed_at=UTC_NOW,
        valid_until=None,
        probe_result_ids=(),
        failure_code=CapabilityFailureCode.QUALIFICATION_DEGRADED,
        evidence=(),
        provenance=(ProvenanceEntry(key="source", value="qualification"),),
    )
    repository = FakeCapabilityRepository(())
    assert repository.add_assessment(assessment) == assessment
    conflicting = assessment.model_copy(update={"resulting_status": CapabilityRecordStatus.QUALIFIED})
    assert conflicting.resulting_status is CapabilityRecordStatus.QUALIFIED
    with pytest.raises(AppendOnlyConflictError):
        _ = repository.add_assessment(conflicting)
