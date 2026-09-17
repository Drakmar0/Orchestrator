from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from pydantic import ValidationError

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.contracts.system import SystemState
from orchestrator.operational.contracts.ready_gate import (
    GateDenialCode,
    ReadyGateDecision,
    ReadyGateOutcome,
    ReadyTransitionFailureCode,
    ReadyTransitionRecord,
    ReadyTransitionStatus,
)


NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)
DECISION_ID = UUID("00000000-0000-0000-0000-000000000601")
REPORT_ID = UUID("00000000-0000-0000-0000-000000000602")
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000603")
WORKER_ID = UUID("00000000-0000-0000-0000-000000000604")
TRANSITION_ID = UUID("00000000-0000-0000-0000-000000000605")
EVIDENCE_REFERENCE = "sha256:" + "a" * 64
PROVENANCE = (ProvenanceEntry(key="source", value="test"),)


def gate_decision(
    *,
    outcome: ReadyGateOutcome = ReadyGateOutcome.GRANTED,
    reason_codes: tuple[GateDenialCode, ...] = (),
    **overrides: object,
) -> ReadyGateDecision:
    fields: dict[str, object] = dict(
        decision_id=DECISION_ID, report_id=REPORT_ID, system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID, outcome=outcome, decided_at=NOW, policy_version="1",
        operational_profile_id="x13-windows-local-v0.1-c",
        operational_profile_version="1", reason_codes=reason_codes,
        evidence_reference=EVIDENCE_REFERENCE, provenance=PROVENANCE)
    fields.update(overrides)
    return ReadyGateDecision(**fields)


def transition_record(
    *,
    status: ReadyTransitionStatus = ReadyTransitionStatus.PENDING,
    **overrides: object,
) -> ReadyTransitionRecord:
    fields: dict[str, object] = dict(
        transition_id=TRANSITION_ID, decision_id=DECISION_ID, report_id=REPORT_ID,
        from_state=SystemState.INITIALIZING, to_state=SystemState.READY, status=status,
        created_at=NOW, updated_at=NOW, failure_code=None, revision=1,
        provenance=PROVENANCE)
    fields.update(overrides)
    return ReadyTransitionRecord(**fields)


def test_gate_enums_have_exact_declared_values() -> None:
    assert tuple(ReadyGateOutcome) == (ReadyGateOutcome.GRANTED, ReadyGateOutcome.DENIED)
    assert tuple(GateDenialCode) == tuple(GateDenialCode[name] for name in (
        "REPORT_EXPIRED", "REPORT_IDENTITY_MISMATCH", "REPORT_WORKER_MISMATCH",
        "POLICY_VERSION_MISMATCH", "REPORT_NOT_READY", "INVALID_RUNTIME_STATE"))
    assert tuple(ReadyTransitionStatus) == tuple(ReadyTransitionStatus[name] for name in
        ("PENDING", "APPLIED", "FAILED", "ABANDONED"))
    assert tuple(ReadyTransitionFailureCode) == tuple(ReadyTransitionFailureCode[name] for name in
        ("GRANTED_EVENT_PUBLICATION_FAILED", "STATE_TRANSITION_FAILED",
         "PENDING_FROM_PREVIOUS_BOOT"))
    for code in GateDenialCode:
        assert code.value == code.name
    for status in ReadyTransitionStatus:
        assert status.value == status.name


def test_gate_contract_fields_match_spec_order() -> None:
    assert tuple(ReadyGateDecision.model_fields) == (
        "decision_id", "report_id", "system_identity_id", "worker_id", "outcome",
        "decided_at", "policy_version", "operational_profile_id",
        "operational_profile_version", "reason_codes", "evidence_reference", "provenance")
    assert tuple(ReadyTransitionRecord.model_fields) == (
        "transition_id", "decision_id", "report_id", "from_state", "to_state", "status",
        "created_at", "updated_at", "failure_code", "revision", "provenance")


def test_granted_decision_has_no_reasons_and_denied_requires_them() -> None:
    assert gate_decision(outcome=ReadyGateOutcome.GRANTED, reason_codes=()).reason_codes == ()

    with pytest.raises(ValidationError, match="reason_codes"):
        gate_decision(outcome=ReadyGateOutcome.GRANTED,
            reason_codes=(GateDenialCode.REPORT_EXPIRED,))
    with pytest.raises(ValidationError, match="reason_codes"):
        gate_decision(outcome=ReadyGateOutcome.DENIED, reason_codes=())
    assert gate_decision(outcome=ReadyGateOutcome.DENIED,
        reason_codes=(GateDenialCode.INVALID_RUNTIME_STATE,)).outcome is ReadyGateOutcome.DENIED


def test_denied_reason_codes_are_canonical_and_unique() -> None:
    decision = gate_decision(outcome=ReadyGateOutcome.DENIED, reason_codes=(
        GateDenialCode.REPORT_NOT_READY, GateDenialCode.REPORT_EXPIRED,
        GateDenialCode.POLICY_VERSION_MISMATCH))

    assert decision.reason_codes == (
        GateDenialCode.REPORT_EXPIRED, GateDenialCode.POLICY_VERSION_MISMATCH,
        GateDenialCode.REPORT_NOT_READY)
    with pytest.raises(ValidationError, match="duplicate"):
        gate_decision(outcome=ReadyGateOutcome.DENIED, reason_codes=(
            GateDenialCode.REPORT_EXPIRED, GateDenialCode.REPORT_EXPIRED))


def test_gate_decision_timestamps_require_utc() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        gate_decision(decided_at=datetime(2026, 9, 15, 12, 0))
    with pytest.raises(ValidationError, match="UTC"):
        gate_decision(decided_at=datetime(2026, 9, 15, 12, 0,
            tzinfo=timezone(timedelta(hours=-3))))

    assert gate_decision().decided_at == NOW


@pytest.mark.parametrize("digest", (
    "sha256:" + "A" * 64,
    "SHA256:" + "a" * 64,
    "sha256:" + "a" * 63,
    "sha256:" + "a" * 65,
    "md5:" + "a" * 64,
    "a" * 64,
    "/reports/readiness.json",
    "https://example.test/reports/1",
))
def test_decision_evidence_reference_requires_canonical_sha256(digest: str) -> None:
    with pytest.raises(ValidationError, match="sha256"):
        gate_decision(evidence_reference=digest)

    assert gate_decision(evidence_reference=EVIDENCE_REFERENCE).evidence_reference == (
        EVIDENCE_REFERENCE)
    assert len(EVIDENCE_REFERENCE) == 71
    with pytest.raises(ValidationError):
        gate_decision(evidence_reference=None)


def test_decision_provenance_is_canonical_and_deeply_immutable() -> None:
    earlier = ProvenanceEntry(key="alpha", value=1)
    later = ProvenanceEntry(key="zeta", value=2)
    decision = gate_decision(provenance=(later, earlier))

    assert decision.provenance == (earlier, later)
    assert isinstance(decision.provenance, tuple)
    with pytest.raises(ValidationError):
        decision.provenance[0].key = "changed"
    with pytest.raises(ValidationError):
        decision.reason_codes = (GateDenialCode.REPORT_EXPIRED,)


def test_decision_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        gate_decision(primary_reason_code="REPORT_EXPIRED")
    with pytest.raises(ValidationError):
        gate_decision(message="not allowed")


def test_transition_record_only_represents_initializing_to_ready() -> None:
    assert transition_record().from_state is SystemState.INITIALIZING
    assert transition_record().to_state is SystemState.READY

    for from_state, to_state in (
        (SystemState.CREATED, SystemState.READY),
        (SystemState.INITIALIZING, SystemState.DEGRADED),
        (SystemState.READY, SystemState.READY),
        (SystemState.INITIALIZING, SystemState.FAILED),
    ):
        with pytest.raises(ValidationError, match="INITIALIZING"):
            transition_record(from_state=from_state, to_state=to_state)


def test_transition_record_status_controls_failure_code() -> None:
    for status in (ReadyTransitionStatus.PENDING, ReadyTransitionStatus.APPLIED):
        assert transition_record(status=status).failure_code is None
        with pytest.raises(ValidationError, match="failure_code"):
            transition_record(status=status,
                failure_code=ReadyTransitionFailureCode.STATE_TRANSITION_FAILED)

    for failure_code in (ReadyTransitionFailureCode.GRANTED_EVENT_PUBLICATION_FAILED,
                         ReadyTransitionFailureCode.STATE_TRANSITION_FAILED):
        assert transition_record(status=ReadyTransitionStatus.FAILED,
            failure_code=failure_code).failure_code is failure_code
    with pytest.raises(ValidationError, match="failure_code"):
        transition_record(status=ReadyTransitionStatus.FAILED)
    with pytest.raises(ValidationError, match="failure_code"):
        transition_record(status=ReadyTransitionStatus.FAILED,
            failure_code=ReadyTransitionFailureCode.PENDING_FROM_PREVIOUS_BOOT)

    assert transition_record(status=ReadyTransitionStatus.ABANDONED,
        failure_code=ReadyTransitionFailureCode.PENDING_FROM_PREVIOUS_BOOT).status is (
            ReadyTransitionStatus.ABANDONED)
    with pytest.raises(ValidationError, match="failure_code"):
        transition_record(status=ReadyTransitionStatus.ABANDONED)
    with pytest.raises(ValidationError, match="failure_code"):
        transition_record(status=ReadyTransitionStatus.ABANDONED,
            failure_code=ReadyTransitionFailureCode.STATE_TRANSITION_FAILED)


def test_transition_record_requires_positive_revision_and_monotonic_updated_at() -> None:
    for revision in (0, -1):
        with pytest.raises(ValidationError):
            transition_record(revision=revision)

    updated = transition_record(status=ReadyTransitionStatus.APPLIED, revision=2,
        updated_at=NOW + timedelta(seconds=1))
    assert updated.revision == 2
    assert updated.updated_at > updated.created_at
    with pytest.raises(ValidationError, match="updated_at"):
        transition_record(status=ReadyTransitionStatus.APPLIED, revision=2,
            updated_at=NOW - timedelta(seconds=1))


def test_transition_record_timestamps_require_utc() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        transition_record(created_at=datetime(2026, 9, 15, 12, 0))
    with pytest.raises(ValidationError, match="UTC"):
        transition_record(updated_at=datetime(2026, 9, 15, 12, 0,
            tzinfo=timezone(timedelta(hours=2))))


def test_terminal_transition_records_are_immutable_snapshots() -> None:
    applied = transition_record(status=ReadyTransitionStatus.APPLIED)

    with pytest.raises(ValidationError):
        applied.status = ReadyTransitionStatus.PENDING
    with pytest.raises(ValidationError):
        applied.revision = 3
    with pytest.raises(ValidationError):
        transition_record(status=ReadyTransitionStatus.APPLIED, extra_revision=2)


def test_transition_record_provenance_matches_decision_convention() -> None:
    record = transition_record(provenance=(
        ProvenanceEntry(key="zeta", value=2), ProvenanceEntry(key="alpha", value=1)))

    assert tuple(entry.key for entry in record.provenance) == ("alpha", "zeta")
    with pytest.raises(ValidationError):
        record.provenance[0].value = 3