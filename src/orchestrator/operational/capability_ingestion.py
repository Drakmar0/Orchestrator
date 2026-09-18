"""Deterministic ingestion of discovery evidence into capability observations.

Task 7 boundary: ``CapabilityObservationIngestor`` converts a complete
``LocalRuntimeSnapshot`` (V0.1-B runtime evidence) into canonical
``CapabilityRecord`` observations for later registry handling.

- Observation is evidence only. Ingestion never qualifies, authorizes,
  executes, probes, persists, or mutates runtime/worker state: the only
  statuses it can assign are ``OBSERVED``, ``DEGRADED`` and ``UNAVAILABLE``.
  It never produces ``QUALIFICATION_PENDING``, ``QUALIFIED`` or ``REVOKED``,
  never clears a revocation, and never overwrites an active pending claim.
- Capability IDs stay provider-neutral (``runtime.python``, ``vcs.git``,
  ``shell.powershell``, ``runtime.node``, ``runtime.npm``,
  ``editor.vscode``, ``container.docker``, ``os.windows``,
  ``storage.local``). Executable paths, versions and display names belong to
  the provider reference/fingerprint, never to the capability identity.
- A present runtime provider hashes its name plus normalized path into the
  ``provider_reference``; the fingerprint additionally hashes version and
  architecture. A version change keeps the provider identity, a path change
  creates a new provider identity.
- A runtime without a usable provider (unavailable, or present without a
  path) uses the stable logical reference
  ``runtime:<normalized-name>:unavailable`` and ``provider_fingerprint=None``.
- ``storage.local`` hashes the absolute canonical state directory; the
  personal path text never appears in references or evidence.
- ``os.windows`` is ``OBSERVED`` only for a case-insensitive ``Windows``
  ``EnvironmentSnapshot.os_name``; any other value is
  ``UNAVAILABLE/OBSERVATION_UNAVAILABLE``.
- A present runtime without a verified version, or without supporting
  evidence, is ``DEGRADED/OBSERVATION_INCOMPLETE``; it is never a positive
  observation.
- Evidence maps each ``DiscoveryEvidence`` into ``EvidenceEntry`` facts with
  method/confidence provenance. Raw material (``raw_reference``) is never
  carried into operational evidence.
- All timestamps must be timezone-aware UTC; naive or non-UTC inputs fail
  closed through contract validation.
- Ingestion is deterministic and idempotent: identical inputs produce
  identical records, and refreshing a record with unchanged content keeps
  its revision.
"""

import hashlib
import os
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import TypeAlias
from uuid import UUID

from orchestrator.contracts.discovery import DiscoveryEvidence, RuntimeObservation
from orchestrator.contracts.runtime import LocalRuntimeSnapshot
from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import (
    EvidenceEntry,
    canonical_evidence,
)

DigestFunction: TypeAlias = Callable[[str], str]

_RUNTIME_CAPABILITIES: dict[str, str] = {
    "Python": "runtime.python",
    "Git": "vcs.git",
    "PowerShell": "shell.powershell",
    "Node.js": "runtime.node",
    "npm": "runtime.npm",
    "VS Code": "editor.vscode",
    "Docker": "container.docker",
}

_INGESTOR_SOURCE = "operational.ingestor"
_MISSING = "none"

_OBSERVED_STATUSES = frozenset(
    {
        CapabilityRecordStatus.OBSERVED,
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE,
    },
)


def sha256_digest(payload: str) -> str:
    """Return the default ``sha256:<hex>`` digest of ``payload``."""
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _normalize_path(path: str) -> str:
    """Canonicalize a path for hashing (case- and separator-stable)."""
    return os.path.normcase(os.path.normpath(path)).replace("\\", "/")


def _evidence_entries(
    evidence: Iterable[DiscoveryEvidence],
) -> tuple[EvidenceEntry, ...]:
    """Map discovery evidence into canonical sanitized evidence entries."""
    return canonical_evidence(
        tuple(
            EvidenceEntry(
                source=item.source,
                key=item.collector,
                normalized_value=item.normalized_value,
                output_digest=None,
                diagnostic_excerpt=None,
                observed_at=item.timestamp,
                provenance=(
                    ProvenanceEntry(key="method", value=item.method),
                    ProvenanceEntry(key="confidence", value=item.confidence),
                ),
            )
            for item in evidence
        ),
    )


def _record_key(
    record: CapabilityRecord,
) -> tuple[str, str, str]:
    """Canonical ordering/identity key: worker, capability, provider."""
    return (
        str(record.worker_id),
        record.capability_id,
        record.provider_reference,
    )


def _rebuild(
    record: CapabilityRecord,
    updates: dict[str, object],
) -> CapabilityRecord:
    """Rebuild a record so every contract invariant is re-validated."""
    return CapabilityRecord(**{**record.model_dump(), **updates})


def _refreshed(
    record: CapabilityRecord,
    updates: dict[str, object],
) -> CapabilityRecord:
    """Rebuild ``record`` with ``updates``; unchanged content keeps revision."""
    candidate = _rebuild(record, updates)
    if candidate == record:
        return record
    return _rebuild(record, {**updates, "revision": record.revision + 1})


def _new_record(
    *,
    capability_id: str,
    worker_id: UUID,
    worker_fingerprint: str,
    status: CapabilityRecordStatus,
    failure_code: CapabilityFailureCode | None,
    provider_reference: str,
    provider_fingerprint: str | None,
    observed_at: datetime,
    evidence: tuple[EvidenceEntry, ...],
) -> CapabilityRecord:
    """Build one fresh observation record; never a qualification state."""
    return CapabilityRecord(
        capability_id=capability_id,
        worker_id=worker_id,
        status=status,
        provider_reference=provider_reference,
        provider_fingerprint=provider_fingerprint,
        observed_at=observed_at,
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=None,
        worker_fingerprint=worker_fingerprint,
        evidence=evidence,
        failure_code=failure_code,
        revision=1,
        provenance=(),
    )


def _runtime_record(
    observation: RuntimeObservation,
    *,
    capability_id: str,
    worker_id: UUID,
    worker_fingerprint: str,
    observed_at: datetime,
    digest: DigestFunction,
) -> CapabilityRecord:
    """Map one runtime observation onto its own provider record."""
    evidence = _evidence_entries(observation.evidence)
    if not observation.available or not observation.path:
        # No usable provider: stable logical reference, no fingerprint.
        return _new_record(
            capability_id=capability_id,
            worker_id=worker_id,
            worker_fingerprint=worker_fingerprint,
            status=CapabilityRecordStatus.UNAVAILABLE,
            failure_code=CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
            provider_reference=f"runtime:{observation.name.casefold()}:unavailable",
            provider_fingerprint=None,
            observed_at=observed_at,
            evidence=evidence,
        )
    normalized_path = _normalize_path(observation.path)
    provider_reference = digest(
        f"runtime-provider:{observation.name}:{normalized_path}",
    )
    provider_fingerprint = digest(
        f"runtime-fingerprint:{observation.name}:{normalized_path}:"
        f"{observation.version if observation.version is not None else _MISSING}:"
        f"{observation.architecture if observation.architecture is not None else _MISSING}",
    )
    if observation.version is None or not evidence:
        # Present without a verified version, or without any supporting
        # evidence: the observation is incomplete, never positive.
        status = CapabilityRecordStatus.DEGRADED
        failure_code = CapabilityFailureCode.OBSERVATION_INCOMPLETE
    else:
        status = CapabilityRecordStatus.OBSERVED
        failure_code = None
    return _new_record(
        capability_id=capability_id,
        worker_id=worker_id,
        worker_fingerprint=worker_fingerprint,
        status=status,
        failure_code=failure_code,
        provider_reference=provider_reference,
        provider_fingerprint=provider_fingerprint,
        observed_at=observed_at,
        evidence=evidence,
    )


def _os_record(
    snapshot: LocalRuntimeSnapshot,
    *,
    digest: DigestFunction,
) -> CapabilityRecord:
    """Map the environment snapshot onto the ``os.windows`` record."""
    environment = snapshot.environment
    normalized_name = environment.os_name.casefold()
    evidence = _evidence_entries(environment.evidence)
    if normalized_name == "windows":
        return _new_record(
            capability_id="os.windows",
            worker_id=snapshot.worker.worker_id,
            worker_fingerprint=snapshot.worker.fingerprint,
            status=CapabilityRecordStatus.OBSERVED,
            failure_code=None,
            provider_reference=digest(f"os-provider:{normalized_name}"),
            provider_fingerprint=digest(
                f"os-fingerprint:{normalized_name}:"
                f"{environment.os_version}:{environment.architecture}",
            ),
            observed_at=environment.collected_at,
            evidence=evidence,
        )
    return _new_record(
        capability_id="os.windows",
        worker_id=snapshot.worker.worker_id,
        worker_fingerprint=snapshot.worker.fingerprint,
        status=CapabilityRecordStatus.UNAVAILABLE,
        failure_code=CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
        provider_reference=f"os:{normalized_name}:unavailable",
        provider_fingerprint=None,
        observed_at=environment.collected_at,
        evidence=evidence,
    )


def _storage_record(
    snapshot: LocalRuntimeSnapshot,
    state_directory: Path,
    *,
    digest: DigestFunction,
) -> CapabilityRecord:
    """Map the canonical state directory onto the ``storage.local`` record."""
    if not state_directory.is_absolute():
        raise ValueError("state_directory must be an absolute canonical path")
    normalized_path = _normalize_path(str(state_directory))
    provider_reference = digest(f"storage-provider:{normalized_path}")
    evidence = canonical_evidence(
        (
            EvidenceEntry(
                source=_INGESTOR_SOURCE,
                key="storage.local",
                normalized_value=provider_reference,
                output_digest=None,
                diagnostic_excerpt=None,
                observed_at=snapshot.created_at,
                provenance=(
                    ProvenanceEntry(
                        key="method",
                        value="canonical-state-directory",
                    ),
                ),
            ),
        ),
    )
    return _new_record(
        capability_id="storage.local",
        worker_id=snapshot.worker.worker_id,
        worker_fingerprint=snapshot.worker.fingerprint,
        status=CapabilityRecordStatus.OBSERVED,
        failure_code=None,
        provider_reference=provider_reference,
        provider_fingerprint=digest(f"storage-fingerprint:{normalized_path}"),
        observed_at=snapshot.created_at,
        evidence=evidence,
    )


def derive_observed_records(
    snapshot: LocalRuntimeSnapshot,
    state_directory: Path,
    *,
    digest: DigestFunction = sha256_digest,
) -> tuple[CapabilityRecord, ...]:
    """Derive canonical observations from the complete runtime snapshot."""
    worker = snapshot.worker
    records: list[CapabilityRecord] = []
    for observation in snapshot.runtimes.runtimes:
        capability_id = _RUNTIME_CAPABILITIES.get(observation.name)
        if capability_id is None:
            continue
        records.append(
            _runtime_record(
                observation,
                capability_id=capability_id,
                worker_id=worker.worker_id,
                worker_fingerprint=worker.fingerprint,
                observed_at=snapshot.runtimes.collected_at,
                digest=digest,
            ),
        )
    records.append(_os_record(snapshot, digest=digest))
    records.append(_storage_record(snapshot, state_directory, digest=digest))
    by_key: dict[tuple[str, str, str], CapabilityRecord] = {}
    for record in records:
        key = _record_key(record)
        first = by_key.get(key)
        by_key[key] = (
            record
            if first is None
            else _refreshed(
                first,
                {
                    "evidence": canonical_evidence(
                        first.evidence + record.evidence,
                    ),
                },
            )
        )
    return tuple(sorted(by_key.values(), key=_record_key))


def _qualification_is_current(
    existing: CapabilityRecord,
    observed: CapabilityRecord,
) -> bool:
    """A qualified record stays fresh while observable fingerprints match."""
    return (
        existing.provider_fingerprint == observed.provider_fingerprint
        and existing.worker_fingerprint == observed.worker_fingerprint
    )


def _combine_observed(
    existing: CapabilityRecord,
    observed: CapabilityRecord,
) -> CapabilityRecord:
    """Merge one persisted record with its current observation."""
    if existing.status is CapabilityRecordStatus.QUALIFICATION_PENDING:
        # An active pending claim is never overwritten by ingestion.
        return existing
    shared: dict[str, object] = {
        "observed_at": observed.observed_at,
        "evidence": canonical_evidence(existing.evidence + observed.evidence),
        "worker_fingerprint": observed.worker_fingerprint,
    }
    if existing.status is CapabilityRecordStatus.REVOKED:
        # Explicit revocation: keep status, failure code and provider facts;
        # only observed facts are refreshed and recovery never happens.
        return _refreshed(existing, shared)
    if (
        existing.status is CapabilityRecordStatus.QUALIFIED
        and _qualification_is_current(existing, observed)
    ):
        return _refreshed(existing, shared)
    return _refreshed(
        existing,
        {
            **shared,
            "status": observed.status,
            "failure_code": observed.failure_code,
            "provider_fingerprint": observed.provider_fingerprint,
            "qualified_at": None,
            "valid_until": None,
            "qualification_profile_version": None,
            "dependency_fingerprint": None,
        },
    )


def _handle_disappeared(
    record: CapabilityRecord,
    capability_observations: list[CapabilityRecord] | None,
    worker_fingerprint: str | None,
) -> CapabilityRecord:
    """Combine a record whose provider is absent from the observation set."""
    if (
        record.status is CapabilityRecordStatus.QUALIFICATION_PENDING
        or record.status is CapabilityRecordStatus.REVOKED
        or not capability_observations
        or worker_fingerprint is None
    ):
        # Pending claims and explicit revocations are never overwritten, and
        # foreign-worker records are outside this snapshot's scope.
        return record
    current = capability_observations[0]
    shared: dict[str, object] = {
        "observed_at": current.observed_at,
        "evidence": canonical_evidence(record.evidence + current.evidence),
        "worker_fingerprint": worker_fingerprint,
    }
    if record.status in (CapabilityRecordStatus.QUALIFIED, *_OBSERVED_STATUSES):
        # Qualification requires a current provider: a vanished provider ends
        # the effective freshness and clears the qualification fields.
        return _refreshed(
            record,
            {
                **shared,
                "status": CapabilityRecordStatus.UNAVAILABLE,
                "failure_code": CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
                "provider_fingerprint": None,
                "qualified_at": None,
                "valid_until": None,
                "qualification_profile_version": None,
                "dependency_fingerprint": None,
            },
        )
    return record


def merge_existing_records(
    observed: tuple[CapabilityRecord, ...],
    existing: tuple[CapabilityRecord, ...],
) -> tuple[CapabilityRecord, ...]:
    """Merge derived observations with the persisted current records."""
    observed_by_key = {_record_key(record): record for record in observed}
    by_capability: dict[str, list[CapabilityRecord]] = {}
    for record in observed:
        by_capability.setdefault(record.capability_id, []).append(record)
    worker_fingerprints = {
        record.worker_id: record.worker_fingerprint for record in observed
    }

    merged: dict[tuple[str, str, str], CapabilityRecord] = {}
    for record in existing:
        key = _record_key(record)
        if key in merged:
            continue
        current = observed_by_key.get(key)
        if current is not None:
            merged[key] = _combine_observed(record, current)
        else:
            merged[key] = _handle_disappeared(
                record,
                by_capability.get(record.capability_id),
                worker_fingerprints.get(record.worker_id),
            )
    output = list(merged.values())
    emitted = set(merged)
    for record in observed:
        key = _record_key(record)
        if key not in emitted:
            emitted.add(key)
            output.append(record)
    return tuple(sorted(output, key=_record_key))


class CapabilityObservationIngestor:
    """Ingests discovery evidence into canonical capability observations."""

    def __init__(self, digest: DigestFunction = sha256_digest) -> None:
        self._digest = digest

    def ingest(
        self,
        snapshot: LocalRuntimeSnapshot,
        state_directory: Path,
        existing: tuple[CapabilityRecord, ...],
    ) -> tuple[CapabilityRecord, ...]:
        observed = derive_observed_records(
            snapshot,
            state_directory,
            digest=self._digest,
        )
        return merge_existing_records(observed, existing)
