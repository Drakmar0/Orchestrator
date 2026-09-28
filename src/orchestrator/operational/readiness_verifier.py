"""Evaluate and persist one leased operational-readiness report."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from orchestrator.config.models import RuntimeConfig
from orchestrator.contracts.events import Event
from orchestrator.contracts.security import IdentitySnapshot, SecurityContext
from orchestrator.contracts.workers import Worker
from orchestrator.infrastructure.events.bus import EventBus
from orchestrator.operational.contracts.capabilities import (
    CapabilityRecord,
    OperationalProfile,
)
from orchestrator.operational.contracts.common import (
    RequirementLevel,
    require_utc_datetime,
)
from orchestrator.operational.contracts.readiness import (
    OperationalReadinessPolicy,
    OperationalReadinessReport,
    ReadinessCheck,
    ReadinessCheckStatus,
    ReadinessFailureCode,
    ReadinessEvaluationRecord,
    ReadinessEvaluationStatus,
)
from orchestrator.operational.ports.persistence import (
    ClaimUnavailableError,
    OperationalPersistenceError,
    OperationalUnitOfWorkFactory,
)
from orchestrator.operational.profiles import ProfileCatalog
from orchestrator.operational.qualification_freshness import CurrentQualificationFacts
from orchestrator.operational.readiness_checks import (
    ConnectionProbe,
    RollbackIntegrityProbe,
    capability_checks,
    configuration_integrity_check,
    database_connectivity_check,
    database_schema_check,
    event_pipeline_check,
    evaluate_safely,
    identity_check,
    persistence_integrity_check,
    security_check,
    worker_continuity_check,
    worker_health_check,
)
from orchestrator.operational.readiness_policy import INITIAL_READINESS_POLICY
from orchestrator.operational.readiness_report import (
    ReadinessReportInputs,
    assemble_report,
)
from orchestrator.operational.ports.schema import SchemaRevisionReader


_READINESS_LEASE_SECONDS = 120
_UNAVAILABLE_LOG_MESSAGE = "operational readiness database unavailable"


@dataclass(frozen=True, slots=True)
class ReadinessContext:
    system_identity_id: UUID
    worker_id: UUID
    identity: IdentitySnapshot | None
    identity_continuity_valid: bool
    security: SecurityContext | None
    workers: tuple[Worker, ...]
    worker_identity_id: UUID
    worker_continuity_valid: bool
    config: RuntimeConfig | None
    profile_catalog: ProfileCatalog
    profile: OperationalProfile
    capability_records: tuple[CapabilityRecord, ...]
    qualification_facts: Mapping[tuple[str, str], CurrentQualificationFacts]
    provider_reference: str


class OperationalReadinessVerifier:
    """Run readiness checks outside the committed claim transaction."""

    def __init__(
        self,
        *,
        uow_factory: OperationalUnitOfWorkFactory,
        connection_probe: ConnectionProbe,
        schema_reader: SchemaRevisionReader,
        integrity_probe: RollbackIntegrityProbe,
        event_bus: EventBus,
        clock: Callable[[], datetime],
        uuid_factory: Callable[[], UUID] = uuid4,
        policy: OperationalReadinessPolicy = INITIAL_READINESS_POLICY,
        logger: logging.Logger | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._connection_probe = connection_probe
        self._schema_reader = schema_reader
        self._integrity_probe = integrity_probe
        self._event_bus = event_bus
        self._clock = clock
        self._uuid_factory = uuid_factory
        self._policy = policy
        self._logger = logger or logging.getLogger(__name__)

    def evaluate(self, context: ReadinessContext) -> OperationalReadinessReport:
        started_at = require_utc_datetime(self._clock())
        connectivity = database_connectivity_check(self._connection_probe, started_at)
        if connectivity.status is not ReadinessCheckStatus.PASS:
            return self._transient_database_unavailable_report(
                context,
                started_at,
                connectivity,
            )

        run_id = self._uuid_factory()
        lease_expires_at = started_at + timedelta(seconds=_READINESS_LEASE_SECONDS)
        with self._uow_factory() as uow:
            evaluation = uow.readiness.claim(
                context.system_identity_id,
                context.worker_id,
                run_id,
                context.profile.profile_id,
                context.profile.profile_version,
                started_at,
                lease_expires_at,
            )
            uow.commit()

        evaluated_at = require_utc_datetime(self._clock())
        checks = self._run_checks(context, connectivity, run_id, evaluated_at)
        completed_at = require_utc_datetime(self._clock())
        report_id = self._uuid_factory()
        report = assemble_report(ReadinessReportInputs(
            report_id=report_id,
            system_identity_id=context.system_identity_id,
            worker_id=context.worker_id,
            started_at=started_at,
            completed_at=completed_at,
            profile=context.profile,
            policy=self._policy,
            checks=checks,
            evidence=tuple(evidence for check in checks for evidence in check.evidence),
        ))
        self._persist_if_still_owner(evaluation, report, completed_at)
        return report

    def _run_checks(
        self,
        context: ReadinessContext,
        connectivity: ReadinessCheck,
        run_id: UUID,
        now: datetime,
    ) -> tuple[ReadinessCheck, ...]:
        worker = context.workers[0] if len(context.workers) == 1 else None
        checks: list[ReadinessCheck] = [connectivity]
        checks.append(evaluate_safely(
            "identity", RequirementLevel.REQUIRED,
            lambda checked_at: identity_check(
                context.identity,
                context.system_identity_id,
                context.identity_continuity_valid,
                checked_at,
            ),
            now,
        ))
        checks.append(evaluate_safely(
            "security", RequirementLevel.REQUIRED,
            lambda checked_at: security_check(context.security, checked_at), now,
        ))
        checks.append(evaluate_safely(
            "worker_continuity", RequirementLevel.REQUIRED,
            lambda checked_at: worker_continuity_check(
                context.workers,
                context.worker_id,
                context.worker_identity_id,
                context.system_identity_id,
                context.worker_continuity_valid,
                checked_at,
            ),
            now,
        ))
        checks.append(evaluate_safely(
            "worker_health", RequirementLevel.REQUIRED,
            lambda checked_at: worker_health_check(worker, checked_at), now,
        ))
        event = self._readiness_event(
            event_type="operational.readiness.checked",
            context=context,
            timestamp=now,
            report_id=None,
            run_id=run_id,
        )
        checks.append(asyncio.run(event_pipeline_check(
            self._event_bus,
            event,
            now,
            require_audit_subscriber=self._policy.require_audit_subscriber,
        )))
        checks.append(evaluate_safely(
            "configuration_integrity", RequirementLevel.REQUIRED,
            lambda checked_at: configuration_integrity_check(
                context.config,
                context.profile_catalog,
                context.profile.profile_id,
                context.profile.profile_version,
                checked_at,
            ),
            now,
        ))
        checks.append(evaluate_safely(
            "database_schema", RequirementLevel.REQUIRED,
            lambda checked_at: database_schema_check(
                self._schema_reader,
                context.config.operational.postgresql.required_revision
                if context.config is not None and context.config.operational is not None
                else "",
                self._policy.schema_compatibility_policy,
                checked_at,
            ),
            now,
        ))
        checks.append(evaluate_safely(
            "persistence_integrity", RequirementLevel.REQUIRED,
            lambda checked_at: persistence_integrity_check(
                self._integrity_probe,
                context.worker_id,
                context.provider_reference,
                checked_at,
            ),
            now,
        ))
        checks.extend(self._capability_checks(context, now))
        return tuple(sorted(checks, key=lambda check: check.check_id))

    def _capability_checks(
        self,
        context: ReadinessContext,
        now: datetime,
    ) -> tuple[ReadinessCheck, ...]:
        try:
            return capability_checks(
                context.profile,
                context.capability_records,
                context.qualification_facts,
                self._policy,
                now,
            )
        except Exception:
            results = [
                self._failed_check(
                    check_id,
                    ReadinessCheckStatus.FAIL,
                    ReadinessFailureCode.CHECK_EXECUTION_FAILED,
                    now,
                )
                for check_id in ("required_capabilities", "qualification_freshness")
            ]
            results.extend(
                self._failed_check(
                    f"{self._policy.optional_capability_check_prefix}{requirement.capability_id}",
                    ReadinessCheckStatus.WARNING,
                    ReadinessFailureCode.CHECK_EXECUTION_FAILED,
                    now,
                )
                for requirement in context.profile.requirements
                if requirement.requirement is RequirementLevel.OPTIONAL
            )
            return tuple(sorted(results, key=lambda check: check.check_id))

    def _transient_database_unavailable_report(
        self,
        context: ReadinessContext,
        started_at: datetime,
        connectivity: ReadinessCheck,
    ) -> OperationalReadinessReport:
        now = require_utc_datetime(self._clock())
        checks = [connectivity]
        checks.extend((
            identity_check(
                context.identity,
                context.system_identity_id,
                context.identity_continuity_valid,
                now,
            ),
            security_check(context.security, now),
            worker_continuity_check(
                context.workers,
                context.worker_id,
                context.worker_identity_id,
                context.system_identity_id,
                context.worker_continuity_valid,
                now,
            ),
            worker_health_check(
                context.workers[0] if len(context.workers) == 1 else None,
                now,
            ),
        ))
        report_id = self._uuid_factory()
        unavailable_event = self._readiness_event(
            event_type="operational.readiness.unavailable",
            context=context,
            timestamp=now,
            report_id=report_id,
            run_id=None,
        )
        checks.append(asyncio.run(event_pipeline_check(
            self._event_bus,
            unavailable_event,
            now,
            require_audit_subscriber=False,
        )))
        checks.append(configuration_integrity_check(
            context.config,
            context.profile_catalog,
            context.profile.profile_id,
            context.profile.profile_version,
            now,
        ))
        for check_id in (
            "database_schema",
            "persistence_integrity",
            "required_capabilities",
            "qualification_freshness",
        ):
            checks.append(self._failed_check(
                check_id,
                ReadinessCheckStatus.FAIL,
                ReadinessFailureCode.DATABASE_UNREACHABLE,
                now,
            ))
        checks.extend(
            self._failed_check(
                f"{self._policy.optional_capability_check_prefix}{requirement.capability_id}",
                ReadinessCheckStatus.WARNING,
                ReadinessFailureCode.DATABASE_UNREACHABLE,
                now,
            )
            for requirement in context.profile.requirements
            if requirement.requirement is RequirementLevel.OPTIONAL
        )
        report = assemble_report(ReadinessReportInputs(
            report_id=report_id,
            system_identity_id=context.system_identity_id,
            worker_id=context.worker_id,
            started_at=started_at,
            completed_at=require_utc_datetime(self._clock()),
            profile=context.profile,
            policy=self._policy,
            checks=tuple(checks),
            evidence=tuple(evidence for check in checks for evidence in check.evidence),
        ))
        try:
            self._logger.error(_UNAVAILABLE_LOG_MESSAGE)
        except Exception:
            pass
        return report

    def _persist_if_still_owner(
        self,
        evaluation: ReadinessEvaluationRecord,
        report: OperationalReadinessReport,
        now: datetime,
    ) -> None:
        with self._uow_factory() as uow:
            owner = uow.readiness.require_owned_live_claim_for_update(
                evaluation.readiness_run_id,
                now,
            )
            if (
                owner.readiness_run_id != evaluation.readiness_run_id
                or owner.status not in {
                    ReadinessEvaluationStatus.CLAIMED,
                    ReadinessEvaluationStatus.RUNNING,
                }
            ):
                raise ClaimUnavailableError("readiness claim unavailable")
            uow.readiness.add_report(report)
            uow.readiness.add_checks(report.report_id, report.checks)
            completed = uow.readiness.complete(owner, report)
            if (
                completed.status is not ReadinessEvaluationStatus.COMPLETED
                or completed.report_id != report.report_id
                or not uow.readiness.exists(report.report_id)
            ):
                raise OperationalPersistenceError(
                    "readiness report persistence not confirmed",
                ) from None
            uow.commit()

    def _readiness_event(
        self,
        *,
        event_type: str,
        context: ReadinessContext,
        timestamp: datetime,
        report_id: UUID | None,
        run_id: UUID | None,
    ) -> Event:
        if event_type == "operational.readiness.unavailable":
            payload = {
                "report_id": str(report_id),
                "worker_id": str(context.worker_id),
                "failure_code": "DATABASE_UNREACHABLE",
            }
        else:
            payload = {
                "worker_id": str(context.worker_id),
                "readiness_run_id": str(run_id),
            }
        return Event(
            event_id=self._uuid_factory(),
            event_type=event_type,
            timestamp=timestamp,
            source="orchestrator.runtime.readiness",
            payload=payload,
            correlation_id=context.system_identity_id,
            causation_id=report_id or run_id or context.system_identity_id,
            provenance={"source": "operational_readiness_verifier"},
            priority=100,
        )

    @staticmethod
    def _failed_check(
        check_id: str,
        status: ReadinessCheckStatus,
        failure_code: ReadinessFailureCode,
        now: datetime,
    ) -> ReadinessCheck:
        return ReadinessCheck(
            check_id=check_id,
            status=status,
            requirement=(
                RequirementLevel.OPTIONAL
                if check_id.startswith("optional_capability.")
                else RequirementLevel.REQUIRED
            ),
            evaluated_at=now,
            failure_code=failure_code,
            evidence=(),
        )
