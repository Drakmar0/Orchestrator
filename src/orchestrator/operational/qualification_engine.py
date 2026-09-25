"""Qualification claim and start transaction (Task 21).

``QualificationEngine`` owns the start half of the qualification lifecycle. It
selects the exact qualification profile from the injected catalog, opens one
short unit of work, acquires the qualification claim with a fixed 120-second
lease, moves the durable current capability record to ``QUALIFICATION_PENDING``
under optimistic concurrency and commits exactly once.

The parent capability row lock belongs to the qualification repository: the
engine reads the current record through the non-locking ``require`` and never
pre-locks before ``claim``. If that record moved in between, the optimistic
``put`` aborts and the whole unit of work, including the newly acquired claim,
is discarded.

This phase executes no process, stores no probe result, generates no
identifier of its own, imports no infrastructure module and owns no
completion, extension or cleanup collaborator. The lease is fixed at 120
seconds and is never extended. Typed persistence failures propagate unchanged
and are never reclassified or replaced by free text.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID

from orchestrator.operational.contracts.capabilities import (
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.qualification import QualificationRun
from orchestrator.operational.ports.persistence import (
    CapabilityKey,
    OperationalUnitOfWorkFactory,
)
from orchestrator.operational.profiles import ProfileCatalog

_LEASE_DURATION = timedelta(seconds=120)
_REVOKED_ERROR = "qualification cannot start for a revoked capability"
_PROFILE_MISMATCH_ERROR = (
    "qualification profile does not match the capability key"
)


class QualificationStartError(RuntimeError):
    """A qualification run cannot be started for the requested capability.

    Every message is a fixed sanitized constant. The service owns this
    decision and never reuses a persistence failure to express it.
    """


def _pending(current: CapabilityRecord) -> CapabilityRecord:
    """A fully validated pending copy: technical facts are preserved."""
    return CapabilityRecord(
        capability_id=current.capability_id,
        worker_id=current.worker_id,
        status=CapabilityRecordStatus.QUALIFICATION_PENDING,
        provider_reference=current.provider_reference,
        provider_fingerprint=current.provider_fingerprint,
        observed_at=current.observed_at,
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=current.dependency_fingerprint,
        worker_fingerprint=current.worker_fingerprint,
        evidence=current.evidence,
        failure_code=None,
        revision=current.revision + 1,
        provenance=current.provenance,
    )


class QualificationEngine:
    """Claim ownership for one capability qualification run."""

    def __init__(
        self,
        uow_factory: OperationalUnitOfWorkFactory,
        catalog: ProfileCatalog,
        utc_clock: Callable[[], datetime],
        run_id_factory: Callable[[], UUID],
    ) -> None:
        self._uow_factory = uow_factory
        self._catalog = catalog
        self._utc_clock = utc_clock
        self._run_id_factory = run_id_factory

    def start(
        self,
        key: CapabilityKey,
        profile_version: str,
    ) -> QualificationRun:
        """Claim one qualification run and publish the pending state.

        Profile selection happens before any unit of work, clock or identifier
        consumption. The claim stores the catalog-selected profile version
        verbatim and the run is returned only after the single commit.
        """
        profile = self._catalog.qualification(
            key.capability_id,
            profile_version,
        )
        with self._uow_factory() as uow:
            current = uow.capabilities.require(key)
            if current.status is CapabilityRecordStatus.REVOKED:
                raise QualificationStartError(_REVOKED_ERROR)
            if profile.capability_id != key.capability_id:
                raise QualificationStartError(_PROFILE_MISMATCH_ERROR)
            started_at = self._utc_clock()
            run = uow.qualifications.claim(
                key,
                self._run_id_factory(),
                profile.profile_version,
                started_at,
                started_at + _LEASE_DURATION,
            )
            if current.status is not CapabilityRecordStatus.QUALIFICATION_PENDING:
                uow.capabilities.put(
                    _pending(current),
                    expected_revision=current.revision,
                )
            uow.commit()
            return run
