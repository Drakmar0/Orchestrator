from datetime import datetime, timedelta, timezone
from typing import Any, get_args, get_origin
from uuid import UUID

import pytest
from pydantic import ValidationError

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)


NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)
AUDIT_ID = UUID("00000000-0000-0000-0000-000000000701")
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000702")
WORKER_ID = UUID("00000000-0000-0000-0000-000000000703")
REPORT_ID = UUID("00000000-0000-0000-0000-000000000704")
DECISION_ID = UUID("00000000-0000-0000-0000-000000000705")
TRANSITION_ID = UUID("00000000-0000-0000-0000-000000000706")
CORRELATION_ID = UUID("00000000-0000-0000-0000-000000000707")
CAUSATION_ID = UUID("00000000-0000-0000-0000-000000000708")
VALID_DIGEST = "sha256:" + "a" * 64
CAPABILITY_ID = "runtime.python"
FORBIDDEN_ANNOTATIONS = {Any, object, dict, list, set}
FORBIDDEN_FIELD_NAMES = frozenset({
    "message", "detail", "error", "exception", "exception_text", "traceback",
    "stack_trace", "stdout", "stderr", "command", "raw_command", "path", "raw_path",
    "dsn", "secret", "payload", "metadata", "context",
})
GRANTED_PUBLICATION_FAILURE = (
    OperationalAuditEventType.READY_GATE_GRANTED_PUBLICATION_FAILED,
    OperationalAuditCode.GATE_GRANTED_EVENT_PUBLICATION_FAILED)
DENIED_PUBLICATION_FAILURE = (
    OperationalAuditEventType.READY_GATE_DENIED_PUBLICATION_FAILED,
    OperationalAuditCode.GATE_DENIED_EVENT_PUBLICATION_FAILED)
APPLIED_PERSISTENCE_FAILURE = (
    OperationalAuditEventType.READY_TRANSITION_APPLIED_PERSISTENCE_FAILED,
    OperationalAuditCode.TRANSITION_APPLIED_PERSISTENCE_FAILED)
GATE_EVENT_MATRIX = (
    (OperationalAuditEventType.READY_GATE_GRANTED, OperationalAuditCode.GATE_GRANTED),
    (OperationalAuditEventType.READY_GATE_DENIED,
     OperationalAuditCode.GATE_DENIED_REPORT_EXPIRED),
    (OperationalAuditEventType.READY_TRANSITION_APPLIED,
     OperationalAuditCode.TRANSITION_APPLIED),
    (OperationalAuditEventType.READY_TRANSITION_FAILED,
     OperationalAuditCode.TRANSITION_FAILED_EVENT_PUBLICATION),
    (OperationalAuditEventType.READY_TRANSITION_ABANDONED,
     OperationalAuditCode.TRANSITION_ABANDONED_RESTART_RECONCILIATION),
    GRANTED_PUBLICATION_FAILURE,
    DENIED_PUBLICATION_FAILURE,
    APPLIED_PERSISTENCE_FAILURE,
    (OperationalAuditEventType.RUNTIME_READY_PUBLICATION_FAILED,
     OperationalAuditCode.RUNTIME_READY_EVENT_PUBLICATION_FAILED),
)
NO_TRANSITION_EVENTS = (
    OperationalAuditEventType.READY_GATE_DENIED,
    OperationalAuditEventType.READY_GATE_DENIED_PUBLICATION_FAILED,
)


REVOCATION_EVENT_NAMES = ("CAPABILITY_REVOKED", "CAPABILITY_REVOCATION_CLEARED")


def is_capability_revocation_event(event_type: object) -> bool:
    """Task 14 adds CAPABILITY_REVOKED; resolve it lazily, never at import."""
    if event_type is OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED:
        return True
    revoked = getattr(OperationalAuditEventType, "CAPABILITY_REVOKED", None)
    return revoked is not None and event_type is revoked


def audit_record(
    *,
    event_type: OperationalAuditEventType = OperationalAuditEventType.READY_GATE_GRANTED,
    code: OperationalAuditCode = OperationalAuditCode.GATE_GRANTED,
    **overrides: object,
) -> OperationalAuditRecord:
    revocation = is_capability_revocation_event(event_type)
    no_transition = event_type in NO_TRANSITION_EVENTS
    fields: dict[str, object] = dict(
        audit_id=AUDIT_ID, event_type=event_type, code=code, occurred_at=NOW,
        system_identity_id=SYSTEM_ID, worker_id=WORKER_ID,
        report_id=None if revocation else REPORT_ID,
        decision_id=None if revocation else DECISION_ID,
        transition_id=None if revocation or no_transition else TRANSITION_ID,
        capability_id=CAPABILITY_ID if revocation else None,
        correlation_id=CORRELATION_ID, causation_id=CAUSATION_ID,
        evidence_reference=None if revocation else VALID_DIGEST,
        provenance=(ProvenanceEntry(key="source", value="test"),))
    fields.update(overrides)
    return OperationalAuditRecord(**fields)


def assert_annotation_is_deeply_immutable(annotation: object) -> None:
    origin = get_origin(annotation)
    assert annotation not in FORBIDDEN_ANNOTATIONS
    assert origin not in FORBIDDEN_ANNOTATIONS
    for argument in get_args(annotation):
        if argument is not type(None):
            assert_annotation_is_deeply_immutable(argument)


def test_audit_event_types_match_the_closed_taxonomy() -> None:
    assert {member.name: member.value for member in OperationalAuditEventType} == {
        "READY_GATE_GRANTED": "ready_gate.granted",
        "READY_GATE_DENIED": "ready_gate.denied",
        "READY_TRANSITION_APPLIED": "ready_transition.applied",
        "READY_TRANSITION_FAILED": "ready_transition.failed",
        "READY_TRANSITION_ABANDONED": "ready_transition.abandoned",
        "READY_GATE_GRANTED_PUBLICATION_FAILED": "ready_gate.granted.publication_failed",
        "READY_GATE_DENIED_PUBLICATION_FAILED": "ready_gate.denied.publication_failed",
        "READY_TRANSITION_APPLIED_PERSISTENCE_FAILED":
            "ready_transition.applied_persistence_failed",
        "RUNTIME_READY_PUBLICATION_FAILED": "runtime.ready.publication_failed",
        "CAPABILITY_REVOKED": "capability.revoked",
        "CAPABILITY_REVOCATION_CLEARED": "capability.revocation.cleared",
    }
    assert len(OperationalAuditEventType) == 11
    assert "READY_GATE_PUBLICATION_FAILED" not in OperationalAuditEventType.__members__


def test_audit_codes_match_the_closed_taxonomy() -> None:
    assert tuple(OperationalAuditCode) == tuple(OperationalAuditCode[name] for name in (
        "GATE_GRANTED",
        "GATE_DENIED_REPORT_EXPIRED", "GATE_DENIED_REPORT_IDENTITY_MISMATCH",
        "GATE_DENIED_REPORT_WORKER_MISMATCH", "GATE_DENIED_POLICY_VERSION_MISMATCH",
        "GATE_DENIED_REPORT_NOT_READY", "GATE_DENIED_INVALID_RUNTIME_STATE",
        "TRANSITION_APPLIED", "TRANSITION_FAILED_EVENT_PUBLICATION",
        "TRANSITION_ABANDONED_RESTART_RECONCILIATION",
        "GATE_GRANTED_EVENT_PUBLICATION_FAILED", "GATE_DENIED_EVENT_PUBLICATION_FAILED",
        "TRANSITION_APPLIED_PERSISTENCE_FAILED", "RUNTIME_READY_EVENT_PUBLICATION_FAILED",
        "CAPABILITY_REVOKED",
        "CAPABILITY_REVOCATION_CLEARED"))
    assert len(OperationalAuditCode) == 16
    for code in OperationalAuditCode:
        assert code.value == code.name
    assert "GATE_EVENT_PUBLICATION_FAILED" not in OperationalAuditCode.__members__


def test_audit_record_fields_and_order_are_exact_and_contain_no_boot_id() -> None:
    assert tuple(OperationalAuditRecord.model_fields) == (
        "audit_id", "event_type", "code", "occurred_at", "system_identity_id",
        "worker_id", "report_id", "decision_id", "transition_id", "capability_id",
        "correlation_id", "causation_id", "evidence_reference", "provenance")
    assert len(OperationalAuditRecord.model_fields) == 14
    assert "boot_id" not in OperationalAuditRecord.model_fields


def test_audit_record_has_no_open_payload_or_diagnostic_field() -> None:
    assert set(OperationalAuditRecord.model_fields).isdisjoint(FORBIDDEN_FIELD_NAMES)
    for field in OperationalAuditRecord.model_fields.values():
        assert_annotation_is_deeply_immutable(field.annotation)
    assert tuple(audit_record().model_dump()) == tuple(OperationalAuditRecord.model_fields)


def test_audit_occurred_at_requires_timezone_aware_utc() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        audit_record(occurred_at=datetime(2026, 9, 15, 12, 0))
    with pytest.raises(ValidationError, match="UTC"):
        audit_record(occurred_at=datetime(2026, 9, 15, 12, 0,
            tzinfo=timezone(timedelta(hours=-3))))

    assert audit_record(occurred_at=NOW).occurred_at == NOW


def test_audit_provenance_is_required_canonical_and_deduplicated() -> None:
    earlier = ProvenanceEntry(key="alpha", value=1)
    later = ProvenanceEntry(key="zeta", value=2)
    record = audit_record(provenance=(later, earlier, later))

    assert record.provenance == (earlier, later)
    assert isinstance(record.provenance, tuple)
    with pytest.raises(ValidationError, match="provenance"):
        audit_record(provenance=())
    with pytest.raises(ValidationError):
        record.provenance[0].key = "changed"
    with pytest.raises(ValidationError):
        record.provenance = (later,)


@pytest.mark.parametrize("reference", (
    "sha256:" + "A" * 64,
    "SHA256:" + "a" * 64,
    "sha256:" + "a" * 63,
    "sha256:" + "a" * 65,
    "md5:" + "a" * 64,
    "a" * 64,
    "/evidence/readiness-report.json",
    "https://example.test/evidence/1",
))
def test_evidence_reference_accepts_only_canonical_sha256(reference: str) -> None:
    with pytest.raises(ValidationError, match="sha256"):
        audit_record(evidence_reference=reference)

    assert audit_record(evidence_reference=VALID_DIGEST).evidence_reference == VALID_DIGEST
    assert len(VALID_DIGEST) == 71


def test_gate_audit_events_require_evidence_reference() -> None:
    with pytest.raises(ValidationError, match="evidence_reference"):
        audit_record(evidence_reference=None)


@pytest.mark.parametrize("capability_id", (
    "runtime.python", "os.windows", "local_storage.probe_result",
    "runtime.python.export",
))
def test_capability_id_accepts_normalized_provider_neutral_ids(capability_id: str) -> None:
    record = audit_record(
        event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
        code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED,
        capability_id=capability_id)

    assert record.capability_id == capability_id


@pytest.mark.parametrize("capability_id", (
    "", "runtime", "Runtime.Python", "runtime.Python", "runtime..python", "runtime.",
    ".python", "runtime.python.", "runtime.python-x", "runtime/python",
    "/usr/bin/python", "C:\\Python312\\python.exe", "0runtime.python",
))
def test_capability_id_rejects_malformed_or_path_like_values(capability_id: str) -> None:
    with pytest.raises(ValidationError, match="capability_id"):
        audit_record(event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
            code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED,
            capability_id=capability_id)


def test_capability_id_is_bounded_to_128_characters() -> None:
    accepted = "runtime." + "x" * 120
    assert len(accepted) == 128
    assert audit_record(event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
        code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED,
        capability_id=accepted).capability_id == accepted

    with pytest.raises(ValidationError, match="capability_id"):
        audit_record(event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
            code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED,
            capability_id="runtime." + "x" * 121)


def test_correlation_and_causation_ids_are_mandatory() -> None:
    for field in ("correlation_id", "causation_id"):
        with pytest.raises(ValidationError):
            audit_record(**{field: None})

    root = audit_record(causation_id=CORRELATION_ID)
    assert root.correlation_id == CORRELATION_ID
    assert root.causation_id == root.correlation_id


def test_audit_record_rejects_extra_fields_and_mutation() -> None:
    record = audit_record()

    for extra in ({"message": "boom"}, {"payload": {"raw": "value"}},
                  {"exception_text": "trace"}, {"path": "C:\\temp\\operational.log"},
                  {"metadata": {"k": "v"}}, {"stdout": "raw"}):
        with pytest.raises(ValidationError):
            audit_record(**extra)
    with pytest.raises(ValidationError):
        record.code = OperationalAuditCode.GATE_DENIED_REPORT_EXPIRED
    with pytest.raises(ValidationError):
        record.audit_id = CORRELATION_ID


@pytest.mark.parametrize("event_type,code", GATE_EVENT_MATRIX)
def test_gate_event_matrix_requires_its_identifiers(
    event_type: OperationalAuditEventType,
    code: OperationalAuditCode,
) -> None:
    record = audit_record(event_type=event_type, code=code)

    assert (record.report_id, record.decision_id) == (REPORT_ID, DECISION_ID)
    assert record.capability_id is None
    if event_type in NO_TRANSITION_EVENTS:
        assert record.transition_id is None
    else:
        assert record.transition_id == TRANSITION_ID

    for field in ("report_id", "decision_id", "evidence_reference"):
        with pytest.raises(ValidationError, match=field):
            audit_record(event_type=event_type, code=code, **{field: None})
    with pytest.raises(ValidationError, match="capability_id"):
        audit_record(event_type=event_type, code=code, capability_id=CAPABILITY_ID)


def test_denied_matrix_requires_report_and_decision_without_transition() -> None:
    denial_codes = tuple(code for code in OperationalAuditCode
        if code.name.startswith("GATE_DENIED_")
        and code is not OperationalAuditCode.GATE_DENIED_EVENT_PUBLICATION_FAILED)
    assert len(denial_codes) == 6

    for code in denial_codes:
        record = audit_record(event_type=OperationalAuditEventType.READY_GATE_DENIED,
            code=code)
        assert record.code is code
        assert record.transition_id is None

    with pytest.raises(ValidationError, match="transition_id"):
        audit_record(event_type=OperationalAuditEventType.READY_GATE_DENIED,
            code=OperationalAuditCode.GATE_DENIED_REPORT_EXPIRED,
            transition_id=TRANSITION_ID)


def test_durable_transition_events_require_transition_id() -> None:
    for event_type, code in GATE_EVENT_MATRIX:
        if event_type in NO_TRANSITION_EVENTS:
            continue
        with pytest.raises(ValidationError, match="transition_id"):
            audit_record(event_type=event_type, code=code, transition_id=None)


def test_capability_revocation_cleared_requires_only_capability_id() -> None:
    record = audit_record(event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
        code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED)

    assert record.capability_id == CAPABILITY_ID
    assert (record.report_id, record.decision_id, record.transition_id) == (None, None, None)
    assert record.evidence_reference is None
    with pytest.raises(ValidationError, match="evidence_reference"):
        audit_record(event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
            code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED,
            evidence_reference=VALID_DIGEST)

    with pytest.raises(ValidationError, match="capability_id"):
        audit_record(event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
            code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED, capability_id=None)
    for field, value in (("report_id", REPORT_ID), ("decision_id", DECISION_ID),
                         ("transition_id", TRANSITION_ID)):
        with pytest.raises(ValidationError, match=field):
            audit_record(event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
                code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED, **{field: value})


def test_event_type_and_code_must_match_the_closed_matrix() -> None:
    with pytest.raises(ValidationError, match="code"):
        audit_record(event_type=OperationalAuditEventType.READY_GATE_GRANTED,
            code=OperationalAuditCode.GATE_DENIED_REPORT_EXPIRED)
    with pytest.raises(ValidationError, match="code"):
        audit_record(event_type=OperationalAuditEventType.READY_TRANSITION_APPLIED,
            code=OperationalAuditCode.TRANSITION_FAILED_EVENT_PUBLICATION)
    with pytest.raises(ValidationError, match="code"):
        audit_record(event_type=OperationalAuditEventType.RUNTIME_READY_PUBLICATION_FAILED,
            code=OperationalAuditCode.GATE_GRANTED)
    with pytest.raises(ValidationError, match="code"):
        audit_record(event_type=OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
            code=OperationalAuditCode.GATE_GRANTED)
    with pytest.raises(ValidationError):
        audit_record(event_type="ready_gate.approved")
    with pytest.raises(ValidationError):
        audit_record(code="GATE_APPROVED")


def test_exact_enum_values_are_accepted_without_free_form_strings() -> None:
    record = audit_record(event_type="ready_gate.granted", code="GATE_GRANTED")

    assert record.event_type is OperationalAuditEventType.READY_GATE_GRANTED
    assert record.code is OperationalAuditCode.GATE_GRANTED
    assert record.model_dump(mode="json")["event_type"] == "ready_gate.granted"


def test_publication_incidents_carry_no_fault_description_surface() -> None:
    granted_incident = audit_record(event_type=GRANTED_PUBLICATION_FAILURE[0],
        code=GRANTED_PUBLICATION_FAILURE[1])
    denied_incident = audit_record(event_type=DENIED_PUBLICATION_FAILURE[0],
        code=DENIED_PUBLICATION_FAILURE[1])
    persistence_incident = audit_record(event_type=APPLIED_PERSISTENCE_FAILURE[0],
        code=APPLIED_PERSISTENCE_FAILURE[1], causation_id=TRANSITION_ID)
    ready_incident = audit_record(
        event_type=OperationalAuditEventType.RUNTIME_READY_PUBLICATION_FAILED,
        code=OperationalAuditCode.RUNTIME_READY_EVENT_PUBLICATION_FAILED)

    assert granted_incident.transition_id == TRANSITION_ID
    assert denied_incident.transition_id is None
    assert persistence_incident.transition_id == TRANSITION_ID
    assert ready_incident.transition_id == TRANSITION_ID
    for incident in (granted_incident, denied_incident, persistence_incident,
                     ready_incident):
        assert set(incident.model_dump()).isdisjoint(FORBIDDEN_FIELD_NAMES)
        assert set(incident.model_dump()).issubset(OperationalAuditRecord.model_fields)


def test_granted_publication_failure_requires_transition_and_exact_code() -> None:
    event_type, code = GRANTED_PUBLICATION_FAILURE
    record = audit_record(event_type=event_type, code=code)

    assert record.event_type is event_type
    assert record.code is code
    assert (record.report_id, record.decision_id, record.transition_id) == (
        REPORT_ID, DECISION_ID, TRANSITION_ID)
    assert record.capability_id is None
    assert record.evidence_reference == VALID_DIGEST

    with pytest.raises(ValidationError, match="transition_id"):
        audit_record(event_type=event_type, code=code, transition_id=None)
    with pytest.raises(ValidationError, match="capability_id"):
        audit_record(event_type=event_type, code=code, capability_id=CAPABILITY_ID)


def test_denied_publication_failure_forbids_transition_and_exact_code() -> None:
    event_type, code = DENIED_PUBLICATION_FAILURE
    record = audit_record(event_type=event_type, code=code)

    assert record.event_type is event_type
    assert record.code is code
    assert (record.report_id, record.decision_id) == (REPORT_ID, DECISION_ID)
    assert record.transition_id is None
    assert record.capability_id is None
    assert record.evidence_reference == VALID_DIGEST

    with pytest.raises(ValidationError, match="transition_id"):
        audit_record(event_type=event_type, code=code, transition_id=TRANSITION_ID)
    with pytest.raises(ValidationError, match="capability_id"):
        audit_record(event_type=event_type, code=code, capability_id=CAPABILITY_ID)


def test_applied_persistence_failure_requires_transition_and_exact_code() -> None:
    event_type, code = APPLIED_PERSISTENCE_FAILURE
    record = audit_record(event_type=event_type, code=code,
        causation_id=TRANSITION_ID)

    assert record.event_type is event_type
    assert record.code is code
    assert (record.report_id, record.decision_id, record.transition_id) == (
        REPORT_ID, DECISION_ID, TRANSITION_ID)
    assert record.capability_id is None
    assert record.evidence_reference == VALID_DIGEST
    assert record.causation_id == TRANSITION_ID

    with pytest.raises(ValidationError, match="transition_id"):
        audit_record(event_type=event_type, code=code, transition_id=None)
    with pytest.raises(ValidationError, match="capability_id"):
        audit_record(event_type=event_type, code=code, capability_id=CAPABILITY_ID)


@pytest.mark.parametrize("event_type,code", (
    GRANTED_PUBLICATION_FAILURE, DENIED_PUBLICATION_FAILURE,
    APPLIED_PERSISTENCE_FAILURE,
))
def test_new_incident_events_accept_only_their_canonical_code(
    event_type: OperationalAuditEventType,
    code: OperationalAuditCode,
) -> None:
    for other in OperationalAuditCode:
        if other is code:
            continue
        with pytest.raises(ValidationError, match="code"):
            audit_record(event_type=event_type, code=other)


def test_capability_revoked_pins_the_exact_event_and_code_values() -> None:
    assert OperationalAuditEventType.CAPABILITY_REVOKED == "capability.revoked"
    assert OperationalAuditCode.CAPABILITY_REVOKED == "CAPABILITY_REVOKED"
    assert OperationalAuditEventType.CAPABILITY_REVOKED.name == "CAPABILITY_REVOKED"
    assert OperationalAuditCode.CAPABILITY_REVOKED.value == "CAPABILITY_REVOKED"


@pytest.mark.parametrize("event_name", REVOCATION_EVENT_NAMES)
def test_capability_revocation_events_require_capability_id_only(
    event_name: str,
) -> None:
    event_type = getattr(OperationalAuditEventType, event_name)
    code = getattr(OperationalAuditCode, event_name)
    record = audit_record(event_type=event_type, code=code)

    assert record.event_type is event_type
    assert record.code is code
    assert record.capability_id == CAPABILITY_ID
    assert (record.report_id, record.decision_id, record.transition_id) == (
        None, None, None)
    assert record.evidence_reference is None
    assert record.correlation_id == CORRELATION_ID
    assert record.causation_id == CAUSATION_ID

    with pytest.raises(ValidationError, match="capability_id"):
        audit_record(event_type=event_type, code=code, capability_id=None)
    for field, value in (("report_id", REPORT_ID), ("decision_id", DECISION_ID),
                         ("transition_id", TRANSITION_ID)):
        with pytest.raises(ValidationError, match=field):
            audit_record(event_type=event_type, code=code, **{field: value})



@pytest.mark.parametrize("event_name", REVOCATION_EVENT_NAMES)
def test_capability_revocation_events_require_evidence_reference_none(
    event_name: str,
) -> None:
    event_type = getattr(OperationalAuditEventType, event_name)
    code = getattr(OperationalAuditCode, event_name)

    assert audit_record(event_type=event_type, code=code).evidence_reference is None
    for reference in (VALID_DIGEST, "/evidence/revocation.json",
                      "https://example.test/evidence/1"):
        with pytest.raises(ValidationError, match="evidence_reference"):
            audit_record(event_type=event_type, code=code,
                         evidence_reference=reference)


@pytest.mark.parametrize("event_name", REVOCATION_EVENT_NAMES)
def test_capability_revocation_events_accept_only_their_canonical_pair(
    event_name: str,
) -> None:
    event_type = getattr(OperationalAuditEventType, event_name)
    code = getattr(OperationalAuditCode, event_name)

    for other in OperationalAuditCode:
        if other is code:
            continue
        with pytest.raises(ValidationError, match="code"):
            audit_record(event_type=event_type, code=other)
    for other_event in OperationalAuditEventType:
        if other_event is event_type:
            continue
        with pytest.raises(ValidationError, match="code"):
            audit_record(event_type=other_event, code=code)


@pytest.mark.parametrize("event_name", REVOCATION_EVENT_NAMES)
def test_capability_revocation_events_require_non_null_correlation_and_causation(
    event_name: str,
) -> None:
    event_type = getattr(OperationalAuditEventType, event_name)
    code = getattr(OperationalAuditCode, event_name)

    for field in ("correlation_id", "causation_id"):
        with pytest.raises(ValidationError):
            audit_record(event_type=event_type, code=code, **{field: None})

    root = audit_record(event_type=event_type, code=code, causation_id=CORRELATION_ID)
    assert root.causation_id == CORRELATION_ID
    assert root.causation_id is not None


@pytest.mark.parametrize("event_name", REVOCATION_EVENT_NAMES)
def test_capability_revocation_events_stay_sanitized_and_immutable(
    event_name: str,
) -> None:
    event_type = getattr(OperationalAuditEventType, event_name)
    code = getattr(OperationalAuditCode, event_name)
    record = audit_record(event_type=event_type, code=code)

    assert set(record.model_dump()).isdisjoint(FORBIDDEN_FIELD_NAMES)
    assert set(record.model_dump()).issubset(OperationalAuditRecord.model_fields)
    assert all(record.model_dump()[name] is None for name in
               ("report_id", "decision_id", "transition_id", "evidence_reference"))
    with pytest.raises(ValidationError):
        record.code = OperationalAuditCode.GATE_GRANTED
    with pytest.raises(ValidationError):
        record.capability_id = "runtime.node"
    with pytest.raises(ValidationError):
        record.causation_id = None
