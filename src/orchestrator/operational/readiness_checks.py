"""Pure local readiness checks and the isolated event-delivery check."""

from collections.abc import Callable
from datetime import datetime
from typing import Protocol
from uuid import UUID

from orchestrator.config.models import RuntimeConfig
from orchestrator.contracts.events import Event
from orchestrator.contracts.identity import IdentityType
from orchestrator.contracts.security import IdentitySnapshot, SecurityContext, TrustState
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import Worker
from orchestrator.infrastructure.events.bus import EventBus, EventDeliveryError
from orchestrator.infrastructure.operational.postgresql.schema import schema_is_compatible
from orchestrator.operational.contracts.common import RequirementLevel
from orchestrator.operational.contracts.common import SchemaCompatibilityPolicy
from orchestrator.operational.contracts.qualification import ProbeResult, ProbeOutcome
from orchestrator.operational.contracts.readiness import (
    ReadinessCheck,
    ReadinessCheckStatus,
    ReadinessFailureCode,
)
from orchestrator.operational.profiles import ProfileCatalog, ProfileCatalogLookupError
from orchestrator.operational.ports.schema import SchemaRevisionReader


class _ScalarResult(Protocol):
    def scalar_one(self) -> object: ...


class _TransactionalConnection(Protocol):
    def begin(self) -> object: ...
    def select_one(self) -> _ScalarResult: ...
    def rollback(self) -> None: ...
    def close(self) -> None: ...


class ConnectionProbe(Protocol):
    def connect(self) -> _TransactionalConnection: ...


class RollbackIntegrityProbe(Protocol):
    def run(self, *, worker_id: UUID, provider_reference: str) -> ProbeResult: ...


def _check(
    check_id: str,
    status: ReadinessCheckStatus,
    now: datetime,
    failure_code: ReadinessFailureCode | None = None,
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


def _failure(
    check_id: str,
    now: datetime,
    code: ReadinessFailureCode,
) -> ReadinessCheck:
    return _check(check_id, ReadinessCheckStatus.FAIL, now, code)


def identity_check(
    identity: IdentitySnapshot | None,
    expected_identity_id: UUID,
    continuity_valid: bool,
    now: datetime,
) -> ReadinessCheck:
    if (
        identity is None
        or identity.identity_type is not IdentityType.SYSTEM
        or identity.identity_id != expected_identity_id
        or not continuity_valid
    ):
        return _failure("identity", now, ReadinessFailureCode.IDENTITY_INVALID)
    return _check("identity", ReadinessCheckStatus.PASS, now)


def security_check(
    context: SecurityContext | None,
    now: datetime,
) -> ReadinessCheck:
    if context is None or not context.identity_integrity or context.trust_state is TrustState.REVOKED:
        return _failure("security", now, ReadinessFailureCode.SECURITY_INTEGRITY_FAILED)
    return _check("security", ReadinessCheckStatus.PASS, now)


def worker_continuity_check(
    workers: tuple[Worker, ...],
    expected_worker_id: UUID,
    expected_worker_identity_id: UUID,
    system_identity_id: UUID,
    continuity_valid: bool,
    now: datetime,
) -> ReadinessCheck:
    if len(workers) != 1:
        return _failure("worker_continuity", now, ReadinessFailureCode.WORKER_CONTINUITY_FAILED)
    current = workers[0]
    if (
        current.worker_id != expected_worker_id
        or current.identity.identity_id != expected_worker_identity_id
        or current.system_identity_id != system_identity_id
        or current.identity.identity_id == system_identity_id
        or not continuity_valid
    ):
        return _failure("worker_continuity", now, ReadinessFailureCode.WORKER_CONTINUITY_FAILED)
    return _check("worker_continuity", ReadinessCheckStatus.PASS, now)


def worker_health_check(worker: Worker | None, now: datetime) -> ReadinessCheck:
    if worker is None or worker.health not in {HealthState.HEALTHY, HealthState.WARNING}:
        return _failure("worker_health", now, ReadinessFailureCode.WORKER_HEALTH_DEGRADED)
    return _check("worker_health", ReadinessCheckStatus.PASS, now)


async def event_pipeline_check(
    event_bus: EventBus,
    event: Event,
    now: datetime,
    require_audit_subscriber: bool = False,
) -> ReadinessCheck:
    if event.event_type == "runtime.ready":
        return _failure("event_pipeline", now, ReadinessFailureCode.EVENT_PIPELINE_FAILED)
    try:
        delivery = await event_bus.publish_tracked(event)
    except EventDeliveryError:
        return _failure("event_pipeline", now, ReadinessFailureCode.EVENT_PIPELINE_FAILED)
    except Exception:
        return _failure("event_pipeline", now, ReadinessFailureCode.EVENT_PIPELINE_FAILED)
    if delivery.delivered_count != delivery.subscriber_count:
        return _failure("event_pipeline", now, ReadinessFailureCode.EVENT_PIPELINE_FAILED)
    if require_audit_subscriber and delivery.subscriber_count == 0:
        return _failure("event_pipeline", now, ReadinessFailureCode.EVENT_PIPELINE_FAILED)
    return _check("event_pipeline", ReadinessCheckStatus.PASS, now)


def configuration_integrity_check(
    config: RuntimeConfig | None,
    catalog: ProfileCatalog,
    profile_id: str,
    profile_version: str,
    now: datetime,
) -> ReadinessCheck:
    if config is None or config.operational is None:
        return _failure("configuration_integrity", now, ReadinessFailureCode.CONFIGURATION_INVALID)
    try:
        profile = catalog.operational(profile_id, profile_version)
    except ProfileCatalogLookupError:
        return _failure("configuration_integrity", now, ReadinessFailureCode.CONFIGURATION_INVALID)
    if (
        (profile.profile_id, profile.profile_version) != ("worker.windows.local", "1")
        or not config.operational.postgresql.target
        or not config.operational.postgresql.secret.provider
        or not config.operational.postgresql.secret.key
        or not config.operational.postgresql.required_revision
    ):
        return _failure("configuration_integrity", now, ReadinessFailureCode.CONFIGURATION_INVALID)
    return _check("configuration_integrity", ReadinessCheckStatus.PASS, now)


def evaluate_safely(
    check_id: str,
    requirement: RequirementLevel,
    evaluator: Callable[[datetime], ReadinessCheck],
    now: datetime,
) -> ReadinessCheck:
    """Convert an unexpected check exception into a sanitized contract result."""
    try:
        return evaluator(now)
    except Exception:
        status = (
            ReadinessCheckStatus.FAIL
            if requirement is RequirementLevel.REQUIRED
            else ReadinessCheckStatus.WARNING
        )
        return ReadinessCheck(
            check_id=check_id,
            status=status,
            requirement=requirement,
            evaluated_at=now,
            failure_code=ReadinessFailureCode.CHECK_EXECUTION_FAILED,
            evidence=(),
        )


def database_connectivity_check(
    probe: ConnectionProbe,
    now: datetime,
) -> ReadinessCheck:
    connection: _TransactionalConnection | None = None
    transaction_started = False
    read_succeeded = False
    failed = False
    try:
        connection = probe.connect()
        connection.begin()
        transaction_started = True
        read_succeeded = connection.select_one().scalar_one() == 1
    except Exception:
        failed = True
    finally:
        if connection is not None:
            if transaction_started:
                try:
                    connection.rollback()
                except Exception:
                    failed = True
            try:
                connection.close()
            except Exception:
                failed = True
    if failed or not read_succeeded:
        return _failure("database_connectivity", now, ReadinessFailureCode.DATABASE_UNREACHABLE)
    return _check("database_connectivity", ReadinessCheckStatus.PASS, now)


def database_schema_check(
    reader: SchemaRevisionReader,
    required: str,
    policy: SchemaCompatibilityPolicy,
    now: datetime,
) -> ReadinessCheck:
    try:
        current = reader.current_revision()
        compatible = schema_is_compatible(required, current, policy)
    except Exception:
        compatible = False
    if not compatible:
        return _failure("database_schema", now, ReadinessFailureCode.SCHEMA_INCOMPATIBLE)
    return _check("database_schema", ReadinessCheckStatus.PASS, now)


def persistence_integrity_check(
    probe: RollbackIntegrityProbe,
    worker_id: UUID,
    provider_reference: str,
    now: datetime,
) -> ReadinessCheck:
    try:
        result = probe.run(worker_id=worker_id, provider_reference=provider_reference)
        passed = result.outcome is ProbeOutcome.PASS
    except Exception:
        passed = False
    if not passed:
        return _failure(
            "persistence_integrity",
            now,
            ReadinessFailureCode.PERSISTENCE_INTEGRITY_FAILED,
        )
    return _check("persistence_integrity", ReadinessCheckStatus.PASS, now)
