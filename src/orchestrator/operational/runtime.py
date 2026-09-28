"""Coordinate capability qualification, readiness verification and READY gate."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import UUID

from orchestrator.config.models import RuntimeConfig
from orchestrator.contracts.runtime import LocalRuntimeSnapshot
from orchestrator.operational.capability_ingestion import CapabilityObservationIngestor
from orchestrator.operational.capability_registry import CapabilityRegistry
from orchestrator.operational.contracts.capabilities import (
    CapabilityRecord,
    OperationalProfile,
)
from orchestrator.operational.ports.persistence import (
    CapabilityKey,
    OperationalUnitOfWorkFactory,
)
from orchestrator.operational.profiles import ProfileCatalog
from orchestrator.operational.qualification_engine import QualificationEngine
from orchestrator.operational.qualification_execution import QualificationExecutor
from orchestrator.operational.qualification_freshness import (
    CurrentQualificationFacts,
    requalification_reasons,
)
from orchestrator.operational.readiness_policy import INITIAL_READINESS_POLICY
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessPolicy,
    OperationalReadinessReport,
)
from orchestrator.operational.readiness_verifier import (
    OperationalReadinessVerifier,
    ReadinessContext,
)
from orchestrator.operational.ready_gate import ReadyGate, ReadyGateContext
from orchestrator.operational.ready_transition_reconciler import ReadyTransitionReconciler
from orchestrator.runtime.bootstrap import FoundationRuntime


class OperationalRuntime:
    """Run the operational readiness lifecycle for one local snapshot."""

    def __init__(
        self,
        *,
        foundation_runtime: FoundationRuntime,
        transition_reconciler: ReadyTransitionReconciler,
        capability_ingestor: CapabilityObservationIngestor,
        capability_registry: CapabilityRegistry,
        qualification_engine: QualificationEngine,
        qualification_executor: QualificationExecutor,
        readiness_verifier: OperationalReadinessVerifier,
        ready_gate: ReadyGate,
        uow_factory: OperationalUnitOfWorkFactory,
        profile_catalog: ProfileCatalog,
        profile: OperationalProfile,
        policy: OperationalReadinessPolicy = INITIAL_READINESS_POLICY,
        state_directory: Path,
        config: RuntimeConfig | None,
        boot_id: UUID,
        clock: Callable[[], datetime],
    ) -> None:
        self._foundation = foundation_runtime
        self._transition_reconciler = transition_reconciler
        self._capability_ingestor = capability_ingestor
        self._capability_registry = capability_registry
        self._qualification_engine = qualification_engine
        self._qualification_executor = qualification_executor
        self._readiness_verifier = readiness_verifier
        self._ready_gate = ready_gate
        self._uow_factory = uow_factory
        self._profile_catalog = profile_catalog
        self._profile = profile
        self._policy = policy
        self._state_directory = state_directory
        self._config = config
        self._boot_id = boot_id
        self._clock = clock

    def evaluate(
        self,
        snapshot: LocalRuntimeSnapshot,
    ) -> OperationalReadinessReport:
        """Reconcile prior work, refresh capabilities, verify, and gate READY."""
        self._transition_reconciler.reconcile(self._boot_id)
        existing = self._capability_registry.list_current(snapshot.worker.worker_id)
        observations = self._capability_ingestor.ingest(
            snapshot,
            self._state_directory,
            existing,
        )
        records = self._capability_registry.ingest(observations)
        self._qualify_required_and_due_optional(records)
        current_records = self._capability_registry.list_current(
            snapshot.worker.worker_id,
        )
        report = self._readiness_verifier.evaluate(
            self._readiness_context(snapshot, current_records),
        )
        with self._uow_factory() as uow:
            report_is_persisted = uow.readiness.exists(report.report_id)
        if report_is_persisted:
            self._ready_gate.evaluate(report, self._gate_context(snapshot))
        return report

    def _qualify_required_and_due_optional(
        self,
        records: tuple[CapabilityRecord, ...],
    ) -> None:
        now = self._clock()
        requirements = {
            item.capability_id: item for item in self._profile.requirements
        }
        for record in sorted(
            records,
            key=lambda item: (
                item.worker_id.bytes,
                item.capability_id,
                item.provider_reference,
            ),
        ):
            requirement = requirements.get(record.capability_id)
            if requirement is None:
                continue
            facts = CurrentQualificationFacts(
                profile_version=requirement.qualification_profile_version,
                provider_fingerprint=record.provider_fingerprint,
                dependency_fingerprint=record.dependency_fingerprint,
                worker_fingerprint=record.worker_fingerprint,
                explicit_requalification=False,
            )
            if not requalification_reasons(record, facts, now):
                continue
            run = self._qualification_engine.start(
                CapabilityKey(
                    worker_id=record.worker_id,
                    capability_id=record.capability_id,
                    provider_reference=record.provider_reference,
                ),
                requirement.qualification_profile_version,
            )
            self._qualification_executor.execute(run.qualification_run_id)

    def _readiness_context(
        self,
        snapshot: LocalRuntimeSnapshot,
        records: tuple[CapabilityRecord, ...],
    ) -> ReadinessContext:
        qualification_facts = {}
        for record in records:
            requirement = next(
                (
                    item for item in self._profile.requirements
                    if item.capability_id == record.capability_id
                ),
                None,
            )
            if requirement is None:
                continue
            qualification_facts[(record.capability_id, record.provider_reference)] = (
                CurrentQualificationFacts(
                    profile_version=requirement.qualification_profile_version,
                    provider_fingerprint=record.provider_fingerprint,
                    dependency_fingerprint=record.dependency_fingerprint,
                    worker_fingerprint=record.worker_fingerprint,
                    explicit_requalification=False,
                )
            )
        return ReadinessContext(
            system_identity_id=snapshot.system_identity.identity_id,
            worker_id=snapshot.worker.worker_id,
            identity=snapshot.system_identity,
            identity_continuity_valid=True,
            security=snapshot.security_context,
            workers=(snapshot.worker,),
            worker_identity_id=snapshot.worker.identity.identity_id,
            worker_continuity_valid=True,
            config=self._config,
            profile_catalog=self._profile_catalog,
            profile=self._profile,
            capability_records=records,
            qualification_facts=qualification_facts,
            provider_reference=(
                self._config.operational.postgresql.target
                if self._config is not None and self._config.operational is not None
                else "local"
            ),
        )

    def _gate_context(self, snapshot: LocalRuntimeSnapshot) -> ReadyGateContext:
        return ReadyGateContext(
            foundation_runtime=self._foundation,
            system_identity_id=snapshot.system_identity.identity_id,
            worker_id=snapshot.worker.worker_id,
            policy=self._policy,
            operational_profile_id=self._profile.profile_id,
            operational_profile_version=self._profile.profile_version,
            correlation_id=self._boot_id,
        )
