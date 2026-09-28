"""Task 23 qualification freshness and requalification triggers."""

from __future__ import annotations

import importlib
import inspect
from dataclasses import FrozenInstanceError, fields, is_dataclass
from datetime import datetime, timedelta, timezone
from types import ModuleType
from uuid import UUID

import pytest

from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)

NOW = datetime(2026, 9, 27, 14, 0, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000701")


def freshness_module() -> ModuleType:
    return importlib.import_module("orchestrator.operational.qualification_freshness")


def facts(**changes: object) -> object:
    module = freshness_module()
    values: dict[str, object] = {
        "profile_version": "1",
        "provider_fingerprint": "provider-fingerprint",
        "dependency_fingerprint": "dependency-fingerprint",
        "worker_fingerprint": "worker-fingerprint",
        "explicit_requalification": False,
    }
    values.update(changes)
    return module.CurrentQualificationFacts(**values)


def qualified_record(**changes: object) -> CapabilityRecord:
    values: dict[str, object] = {
        "capability_id": "runtime.python",
        "worker_id": WORKER_ID,
        "status": CapabilityRecordStatus.QUALIFIED,
        "provider_reference": "provider://runtime.python/current",
        "provider_fingerprint": "provider-fingerprint",
        "observed_at": NOW - timedelta(hours=1),
        "qualified_at": NOW - timedelta(minutes=5),
        "valid_until": NOW + timedelta(minutes=5),
        "qualification_profile_version": "1",
        "dependency_fingerprint": "dependency-fingerprint",
        "worker_fingerprint": "worker-fingerprint",
        "evidence": (),
        "failure_code": None,
        "revision": 3,
        "provenance": (),
    }
    values.update(changes)
    return CapabilityRecord(**values)


def degraded_record() -> CapabilityRecord:
    return CapabilityRecord(
        capability_id="runtime.python",
        worker_id=WORKER_ID,
        status=CapabilityRecordStatus.DEGRADED,
        provider_reference="provider://runtime.python/current",
        provider_fingerprint="provider-fingerprint",
        observed_at=NOW - timedelta(hours=1),
        qualified_at=None,
        valid_until=None,
        qualification_profile_version=None,
        dependency_fingerprint=None,
        worker_fingerprint="worker-fingerprint",
        evidence=(),
        failure_code=CapabilityFailureCode.QUALIFICATION_DEGRADED,
        revision=4,
        provenance=(),
    )


def revoked_record() -> CapabilityRecord:
    return degraded_record().model_copy(
        update={
            "status": CapabilityRecordStatus.REVOKED,
            "failure_code": CapabilityFailureCode.ELIGIBILITY_REVOKED,
        },
    )


def test_public_surface_and_facts_contract_are_exact() -> None:
    module = freshness_module()
    assert module.__all__ == (
        "CurrentQualificationFacts",
        "RequalificationReason",
        "is_qualification_fresh",
        "requalification_reasons",
    )
    facts_type = module.CurrentQualificationFacts
    assert is_dataclass(facts_type)
    assert facts_type.__dataclass_params__.frozen
    assert hasattr(facts_type, "__slots__")
    assert tuple(field.name for field in fields(facts_type)) == (
        "profile_version",
        "provider_fingerprint",
        "dependency_fingerprint",
        "worker_fingerprint",
        "explicit_requalification",
    )
    instance = facts()
    with pytest.raises(FrozenInstanceError):
        instance.profile_version = "changed"
    assert tuple(inspect.signature(module.is_qualification_fresh).parameters) == (
        "record",
        "facts",
        "now",
    )
    assert tuple(inspect.signature(module.requalification_reasons).parameters) == (
        "record",
        "facts",
        "now",
    )


def test_matching_qualified_record_is_fresh_without_reasons_or_mutation() -> None:
    module = freshness_module()
    record = qualified_record()
    before = record.model_dump_json()

    assert module.is_qualification_fresh(record, facts(), NOW)
    assert module.requalification_reasons(record, facts(), NOW) == ()
    assert record.model_dump_json() == before


@pytest.mark.parametrize(
    ("record_changes", "fact_changes", "reason_name"),
    (
        ({"valid_until": NOW}, {}, "QUALIFICATION_EXPIRED"),
        ({}, {"profile_version": "2"}, "PROFILE_VERSION_CHANGED"),
        ({}, {"provider_fingerprint": "provider-new"}, "PROVIDER_CHANGED"),
        ({}, {"dependency_fingerprint": "dependency-new"}, "DEPENDENCY_CHANGED"),
        ({}, {"worker_fingerprint": "worker-new"}, "WORKER_CHANGED"),
        ({}, {"explicit_requalification": True}, "EXPLICIT_REQUALIFICATION"),
    ),
)
def test_each_material_change_requires_requalification(
    record_changes: dict[str, object],
    fact_changes: dict[str, object],
    reason_name: str,
) -> None:
    module = freshness_module()
    record = qualified_record(**record_changes)
    current = facts(**fact_changes)

    assert not module.is_qualification_fresh(record, current, NOW)
    assert module.requalification_reasons(record, current, NOW) == (
        module.RequalificationReason[reason_name],
    )


def test_now_strictly_before_valid_until_is_fresh_but_equality_is_expired() -> None:
    module = freshness_module()
    record = qualified_record(valid_until=NOW + timedelta(microseconds=1))
    assert module.is_qualification_fresh(record, facts(), NOW)

    at_boundary = qualified_record(valid_until=NOW)
    assert not module.is_qualification_fresh(at_boundary, facts(), NOW)


def test_prior_degraded_record_has_one_status_reason() -> None:
    module = freshness_module()
    assert not module.is_qualification_fresh(degraded_record(), facts(), NOW)
    assert module.requalification_reasons(degraded_record(), facts(), NOW) == (
        module.RequalificationReason.NOT_QUALIFIED,
    )


def test_revoked_record_is_not_fresh_and_is_excluded_from_requalification() -> None:
    module = freshness_module()
    current = facts(explicit_requalification=True)
    assert not module.is_qualification_fresh(revoked_record(), current, NOW)
    assert module.requalification_reasons(revoked_record(), current, NOW) == ()


def test_requalification_reasons_have_one_canonical_order() -> None:
    module = freshness_module()
    record = qualified_record(valid_until=NOW)
    current = facts(
        profile_version="2",
        provider_fingerprint="provider-new",
        dependency_fingerprint="dependency-new",
        worker_fingerprint="worker-new",
        explicit_requalification=True,
    )

    assert module.requalification_reasons(record, current, NOW) == (
        module.RequalificationReason.QUALIFICATION_EXPIRED,
        module.RequalificationReason.PROFILE_VERSION_CHANGED,
        module.RequalificationReason.PROVIDER_CHANGED,
        module.RequalificationReason.DEPENDENCY_CHANGED,
        module.RequalificationReason.WORKER_CHANGED,
        module.RequalificationReason.EXPLICIT_REQUALIFICATION,
    )


@pytest.mark.parametrize(
    "invalid_now",
    (
        datetime(2026, 9, 27, 14, 0),
        datetime(2026, 9, 27, 14, 0, tzinfo=timezone(timedelta(hours=-3))),
    ),
)
def test_both_queries_require_canonical_utc_now(invalid_now: datetime) -> None:
    module = freshness_module()
    record = qualified_record()
    current = facts()
    with pytest.raises(ValueError, match="timezone-aware|UTC"):
        module.is_qualification_fresh(record, current, invalid_now)
    with pytest.raises(ValueError, match="timezone-aware|UTC"):
        module.requalification_reasons(record, current, invalid_now)


def test_module_is_pure_and_has_no_repository_or_ambient_clock_surface() -> None:
    source = inspect.getsource(freshness_module())
    forbidden = (
        "datetime.now",
        "utcnow",
        "CURRENT_TIMESTAMP",
        "os.environ",
        "Repository",
        "UnitOfWork",
        "commit(",
        "rollback(",
    )
    assert all(token not in source for token in forbidden)
