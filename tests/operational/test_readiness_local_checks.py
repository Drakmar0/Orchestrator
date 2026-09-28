import asyncio
from datetime import datetime, timezone
from importlib import import_module
from uuid import UUID

import pytest

from orchestrator.config.models import OperationalConfig, PostgreSQLConfig, RuntimeConfig
from orchestrator.contracts.events import Event
from orchestrator.contracts.identity import IdentityType
from orchestrator.contracts.security import IdentitySnapshot, SecurityContext, TrustState
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import Worker, WorkerStatus, WorkerType
from orchestrator.infrastructure.events.bus import EventBus
from orchestrator.operational.contracts import SecretReference
from orchestrator.operational.contracts.common import RequirementLevel
from orchestrator.operational.contracts.readiness import (
    ReadinessCheckStatus,
    ReadinessFailureCode,
)
from orchestrator.operational.profiles import create_initial_profile_catalog


def readiness_checks_module():
    return import_module("orchestrator.operational.readiness_checks")

NOW = datetime(2026, 9, 28, tzinfo=timezone.utc)
SYSTEM_ID = UUID("00000000-0000-0000-0000-000000000101")
WORKER_ID = UUID("00000000-0000-0000-0000-000000000102")
WORKER_IDENTITY_ID = UUID("00000000-0000-0000-0000-000000000103")


def snapshot(
    identity_id: UUID = SYSTEM_ID,
    identity_type: IdentityType = IdentityType.SYSTEM,
    trust_level: int = 100,
) -> IdentitySnapshot:
    return IdentitySnapshot(
        identity_id=identity_id,
        identity_type=identity_type,
        name="local",
        owner="test",
        origin="test",
        trust_level=trust_level,
        status="ACTIVE",
        provenance=(),
    )


def worker(health: HealthState = HealthState.HEALTHY) -> Worker:
    return Worker(
        worker_id=WORKER_ID,
        system_identity_id=SYSTEM_ID,
        identity=snapshot(WORKER_IDENTITY_ID, IdentityType.WORKER),
        worker_type=WorkerType.LOCAL_MACHINE,
        status=WorkerStatus.ACTIVE,
        trust_state=TrustState.VERIFIED,
        health=health,
        fingerprint="worker-fingerprint",
        inventory_reference=None,
        resources_reference=None,
        capability_observations=(),
        observed_at=NOW,
        provenance=(),
    )


def event(event_type: str = "operational.readiness.checked") -> Event:
    return Event(
        event_type=event_type,
        timestamp=NOW,
        source="orchestrator.readiness",
        payload={"status": "CHECKED"},
        correlation_id=SYSTEM_ID,
        causation_id=SYSTEM_ID,
        provenance={"source": "readiness"},
        priority=10,
    )


def assert_check(check, status: ReadinessCheckStatus, code: ReadinessFailureCode | None = None) -> None:
    assert check.status is status
    assert check.failure_code is code
    assert check.evaluated_at == NOW


def test_identity_check_rejects_missing_or_mismatched_identity() -> None:
    assert_check(readiness_checks_module().identity_check(None, SYSTEM_ID, True, NOW), ReadinessCheckStatus.FAIL,
                 ReadinessFailureCode.IDENTITY_INVALID)
    assert_check(readiness_checks_module().identity_check(snapshot(WORKER_IDENTITY_ID), SYSTEM_ID, True, NOW),
                 ReadinessCheckStatus.FAIL, ReadinessFailureCode.IDENTITY_INVALID)


def test_identity_check_accepts_coherent_system_snapshot() -> None:
    assert_check(readiness_checks_module().identity_check(snapshot(), SYSTEM_ID, True, NOW), ReadinessCheckStatus.PASS)


def test_revoked_security_trust_fails_but_degraded_non_revoked_trust_passes() -> None:
    revoked = SecurityContext(trust_state=TrustState.REVOKED, identity_integrity=True, provenance=())
    low_trust = SecurityContext(trust_state=TrustState.DEGRADED, identity_integrity=True, provenance=())
    assert_check(readiness_checks_module().security_check(revoked, NOW), ReadinessCheckStatus.FAIL,
                 ReadinessFailureCode.SECURITY_INTEGRITY_FAILED)
    assert_check(readiness_checks_module().security_check(low_trust, NOW), ReadinessCheckStatus.PASS)


def test_security_check_fails_when_identity_integrity_is_false() -> None:
    context = SecurityContext(trust_state=TrustState.VERIFIED, identity_integrity=False, provenance=())
    assert_check(readiness_checks_module().security_check(context, NOW), ReadinessCheckStatus.FAIL,
                 ReadinessFailureCode.SECURITY_INTEGRITY_FAILED)


def test_worker_continuity_rejects_duplicate_and_mismatched_workers() -> None:
    duplicate = readiness_checks_module().worker_continuity_check(
        (worker(), worker()), WORKER_ID, WORKER_IDENTITY_ID, SYSTEM_ID, True, NOW,
    )
    mismatch = readiness_checks_module().worker_continuity_check(
        (worker(),), WORKER_ID, WORKER_IDENTITY_ID, WORKER_ID, True, NOW,
    )
    assert_check(duplicate, ReadinessCheckStatus.FAIL,
                 ReadinessFailureCode.WORKER_CONTINUITY_FAILED)
    assert_check(mismatch, ReadinessCheckStatus.FAIL,
                 ReadinessFailureCode.WORKER_CONTINUITY_FAILED)


def test_worker_continuity_accepts_one_coherent_worker() -> None:
    result = readiness_checks_module().worker_continuity_check(
        (worker(),), WORKER_ID, WORKER_IDENTITY_ID, SYSTEM_ID, True, NOW,
    )
    assert_check(result, ReadinessCheckStatus.PASS)


@pytest.mark.parametrize("health", (HealthState.HEALTHY, HealthState.WARNING))
def test_worker_health_accepts_healthy_and_warning(health: HealthState) -> None:
    assert_check(readiness_checks_module().worker_health_check(worker(health), NOW), ReadinessCheckStatus.PASS)


@pytest.mark.parametrize("health", (HealthState.DEGRADED, HealthState.RECOVERING, HealthState.CRITICAL))
def test_worker_health_rejects_degraded_states(health: HealthState) -> None:
    assert_check(readiness_checks_module().worker_health_check(worker(health), NOW), ReadinessCheckStatus.FAIL,
                 ReadinessFailureCode.WORKER_HEALTH_DEGRADED)


def test_event_pipeline_accepts_zero_subscribers_unless_audit_is_required() -> None:
    bus = EventBus()
    allowed = asyncio.run(readiness_checks_module().event_pipeline_check(bus, event(), NOW, require_audit_subscriber=False))
    required = asyncio.run(readiness_checks_module().event_pipeline_check(bus, event(), NOW, require_audit_subscriber=True))
    assert_check(allowed, ReadinessCheckStatus.PASS)
    assert_check(required, ReadinessCheckStatus.FAIL, ReadinessFailureCode.EVENT_PIPELINE_FAILED)


def test_event_pipeline_reports_partial_delivery_failure_without_exception_text() -> None:
    bus = EventBus()

    async def delivered(_event: Event) -> None:
        return None

    async def fails(_event: Event) -> None:
        raise RuntimeError("secret handler detail")

    async def exercise():
        await bus.subscribe("operational.readiness.checked", delivered)
        await bus.subscribe("operational.readiness.checked", fails)
        return await readiness_checks_module().event_pipeline_check(bus, event(), NOW)

    result = asyncio.run(exercise())
    assert_check(result, ReadinessCheckStatus.FAIL, ReadinessFailureCode.EVENT_PIPELINE_FAILED)
    assert "secret handler detail" not in repr(result)


def test_event_pipeline_never_publishes_runtime_ready() -> None:
    bus = EventBus()
    result = asyncio.run(readiness_checks_module().event_pipeline_check(bus, event("runtime.ready"), NOW))
    assert_check(result, ReadinessCheckStatus.FAIL, ReadinessFailureCode.EVENT_PIPELINE_FAILED)


def test_configuration_check_rejects_missing_config_and_unknown_profile() -> None:
    catalog = create_initial_profile_catalog()
    profile = catalog.operational_profiles[0]
    missing = readiness_checks_module().configuration_integrity_check(None, catalog, profile.profile_id,
                                            profile.profile_version, NOW)
    unknown = readiness_checks_module().configuration_integrity_check(RuntimeConfig(), catalog, "missing", "9", NOW)
    assert_check(missing, ReadinessCheckStatus.FAIL, ReadinessFailureCode.CONFIGURATION_INVALID)
    assert_check(unknown, ReadinessCheckStatus.FAIL, ReadinessFailureCode.CONFIGURATION_INVALID)


def test_configuration_check_accepts_valid_credential_free_config_and_profile() -> None:
    catalog = create_initial_profile_catalog()
    profile = catalog.operational_profiles[0]
    config = RuntimeConfig(operational=OperationalConfig(postgresql=PostgreSQLConfig(
        target="postgresql://localhost/orchestrator", secret=SecretReference(provider="env", key="DB_SECRET"),
        required_revision="0003_operational_healthcheck")))
    result = readiness_checks_module().configuration_integrity_check(config, catalog, profile.profile_id,
                                            profile.profile_version, NOW)
    assert_check(result, ReadinessCheckStatus.PASS)


def test_unexpected_check_exception_is_sanitized_for_required_and_optional_checks() -> None:
    def explode(_now: datetime):
        raise RuntimeError("private exception text")

    required = readiness_checks_module().evaluate_safely("identity", RequirementLevel.REQUIRED, explode, NOW)
    optional = readiness_checks_module().evaluate_safely("optional_capability.runtime.node", RequirementLevel.OPTIONAL,
                               explode, NOW)
    assert_check(required, ReadinessCheckStatus.FAIL, ReadinessFailureCode.CHECK_EXECUTION_FAILED)
    assert_check(optional, ReadinessCheckStatus.WARNING, ReadinessFailureCode.CHECK_EXECUTION_FAILED)
    assert "private exception text" not in repr(required)
    assert "private exception text" not in repr(optional)
