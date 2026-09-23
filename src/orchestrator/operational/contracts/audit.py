"""Immutable append-only contract for sanitized operational audit records.

`OperationalAuditRecord` is a generic operational audit fact, not a READY-gate
record: V0.1-C uses it for gate decisions, transition outcomes, publication
incidents, and administrative capability revocation clearing. It is never the
source of truth for any state; `ReadyGateDecision`, `ReadyTransitionRecord`,
`OperationalReadinessReport`, and the Capability Registry keep that authority.
The record is safe primarily because its field structure is closed: there is no
free-form code, no open payload, and no field that could carry exception text,
raw EventBus payloads, paths, commands, DSNs, or secrets.
"""

import json
import re
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import field_validator, model_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.common import (
    Sha256Digest,
    require_utc_datetime,
)


_CAPABILITY_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_MAX_CAPABILITY_ID_LENGTH = 128


class OperationalAuditEventType(StrEnum):
    READY_GATE_GRANTED = "ready_gate.granted"
    READY_GATE_DENIED = "ready_gate.denied"
    READY_TRANSITION_APPLIED = "ready_transition.applied"
    READY_TRANSITION_FAILED = "ready_transition.failed"
    READY_TRANSITION_ABANDONED = "ready_transition.abandoned"
    READY_GATE_GRANTED_PUBLICATION_FAILED = "ready_gate.granted.publication_failed"
    READY_GATE_DENIED_PUBLICATION_FAILED = "ready_gate.denied.publication_failed"
    READY_TRANSITION_APPLIED_PERSISTENCE_FAILED = (
        "ready_transition.applied_persistence_failed"
    )
    RUNTIME_READY_PUBLICATION_FAILED = "runtime.ready.publication_failed"
    CAPABILITY_REVOKED = "capability.revoked"
    CAPABILITY_REVOCATION_CLEARED = "capability.revocation.cleared"


class OperationalAuditCode(StrEnum):
    GATE_GRANTED = "GATE_GRANTED"
    GATE_DENIED_REPORT_EXPIRED = "GATE_DENIED_REPORT_EXPIRED"
    GATE_DENIED_REPORT_IDENTITY_MISMATCH = "GATE_DENIED_REPORT_IDENTITY_MISMATCH"
    GATE_DENIED_REPORT_WORKER_MISMATCH = "GATE_DENIED_REPORT_WORKER_MISMATCH"
    GATE_DENIED_POLICY_VERSION_MISMATCH = "GATE_DENIED_POLICY_VERSION_MISMATCH"
    GATE_DENIED_REPORT_NOT_READY = "GATE_DENIED_REPORT_NOT_READY"
    GATE_DENIED_INVALID_RUNTIME_STATE = "GATE_DENIED_INVALID_RUNTIME_STATE"
    TRANSITION_APPLIED = "TRANSITION_APPLIED"
    TRANSITION_FAILED_EVENT_PUBLICATION = "TRANSITION_FAILED_EVENT_PUBLICATION"
    TRANSITION_ABANDONED_RESTART_RECONCILIATION = (
        "TRANSITION_ABANDONED_RESTART_RECONCILIATION"
    )
    GATE_GRANTED_EVENT_PUBLICATION_FAILED = "GATE_GRANTED_EVENT_PUBLICATION_FAILED"
    GATE_DENIED_EVENT_PUBLICATION_FAILED = "GATE_DENIED_EVENT_PUBLICATION_FAILED"
    TRANSITION_APPLIED_PERSISTENCE_FAILED = "TRANSITION_APPLIED_PERSISTENCE_FAILED"
    RUNTIME_READY_EVENT_PUBLICATION_FAILED = "RUNTIME_READY_EVENT_PUBLICATION_FAILED"
    CAPABILITY_REVOKED = "CAPABILITY_REVOKED"
    CAPABILITY_REVOCATION_CLEARED = "CAPABILITY_REVOCATION_CLEARED"


_DENIAL_CODES = frozenset(
    {
        OperationalAuditCode.GATE_DENIED_REPORT_EXPIRED,
        OperationalAuditCode.GATE_DENIED_REPORT_IDENTITY_MISMATCH,
        OperationalAuditCode.GATE_DENIED_REPORT_WORKER_MISMATCH,
        OperationalAuditCode.GATE_DENIED_POLICY_VERSION_MISMATCH,
        OperationalAuditCode.GATE_DENIED_REPORT_NOT_READY,
        OperationalAuditCode.GATE_DENIED_INVALID_RUNTIME_STATE,
    },
)

_CODES_BY_EVENT_TYPE = {
    OperationalAuditEventType.READY_GATE_GRANTED: frozenset(
        {OperationalAuditCode.GATE_GRANTED},
    ),
    OperationalAuditEventType.READY_GATE_DENIED: _DENIAL_CODES,
    OperationalAuditEventType.READY_TRANSITION_APPLIED: frozenset(
        {OperationalAuditCode.TRANSITION_APPLIED},
    ),
    OperationalAuditEventType.READY_TRANSITION_FAILED: frozenset(
        {OperationalAuditCode.TRANSITION_FAILED_EVENT_PUBLICATION},
    ),
    OperationalAuditEventType.READY_TRANSITION_ABANDONED: frozenset(
        {OperationalAuditCode.TRANSITION_ABANDONED_RESTART_RECONCILIATION},
    ),
    OperationalAuditEventType.READY_GATE_GRANTED_PUBLICATION_FAILED: frozenset(
        {OperationalAuditCode.GATE_GRANTED_EVENT_PUBLICATION_FAILED},
    ),
    OperationalAuditEventType.READY_GATE_DENIED_PUBLICATION_FAILED: frozenset(
        {OperationalAuditCode.GATE_DENIED_EVENT_PUBLICATION_FAILED},
    ),
    OperationalAuditEventType.READY_TRANSITION_APPLIED_PERSISTENCE_FAILED: frozenset(
        {OperationalAuditCode.TRANSITION_APPLIED_PERSISTENCE_FAILED},
    ),
    OperationalAuditEventType.RUNTIME_READY_PUBLICATION_FAILED: frozenset(
        {OperationalAuditCode.RUNTIME_READY_EVENT_PUBLICATION_FAILED},
    ),
    OperationalAuditEventType.CAPABILITY_REVOKED: frozenset(
        {OperationalAuditCode.CAPABILITY_REVOKED},
    ),
    OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED: frozenset(
        {OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED},
    ),
}

# Administrative capability events: the capability is the sole subject, they
# carry no gate identifiers, and they never reference an evidence artifact.
_CAPABILITY_ADMIN_EVENTS = frozenset(
    {
        OperationalAuditEventType.CAPABILITY_REVOKED,
        OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED,
    },
)


def _canonical_provenance_key(entry: ProvenanceEntry) -> str:
    return json.dumps(
        entry.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _canonical_provenance(
    entries: tuple[ProvenanceEntry, ...],
) -> tuple[ProvenanceEntry, ...]:
    """Require a non-empty, deduplicated, canonically ordered provenance."""
    if not entries:
        raise ValueError("provenance must not be empty")
    by_canonical_json = {_canonical_provenance_key(entry): entry for entry in entries}
    return tuple(by_canonical_json[key] for key in sorted(by_canonical_json))


def _validate_capability_id(value: str | None) -> str | None:
    if value is None:
        return None
    if (
        len(value) > _MAX_CAPABILITY_ID_LENGTH
        or _CAPABILITY_ID.fullmatch(value) is None
    ):
        raise ValueError(
            "capability_id must be a normalized provider-neutral identifier",
        )
    return value


class OperationalAuditRecord(ContractModel):
    """Append-only audit fact: IDs, typed code, evidence reference, provenance."""

    audit_id: UUID
    event_type: OperationalAuditEventType
    code: OperationalAuditCode
    occurred_at: datetime
    system_identity_id: UUID
    worker_id: UUID
    report_id: UUID | None
    decision_id: UUID | None
    transition_id: UUID | None
    capability_id: str | None
    correlation_id: UUID
    causation_id: UUID
    evidence_reference: Sha256Digest | None
    provenance: tuple[ProvenanceEntry, ...]

    _validate_occurred_at = field_validator("occurred_at")(require_utc_datetime)
    _validate_capability_identifier = field_validator("capability_id")(
        _validate_capability_id,
    )
    _canonicalize_provenance = field_validator("provenance")(
        _canonical_provenance,
    )

    @model_validator(mode="after")
    def validate_event_shape(self) -> Self:
        if self.code not in _CODES_BY_EVENT_TYPE[self.event_type]:
            raise ValueError("code must match the operational audit event_type")
        if self.event_type in _CAPABILITY_ADMIN_EVENTS:
            event = self.event_type.value
            if self.capability_id is None:
                raise ValueError(f"{event} requires capability_id")
            for name, identifier in (
                ("report_id", self.report_id),
                ("decision_id", self.decision_id),
                ("transition_id", self.transition_id),
            ):
                if identifier is not None:
                    raise ValueError(f"{event} cannot contain {name}")
            if self.evidence_reference is not None:
                raise ValueError(f"{event} requires evidence_reference=None")
            return self
        if self.capability_id is not None:
            raise ValueError("gate audit events cannot contain capability_id")
        if self.report_id is None or self.decision_id is None:
            raise ValueError("gate audit events require report_id and decision_id")
        if self.event_type is OperationalAuditEventType.READY_GATE_DENIED:
            if self.transition_id is not None:
                raise ValueError("ready_gate.denied cannot contain transition_id")
        elif (
            self.event_type
            is OperationalAuditEventType.READY_GATE_DENIED_PUBLICATION_FAILED
        ):
            if self.transition_id is not None:
                raise ValueError(
                    "ready_gate.denied.publication_failed cannot contain transition_id",
                )
        elif self.transition_id is None:
            raise ValueError("gate audit events require transition_id")
        if self.evidence_reference is None:
            raise ValueError("gate audit events require evidence_reference")
        return self