"""Deterministic durable capability state transitions and revocation.

Task 14 boundary: ``CapabilityRegistry`` owns durable capability current
state. It receives already-canonical ``CapabilityRecord`` candidates from
``CapabilityObservationIngestor`` (the sole technical interpretation and
merge owner), validates their durable revision relationship, protects the
durable ``REVOKED`` and ``QUALIFICATION_PENDING`` states, and exposes the
single audited administrative revocation boundary.

- Candidates are processed deterministically by ``worker_id.bytes``,
  ``capability_id`` and ``provider_reference`` inside exactly one unit of
  work. A mutating batch commits exactly once; an all-no-op batch does not
  commit at all and no failure is ever retried.
- Canonical equality compares every ``CapabilityRecord`` field except
  ``revision``. Unchanged candidates must carry the durable revision and are
  a no-op; changed candidates must carry ``durable + 1`` and are persisted
  through ``put(candidate, expected_revision=durable.revision)``.
- Candidate status, failure code, fingerprints, evidence, provenance and
  timestamps are never reinterpreted or coerced.
- Reads open one unit of work, never mutate, never commit and never consume
  the injected clock or UUID factory.
- ``revoke()`` and ``clear_revocation()`` lock (``require_for_update``),
  validate, write the complete validated record through ``put``, append
  exactly one sanitized operational audit record and commit inside the same
  unit of work. The repository keeps durable ownership of the revision
  increment; failures propagate unchanged and leave no partial durable
  capability or audit state.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.audit import (
    OperationalAuditCode,
    OperationalAuditEventType,
    OperationalAuditRecord,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.ports.persistence import (
    CapabilityKey,
    OperationalUnitOfWork,
)

_REVOKE_PROVENANCE_SOURCE = "orchestrator.capability_registry.revoke"
_CLEAR_PROVENANCE_SOURCE = "orchestrator.capability_registry.clear_revocation"

_NEW_CANDIDATE_REVISION_ERROR = "new capability candidate requires revision 1"
_NEW_CANDIDATE_STATUS_ERROR = (
    "new capability candidate must be OBSERVED, DEGRADED or UNAVAILABLE"
)
_UNCHANGED_REVISION_ERROR = (
    "unchanged capability candidate revision does not match durable revision"
)
_CHANGED_REVISION_ERROR = (
    "changed capability candidate revision does not follow durable revision"
)
_REVOKE_FINGERPRINT_ERROR = (
    "revoke requires a capability with a provider fingerprint"
)
_CLEAR_STATUS_ERROR = "clear_revocation requires REVOKED capability"

_NEW_CANDIDATE_STATUSES = frozenset(
    {
        CapabilityRecordStatus.OBSERVED,
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE,
    },
)
_PROTECTED_STATUSES = frozenset(
    {
        CapabilityRecordStatus.REVOKED,
        CapabilityRecordStatus.QUALIFICATION_PENDING,
    },
)


class InvalidCapabilityTransition(RuntimeError):
    """An administrative capability transition is not allowed."""


class InvalidCapabilityCandidate(RuntimeError):
    """An ingested candidate violates the durable revision contract."""


def _candidate_order(record: CapabilityRecord) -> tuple[bytes, str, str]:
    return (
        record.worker_id.bytes,
        record.capability_id,
        record.provider_reference,
    )


def _key_of(record: CapabilityRecord) -> CapabilityKey:
    return CapabilityKey(
        worker_id=record.worker_id,
        capability_id=record.capability_id,
        provider_reference=record.provider_reference,
    )


def _canonical_view(record: CapabilityRecord) -> dict[str, object]:
    """Every field except revision: the canonical-equality authority."""
    view = dict(record.model_dump())
    view.pop("revision")
    return view


class CapabilityRegistry:
    """Durable capability current state under optimistic concurrency."""

    def __init__(
        self,
        uow_factory: Callable[[], OperationalUnitOfWork],
        system_identity_id: UUID,
        clock: Callable[[], datetime],
        uuid_factory: Callable[[], UUID],
    ) -> None:
        self._uow_factory = uow_factory
        self._system_identity_id = system_identity_id
        self._clock = clock
        self._uuid_factory = uuid_factory

    def ingest(
        self,
        observations: tuple[CapabilityRecord, ...],
    ) -> tuple[CapabilityRecord, ...]:
        """Persist canonical candidates under optimistic concurrency.

        Candidates are processed in canonical order and the returned tuple
        mirrors the caller's input order.
        """
        candidates = tuple(observations)
        processing_order = sorted(
            range(len(candidates)),
            key=lambda index: _candidate_order(candidates[index]),
        )
        resolved: list[CapabilityRecord | None] = [None] * len(candidates)
        mutated = False
        with self._uow_factory() as uow:
            for index in processing_order:
                candidate = candidates[index]
                current = uow.capabilities.get(_key_of(candidate))
                if current is None:
                    resolved[index] = self._add_new(uow, candidate)
                    mutated = True
                    continue
                if current.status in _PROTECTED_STATUSES:
                    # Durable pending claims and revocations are never
                    # overwritten, not even by a newer observation.
                    resolved[index] = current
                    continue
                if _canonical_view(current) == _canonical_view(candidate):
                    if candidate.revision != current.revision:
                        raise InvalidCapabilityCandidate(
                            _UNCHANGED_REVISION_ERROR,
                        )
                    resolved[index] = current
                    continue
                if candidate.revision != current.revision + 1:
                    raise InvalidCapabilityCandidate(_CHANGED_REVISION_ERROR)
                resolved[index] = uow.capabilities.put(
                    candidate,
                    expected_revision=current.revision,
                )
                mutated = True
            if mutated:
                uow.commit()
        return tuple(
            record for record in resolved if record is not None
        )

    @staticmethod
    def _add_new(
        uow: OperationalUnitOfWork,
        candidate: CapabilityRecord,
    ) -> CapabilityRecord:
        if candidate.status not in _NEW_CANDIDATE_STATUSES:
            raise InvalidCapabilityCandidate(_NEW_CANDIDATE_STATUS_ERROR)
        if candidate.revision != 1:
            raise InvalidCapabilityCandidate(_NEW_CANDIDATE_REVISION_ERROR)
        return uow.capabilities.add(candidate)

    def get_current(self, key: CapabilityKey) -> CapabilityRecord | None:
        with self._uow_factory() as uow:
            return uow.capabilities.get(key)

    def list_current(self, worker_id: UUID) -> tuple[CapabilityRecord, ...]:
        with self._uow_factory() as uow:
            return uow.capabilities.list_current(worker_id)

    def revoke(
        self,
        key: CapabilityKey,
        *,
        correlation_id: UUID,
        causation_id: UUID | None = None,
    ) -> CapabilityRecord:
        """Revoke eligibility for qualification under the durable lock."""
        with self._uow_factory() as uow:
            current = uow.capabilities.require_for_update(key)
            if current.status is CapabilityRecordStatus.REVOKED:
                # Idempotent: no write, no audit, no revision increment.
                return current
            if (
                current.status is CapabilityRecordStatus.UNAVAILABLE
                and current.provider_fingerprint is None
            ):
                raise InvalidCapabilityTransition(_REVOKE_FINGERPRINT_ERROR)
            stored = uow.capabilities.put(
                self._revoked_candidate(current),
                expected_revision=current.revision,
            )
            uow.audit.append(
                self._transition_audit(
                    event_type=OperationalAuditEventType.CAPABILITY_REVOKED,
                    code=OperationalAuditCode.CAPABILITY_REVOKED,
                    provenance_source=_REVOKE_PROVENANCE_SOURCE,
                    capability=current,
                    correlation_id=correlation_id,
                    causation_id=causation_id,
                ),
            )
            uow.commit()
            return stored

    def clear_revocation(
        self,
        key: CapabilityKey,
        *,
        correlation_id: UUID,
        causation_id: UUID | None = None,
    ) -> CapabilityRecord:
        """Clear an explicit revocation: REVOKED -> OBSERVED, audited."""
        with self._uow_factory() as uow:
            current = uow.capabilities.require_for_update(key)
            if current.status is not CapabilityRecordStatus.REVOKED:
                raise InvalidCapabilityTransition(_CLEAR_STATUS_ERROR)
            stored = uow.capabilities.put(
                self._cleared_candidate(current),
                expected_revision=current.revision,
            )
            uow.audit.append(
                self._transition_audit(
                    event_type=(
                        OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED
                    ),
                    code=OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED,
                    provenance_source=_CLEAR_PROVENANCE_SOURCE,
                    capability=current,
                    correlation_id=correlation_id,
                    causation_id=causation_id,
                ),
            )
            uow.commit()
            return stored

    @staticmethod
    def _revoked_candidate(current: CapabilityRecord) -> CapabilityRecord:
        """A fully validated REVOKED record; never an unchecked copy."""
        return CapabilityRecord(
            capability_id=current.capability_id,
            worker_id=current.worker_id,
            status=CapabilityRecordStatus.REVOKED,
            provider_reference=current.provider_reference,
            provider_fingerprint=current.provider_fingerprint,
            observed_at=current.observed_at,
            qualified_at=None,
            valid_until=None,
            qualification_profile_version=None,
            dependency_fingerprint=None,
            worker_fingerprint=current.worker_fingerprint,
            evidence=current.evidence,
            failure_code=CapabilityFailureCode.ELIGIBILITY_REVOKED,
            revision=current.revision,
            provenance=current.provenance,
        )

    @staticmethod
    def _cleared_candidate(current: CapabilityRecord) -> CapabilityRecord:
        """A fully validated OBSERVED record; never an unchecked copy."""
        return CapabilityRecord(
            capability_id=current.capability_id,
            worker_id=current.worker_id,
            status=CapabilityRecordStatus.OBSERVED,
            provider_reference=current.provider_reference,
            provider_fingerprint=current.provider_fingerprint,
            observed_at=current.observed_at,
            qualified_at=None,
            valid_until=None,
            qualification_profile_version=None,
            dependency_fingerprint=None,
            worker_fingerprint=current.worker_fingerprint,
            evidence=current.evidence,
            failure_code=None,
            revision=current.revision,
            provenance=current.provenance,
        )

    def _transition_audit(
        self,
        *,
        event_type: OperationalAuditEventType,
        code: OperationalAuditCode,
        provenance_source: str,
        capability: CapabilityRecord,
        correlation_id: UUID,
        causation_id: UUID | None,
    ) -> OperationalAuditRecord:
        """One sanitized audit fact per real administrative transition."""
        return OperationalAuditRecord(
            audit_id=self._uuid_factory(),
            event_type=event_type,
            code=code,
            occurred_at=self._clock(),
            system_identity_id=self._system_identity_id,
            worker_id=capability.worker_id,
            report_id=None,
            decision_id=None,
            transition_id=None,
            capability_id=capability.capability_id,
            correlation_id=correlation_id,
            causation_id=(
                correlation_id if causation_id is None else causation_id
            ),
            evidence_reference=None,
            provenance=(
                ProvenanceEntry(key="source", value=provenance_source),
            ),
        )
