"""Task 14 RED tests: Capability Registry state transitions and revocation.

RED scope: ``orchestrator.operational.capability_registry`` does not exist
yet. Every test resolves the future module lazily inside helpers, so pytest
collection stays valid and each test fails during execution on the missing
production functionality instead of an import error. The contract pinned
here follows the committed spec: exact constructor dependencies, the five
public methods, ``InvalidCapabilityTransition(RuntimeError)`` and
``InvalidCapabilityCandidate(RuntimeError)``, canonical-equality ingestion
under optimistic concurrency, protected durable states, deterministic
ordering and transaction boundaries, non-mutating reads, explicit audited
revocation and clear transitions, and strict atomicity without retry.
"""

from __future__ import annotations

import importlib
import inspect
from datetime import datetime, timedelta, timezone
from types import ModuleType
from uuid import UUID

import pytest

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.ports.persistence import (
    CapabilityKey,
    OperationalPersistenceError,
    OptimisticConcurrencyError,
)

NOW = datetime(2026, 9, 21, 12, 0, tzinfo=timezone.utc)
OBSERVED_AT = datetime(2026, 9, 21, 11, 0, tzinfo=timezone.utc)
LATER_OBSERVED_AT = OBSERVED_AT + timedelta(minutes=1)
QUALIFIED_AT = datetime(2026, 9, 21, 11, 30, tzinfo=timezone.utc)
VALID_UNTIL = QUALIFIED_AT + timedelta(hours=24)
CLOCK_VALUE = datetime(2026, 9, 21, 12, 30, tzinfo=timezone.utc)
SYSTEM_IDENTITY_ID = UUID("00000000-0000-0000-0000-000000000901")
WORKER_ID = UUID("00000000-0000-0000-0000-000000000902")
OTHER_WORKER_ID = UUID("00000000-0000-0000-0000-000000000903")
AUDIT_ID = UUID("00000000-0000-0000-0000-000000000904")
CORRELATION_ID = UUID("00000000-0000-0000-0000-000000000905")
CAUSATION_ID = UUID("00000000-0000-0000-0000-000000000906")
PROVIDER_REFERENCE = "runtime:python:3.14.6"
OTHER_PROVIDER_REFERENCE = "runtime:python:3.15.0"
PROVIDER_FINGERPRINT = "sha256:" + "a" * 64
WORKER_FINGERPRINT = "sha256:" + "b" * 64
DEPENDENCY_FINGERPRINT = "sha256:" + "c" * 64

NEW_STATUSES = (
    CapabilityRecordStatus.OBSERVED,
    CapabilityRecordStatus.DEGRADED,
    CapabilityRecordStatus.UNAVAILABLE,
)
PROTECTED_STATUSES = (
    CapabilityRecordStatus.QUALIFIED,
    CapabilityRecordStatus.QUALIFICATION_PENDING,
    CapabilityRecordStatus.REVOKED,
)
REVOCABLE_STATUSES = (
    CapabilityRecordStatus.OBSERVED,
    CapabilityRecordStatus.QUALIFICATION_PENDING,
    CapabilityRecordStatus.QUALIFIED,
    CapabilityRecordStatus.DEGRADED,
)
CLEAR_REJECTION_STATUSES = (
    CapabilityRecordStatus.OBSERVED,
    CapabilityRecordStatus.QUALIFICATION_PENDING,
    CapabilityRecordStatus.QUALIFIED,
    CapabilityRecordStatus.DEGRADED,
    CapabilityRecordStatus.UNAVAILABLE,
)


def registry_module() -> ModuleType:
    """Resolve the future Task 14 module lazily; never at import time."""
    return importlib.import_module("orchestrator.operational.capability_registry")


def domain_errors() -> tuple[type[Exception], type[Exception]]:
    module = registry_module()
    return module.InvalidCapabilityTransition, module.InvalidCapabilityCandidate

class ClockDouble:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        return CLOCK_VALUE


class UuidDouble:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> UUID:
        self.calls += 1
        return AUDIT_ID


class UnusedRepositoryStub:
    """Any touch proves the registry left its approved repository surface."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"registry must not touch repository attribute {name!r}")


class FakeCapabilityRepository:
    def __init__(self, factory: FakeUowFactory, log: list[object]) -> None:
        self._factory = factory
        self.log = log
        self.durable = factory.capability_durable
        self.pending: dict[CapabilityKey, CapabilityRecord] = {}
        self.require_for_update_calls: list[CapabilityKey] = []
        self.add_calls: list[CapabilityRecord] = []
        self.put_calls: list[tuple[CapabilityRecord, int]] = []
        self.list_calls: list[UUID] = []

    @staticmethod
    def key_of(record: CapabilityRecord) -> CapabilityKey:
        return CapabilityKey(
            worker_id=record.worker_id,
            capability_id=record.capability_id,
            provider_reference=record.provider_reference,
        )

    def get(self, key: CapabilityKey) -> CapabilityRecord | None:
        merged = {**self.durable, **self.pending}
        return merged.get(key)

    def require(self, key: CapabilityKey) -> CapabilityRecord:
        record = self.get(key)
        assert record is not None
        return record

    def require_for_update(self, key: CapabilityKey) -> CapabilityRecord:
        """Port semantics: return the record or raise a sanitized error."""
        self.require_for_update_calls.append(key)
        self.log.append(("capabilities.require_for_update", key))
        record = self.get(key)
        if record is None:
            raise OperationalPersistenceError("capability record not found")
        return record

    def list_current(self, worker_id: UUID) -> tuple[CapabilityRecord, ...]:
        self.list_calls.append(worker_id)
        merged = {**self.durable, **self.pending}
        records = [
            record for key, record in merged.items() if key.worker_id == worker_id
        ]
        return tuple(
            sorted(
                records,
                key=lambda item: (item.capability_id, item.provider_reference),
            ),
        )

    def add(self, record: CapabilityRecord) -> CapabilityRecord:
        self.add_calls.append(record)
        self.log.append(("capabilities.add", self.key_of(record)))
        self.pending[self.key_of(record)] = record
        return record

    def put(
        self,
        record: CapabilityRecord,
        *,
        expected_revision: int,
    ) -> CapabilityRecord:
        self.put_calls.append((record, expected_revision))
        self.log.append(("capabilities.put", self.key_of(record), expected_revision))
        if self.key_of(record) == self._factory.fail_put_key:
            raise OptimisticConcurrencyError("durable revision moved")
        current = self.get(self.key_of(record))
        if current is None or current.revision != expected_revision:
            raise OptimisticConcurrencyError(
                "expected revision did not match durable current state",
            )
        stored = record.model_copy(update={"revision": expected_revision + 1})
        self.pending[self.key_of(record)] = stored
        return stored

    def promote(self) -> None:
        self.durable.update(self.pending)
        self.pending.clear()

    def discard(self) -> None:
        self.pending.clear()

class FakeAuditRepository:
    def __init__(self, factory: FakeUowFactory, log: list[object]) -> None:
        self._factory = factory
        self.log = log
        self.durable = factory.audit_durable
        self.pending: list[OperationalAuditRecord] = []
        self.append_calls: list[OperationalAuditRecord] = []

    def append(self, record: OperationalAuditRecord) -> None:
        if self._factory.fail_append:
            raise RuntimeError("audit append failed")
        self.append_calls.append(record)
        self.log.append(("audit.append", record.audit_id))
        self.pending.append(record)

    def get(self, audit_id: UUID) -> OperationalAuditRecord | None:
        return next(
            (item for item in self.durable if item.audit_id == audit_id),
            None,
        )

    def query(self, **_: object) -> tuple[OperationalAuditRecord, ...]:
        return ()

    def promote(self) -> None:
        self.durable.extend(self.pending)
        self.pending.clear()

    def discard(self) -> None:
        self.pending.clear()


class FakeUnitOfWork:
    def __init__(self, factory: FakeUowFactory) -> None:
        self._factory = factory
        self.log: list[object] = []
        self.commits = 0
        self.rollbacks = 0
        self.capabilities = FakeCapabilityRepository(factory, self.log)
        self.qualifications = UnusedRepositoryStub()
        self.readiness = UnusedRepositoryStub()
        self.ready_gate = UnusedRepositoryStub()
        self.audit = FakeAuditRepository(factory, self.log)

    def __enter__(self) -> FakeUnitOfWork:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        if exc_type is not None:
            self.rollback()
        return False

    def commit(self) -> None:
        self.log.append("commit")
        if self._factory.fail_commit:
            raise OperationalPersistenceError("commit failed")
        self.commits += 1
        self.capabilities.promote()
        self.audit.promote()

    def rollback(self) -> None:
        self.rollbacks += 1
        self.capabilities.discard()
        self.audit.discard()


class FakeUowFactory:
    def __init__(self) -> None:
        self.capability_durable: dict[CapabilityKey, CapabilityRecord] = {}
        self.audit_durable: list[OperationalAuditRecord] = []
        self.created: list[FakeUnitOfWork] = []
        self.fail_commit = False
        self.fail_append = False
        self.fail_put_key: CapabilityKey | None = None

    def __call__(self) -> FakeUnitOfWork:
        unit = FakeUnitOfWork(self)
        self.created.append(unit)
        return unit

    @property
    def commits(self) -> int:
        return sum(unit.commits for unit in self.created)

    @property
    def add_calls(self) -> list[CapabilityRecord]:
        return [
            record for unit in self.created for record in unit.capabilities.add_calls
        ]

    @property
    def put_calls(self) -> list[tuple[CapabilityRecord, int]]:
        return [call for unit in self.created for call in unit.capabilities.put_calls]

    @property
    def require_for_update_calls(self) -> list[CapabilityKey]:
        return [
            key
            for unit in self.created
            for key in unit.capabilities.require_for_update_calls
        ]

    @property
    def append_calls(self) -> list[OperationalAuditRecord]:
        return [
            record for unit in self.created for record in unit.audit.append_calls
        ]

def evidence() -> tuple[EvidenceEntry, ...]:
    return (
        EvidenceEntry(
            source="runtime",
            key="python.version",
            normalized_value="3.14.6",
            output_digest=None,
            diagnostic_excerpt=None,
            observed_at=OBSERVED_AT,
            provenance=(ProvenanceEntry(key="source", value="test"),),
        ),
    )


def make_record(
    *,
    worker_id: UUID = WORKER_ID,
    capability_id: str = "runtime.python",
    status: CapabilityRecordStatus = CapabilityRecordStatus.OBSERVED,
    provider_reference: str = PROVIDER_REFERENCE,
    provider_fingerprint: str | None = PROVIDER_FINGERPRINT,
    revision: int = 1,
    observed_at: datetime = OBSERVED_AT,
    failure_code: CapabilityFailureCode | None = None,
) -> CapabilityRecord:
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
        worker_fingerprint=WORKER_FINGERPRINT,
        evidence=evidence(),
        failure_code=failure_code,
        revision=revision,
        provenance=(ProvenanceEntry(key="source", value="test"),),
    )


def as_qualified(record: CapabilityRecord) -> CapabilityRecord:
    return CapabilityRecord(
        **{
            **record.model_dump(),
            "status": CapabilityRecordStatus.QUALIFIED,
            "qualified_at": QUALIFIED_AT,
            "valid_until": VALID_UNTIL,
            "qualification_profile_version": "1",
            "dependency_fingerprint": DEPENDENCY_FINGERPRINT,
        },
    )


def as_pending(record: CapabilityRecord) -> CapabilityRecord:
    return CapabilityRecord(
        **{
            **record.model_dump(),
            "status": CapabilityRecordStatus.QUALIFICATION_PENDING,
        },
    )


def as_revoked(record: CapabilityRecord) -> CapabilityRecord:
    return CapabilityRecord(
        **{
            **record.model_dump(),
            "status": CapabilityRecordStatus.REVOKED,
            "failure_code": CapabilityFailureCode.ELIGIBILITY_REVOKED,
            "qualified_at": None,
            "valid_until": None,
            "qualification_profile_version": None,
            "dependency_fingerprint": None,
        },
    )


def make_registry(factory: FakeUowFactory) -> object:
    return registry_module().CapabilityRegistry(
        factory,
        SYSTEM_IDENTITY_ID,
        ClockDouble(),
        UuidDouble(),
    )


def key_for(capability_id: str, reference: str = PROVIDER_REFERENCE) -> CapabilityKey:
    return CapabilityKey(
        worker_id=WORKER_ID,
        capability_id=capability_id,
        provider_reference=reference,
    )


DEFAULT_KEY = key_for("runtime.python")
OTHER_WORKER_KEY = CapabilityKey(
    worker_id=OTHER_WORKER_ID,
    capability_id="aardvark.first",
    provider_reference="a:1",
)

# ---------------------------------------------------------------------------
# 1. Public construction and API
# ---------------------------------------------------------------------------


def test_constructor_dependencies_are_exactly_the_four_injected_factories() -> None:
    module = registry_module()
    parameters = inspect.signature(module.CapabilityRegistry.__init__).parameters

    assert tuple(parameters) == (
        "self",
        "uow_factory",
        "system_identity_id",
        "clock",
        "uuid_factory",
    )


def test_public_surface_is_exactly_the_five_methods_and_two_domain_errors() -> None:
    module = registry_module()

    assert inspect.isclass(module.CapabilityRegistry)
    assert inspect.isclass(module.InvalidCapabilityTransition)
    assert inspect.isclass(module.InvalidCapabilityCandidate)
    methods = {
        name
        for name, value in vars(module.CapabilityRegistry).items()
        if callable(value) and not name.startswith("_")
    }
    assert methods == {
        "ingest",
        "get_current",
        "list_current",
        "revoke",
        "clear_revocation",
    }


def test_domain_errors_inherit_runtime_error_and_not_persistence_error() -> None:
    transition, candidate = domain_errors()

    assert issubclass(transition, RuntimeError)
    assert issubclass(candidate, RuntimeError)
    assert not issubclass(transition, OperationalPersistenceError)
    assert not issubclass(candidate, OperationalPersistenceError)

# ---------------------------------------------------------------------------
# 2. New ingest
# ---------------------------------------------------------------------------


def _failure_for(status: CapabilityRecordStatus) -> CapabilityFailureCode | None:
    return {
        CapabilityRecordStatus.DEGRADED: CapabilityFailureCode.OBSERVATION_INCOMPLETE,
        CapabilityRecordStatus.UNAVAILABLE: (
            CapabilityFailureCode.OBSERVATION_UNAVAILABLE
        ),
    }.get(status)


@pytest.mark.parametrize("status", NEW_STATUSES)
def test_new_candidate_of_each_allowed_status_is_added_unchanged(
    status: CapabilityRecordStatus,
) -> None:
    candidate = make_record(status=status, failure_code=_failure_for(status))
    factory = FakeUowFactory()

    stored = make_registry(factory).ingest((candidate,))

    assert len(factory.add_calls) == 1
    assert factory.add_calls[0].model_dump() == candidate.model_dump()
    assert factory.put_calls == []
    assert stored[-1].model_dump() == candidate.model_dump()
    durable = factory.capability_durable[
        CapabilityKey(
            worker_id=candidate.worker_id,
            capability_id=candidate.capability_id,
            provider_reference=candidate.provider_reference,
        )
    ]
    assert durable.model_dump() == candidate.model_dump()


def test_new_unavailable_candidate_may_retain_null_provider_fingerprint() -> None:
    candidate = make_record(
        status=CapabilityRecordStatus.UNAVAILABLE,
        provider_fingerprint=None,
        failure_code=CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
    )
    factory = FakeUowFactory()

    make_registry(factory).ingest((candidate,))

    assert factory.add_calls[0].provider_fingerprint is None
    assert factory.put_calls == []


def test_new_candidate_requires_revision_one() -> None:
    _, candidate_error = domain_errors()
    factory = FakeUowFactory()

    with pytest.raises(candidate_error) as raised:
        make_registry(factory).ingest((make_record(revision=2),))

    assert type(raised.value) is candidate_error
    assert str(raised.value) == "new capability candidate requires revision 1"
    assert factory.add_calls == []
    assert factory.put_calls == []
    assert factory.append_calls == []
    assert factory.commits == 0
    assert factory.capability_durable == {}


@pytest.mark.parametrize("status", PROTECTED_STATUSES)
def test_new_candidate_in_protected_status_is_rejected(
    status: CapabilityRecordStatus,
) -> None:
    _, candidate_error = domain_errors()
    candidate = {
        CapabilityRecordStatus.QUALIFIED: as_qualified,
        CapabilityRecordStatus.REVOKED: as_revoked,
        CapabilityRecordStatus.QUALIFICATION_PENDING: as_pending,
    }[status](make_record())
    assert candidate.status is status
    factory = FakeUowFactory()

    with pytest.raises(candidate_error):
        make_registry(factory).ingest((candidate,))

    assert factory.add_calls == []
    assert factory.put_calls == []


def test_candidate_technical_status_and_failure_code_are_never_coerced() -> None:
    degraded = make_record(
        status=CapabilityRecordStatus.DEGRADED,
        failure_code=CapabilityFailureCode.OBSERVATION_INCOMPLETE,
    )
    unavailable = make_record(
        capability_id="os.windows",
        provider_reference="runtime:windows:unavailable",
        status=CapabilityRecordStatus.UNAVAILABLE,
        provider_fingerprint=None,
        failure_code=CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
    )
    factory = FakeUowFactory()

    stored = make_registry(factory).ingest((degraded, unavailable))

    assert [(item.status, item.failure_code) for item in stored] == [
        (
            CapabilityRecordStatus.DEGRADED,
            CapabilityFailureCode.OBSERVATION_INCOMPLETE,
        ),
        (
            CapabilityRecordStatus.UNAVAILABLE,
            CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
        ),
    ]
    for original, kept in zip((degraded, unavailable), stored, strict=True):
        assert kept.model_dump() == original.model_dump()

# ---------------------------------------------------------------------------
# 3. Existing ingest: canonical equality and revision discipline
# ---------------------------------------------------------------------------


def test_unchanged_candidate_requires_the_durable_revision() -> None:
    _, candidate_error = domain_errors()
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = make_record(revision=3)

    with pytest.raises(candidate_error) as mismatch:
        make_registry(factory).ingest((make_record(revision=2),))

    assert str(mismatch.value) == (
        "unchanged capability candidate revision does not match durable revision"
    )
    assert factory.add_calls == []
    assert factory.put_calls == []


def test_unchanged_candidate_is_a_no_op() -> None:
    durable = make_record(revision=3)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    result = make_registry(factory).ingest((make_record(revision=3),))

    assert result[-1].model_dump() == durable.model_dump()
    assert factory.add_calls == []
    assert factory.put_calls == []
    assert factory.commits == 0
    assert factory.capability_durable[DEFAULT_KEY].revision == 3


def test_changed_candidate_requires_current_revision_plus_one() -> None:
    _, candidate_error = domain_errors()
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = make_record(revision=3)
    changed = make_record(revision=5, observed_at=LATER_OBSERVED_AT)

    with pytest.raises(candidate_error) as raised:
        make_registry(factory).ingest((changed,))

    assert str(raised.value) == (
        "changed capability candidate revision does not follow durable revision"
    )
    assert factory.add_calls == []
    assert factory.put_calls == []


def test_changed_candidate_puts_with_expected_durable_revision() -> None:
    durable = make_record(revision=3)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable
    changed = make_record(revision=4, observed_at=LATER_OBSERVED_AT)

    result = make_registry(factory).ingest((changed,))

    assert len(factory.put_calls) == 1
    stored_candidate, expected_revision = factory.put_calls[0]
    assert stored_candidate.model_dump() == changed.model_dump()
    assert expected_revision == 3
    assert result[-1].revision == 4
    assert factory.add_calls == []
    assert factory.capability_durable[DEFAULT_KEY].revision == 4
    assert factory.capability_durable[DEFAULT_KEY].observed_at == LATER_OBSERVED_AT
    assert factory.commits == 1


def test_canonical_equality_compares_every_field_except_revision() -> None:
    durable = as_qualified(make_record(revision=2))
    changed_same_revision = as_qualified(
        make_record(revision=2, provider_fingerprint="sha256:" + "d" * 64),
    )
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    # Equal canonical content with a mismatched revision: the unchanged rule
    # fires, proving every field except revision is compared.
    with pytest.raises(domain_errors()[1]) as mismatch:
        make_registry(factory).ingest((as_qualified(make_record(revision=9)),))

    # Changed canonical content with a non-following revision: the changed
    # rule fires with the exact stable error before any write.
    with pytest.raises(domain_errors()[1]) as changed_error:
        make_registry(factory).ingest((changed_same_revision,))

    assert str(mismatch.value) == (
        "unchanged capability candidate revision does not match durable revision"
    )
    assert str(changed_error.value) == (
        "changed capability candidate revision does not follow durable revision"
    )
    assert factory.add_calls == []
    assert factory.put_calls == []


def test_canonically_preserved_qualified_candidate_is_not_converted() -> None:
    durable = as_qualified(make_record(revision=2))
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    result = make_registry(factory).ingest((as_qualified(make_record(revision=2)),))

    assert result[-1].status is CapabilityRecordStatus.QUALIFIED
    assert factory.put_calls == []
    assert factory.add_calls == []
    durable_kept = factory.capability_durable[DEFAULT_KEY]
    assert durable_kept.status is CapabilityRecordStatus.QUALIFIED
    assert durable_kept.model_dump() == durable.model_dump()


@pytest.mark.parametrize(
    "status",
    (CapabilityRecordStatus.REVOKED, CapabilityRecordStatus.QUALIFICATION_PENDING),
)
def test_durable_protected_state_remains_entirely_protected(
    status: CapabilityRecordStatus,
) -> None:
    durable = {
        CapabilityRecordStatus.REVOKED: as_revoked,
        CapabilityRecordStatus.QUALIFICATION_PENDING: as_pending,
    }[status](make_record(revision=2))
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    result = make_registry(factory).ingest((as_qualified(make_record(revision=3)),))

    stored = factory.capability_durable[DEFAULT_KEY]
    assert stored.model_dump() == durable.model_dump()
    assert result[-1].model_dump() == durable.model_dump()
    assert factory.add_calls == []
    assert factory.put_calls == []
    assert factory.commits == 0


def test_protected_states_receive_no_put_and_no_revision_change() -> None:
    durable = as_pending(make_record(revision=7))
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    make_registry(factory).ingest((make_record(revision=8),))

    assert factory.put_calls == []
    assert factory.capability_durable[DEFAULT_KEY].revision == 7

# ---------------------------------------------------------------------------
# 4. Ordering and transaction boundaries
# ---------------------------------------------------------------------------


def test_processing_order_is_worker_bytes_capability_and_provider_reference() -> None:
    worker_low = UUID("00000000-0000-0000-0000-0000000000a1")
    worker_high = UUID("00000000-0000-0000-0000-0000000000b1")
    assert worker_low.bytes < worker_high.bytes
    factory = FakeUowFactory()
    candidates = (
        make_record(
            worker_id=worker_high,
            capability_id="vcs.git",
            provider_reference=OTHER_PROVIDER_REFERENCE,
        ),
        make_record(
            worker_id=worker_low,
            capability_id="vcs.git",
            provider_reference=OTHER_PROVIDER_REFERENCE,
        ),
        make_record(
            worker_id=worker_low,
            capability_id="os.windows",
            provider_reference="runtime:windows:unavailable",
            status=CapabilityRecordStatus.UNAVAILABLE,
            provider_fingerprint=None,
            failure_code=CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
        ),
        make_record(
            worker_id=worker_high,
            capability_id="vcs.git",
            provider_reference=PROVIDER_REFERENCE,
        ),
        make_record(
            worker_id=worker_low,
            capability_id="vcs.git",
            provider_reference=PROVIDER_REFERENCE,
        ),
    )

    make_registry(factory).ingest(candidates)

    added_keys = [
        (record.worker_id.bytes, record.capability_id, record.provider_reference)
        for record in factory.add_calls
    ]
    assert added_keys == sorted(added_keys)
    assert len(added_keys) == 5
    assert added_keys[0][0] == worker_low.bytes
    assert added_keys[-1][0] == worker_high.bytes


def test_ingest_uses_one_uow_per_call_and_one_commit_for_a_mutating_batch() -> None:
    factory = FakeUowFactory()

    make_registry(factory).ingest(
        (make_record(), make_record(capability_id="vcs.git",
                                    provider_reference="vcs:git:2.51.0")),
    )

    assert len(factory.created) == 1
    assert factory.commits == 1


def test_all_noop_batch_does_not_require_commit() -> None:
    durable = make_record(revision=3)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    make_registry(factory).ingest((make_record(revision=3),))

    assert factory.add_calls == []
    assert factory.put_calls == []
    assert factory.commits == 0


def test_intermediate_failure_prevents_partial_durability() -> None:
    durable = make_record(revision=3)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable
    factory.fail_put_key = DEFAULT_KEY
    new_key = key_for("aardvark.first", "a:1")
    staged_add = make_record(
        capability_id="aardvark.first",
        provider_reference="a:1",
    )
    changed = make_record(revision=4, observed_at=LATER_OBSERVED_AT)

    with pytest.raises(OptimisticConcurrencyError):
        make_registry(factory).ingest((changed, staged_add))

    # The earlier, canonically ordered add was staged and must be discarded.
    assert new_key not in factory.capability_durable
    # The original durable record survives the rollback untouched.
    assert factory.capability_durable[DEFAULT_KEY].model_dump() == durable.model_dump()
    assert factory.commits == 0
    assert factory.audit_durable == []
    unit = factory.created[0]
    assert unit.capabilities.pending == {}
    assert unit.audit.pending == []


def test_no_automatic_retry_after_failure() -> None:
    durable = make_record(revision=3)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable
    factory.fail_put_key = DEFAULT_KEY
    changed = make_record(revision=4, observed_at=LATER_OBSERVED_AT)

    with pytest.raises(OptimisticConcurrencyError):
        make_registry(factory).ingest((changed,))

    assert len(factory.put_calls) == 1
    assert len(factory.created) == 1
    assert factory.commits == 0
    assert factory.capability_durable[DEFAULT_KEY].model_dump() == durable.model_dump()


def assert_reads_did_not_mutate(factory: FakeUowFactory) -> None:
    """Reads may open a UoW, but never write, append or commit inside it."""
    assert factory.commits == 0
    assert factory.add_calls == []
    assert factory.put_calls == []
    assert factory.append_calls == []
    for unit in factory.created:
        assert "commit" not in unit.log
        assert unit.capabilities.pending == {}
        assert unit.audit.pending == []


# ---------------------------------------------------------------------------
# 5. Reads
# ---------------------------------------------------------------------------


def test_get_current_returns_the_durable_record() -> None:
    durable = make_record(revision=3)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    found = make_registry(factory).get_current(DEFAULT_KEY)

    assert found is not None
    assert found.model_dump() == durable.model_dump()
    assert_reads_did_not_mutate(factory)


def test_get_current_returns_none_for_a_missing_key() -> None:
    factory = FakeUowFactory()

    assert make_registry(factory).get_current(DEFAULT_KEY) is None
    assert_reads_did_not_mutate(factory)


def test_list_current_returns_a_deterministically_ordered_tuple() -> None:
    factory = FakeUowFactory()
    factory.capability_durable[key_for("vcs.git", "vcs:git:2.51.0")] = make_record(
        capability_id="vcs.git",
        provider_reference="vcs:git:2.51.0",
        revision=2,
    )
    factory.capability_durable[DEFAULT_KEY] = make_record(revision=2)
    factory.capability_durable[key_for("runtime.python", OTHER_PROVIDER_REFERENCE)] = (
        make_record(
            provider_reference=OTHER_PROVIDER_REFERENCE,
            revision=2,
        )
    )
    factory.capability_durable[OTHER_WORKER_KEY] = make_record(
        worker_id=OTHER_WORKER_ID,
        capability_id="aardvark.first",
        provider_reference="a:1",
        revision=2,
    )

    listed = make_registry(factory).list_current(WORKER_ID)

    assert isinstance(listed, tuple)
    # Deterministic order: capability_id, then provider_reference, both
    # compared as plain strings ("3.14.6" sorts before "3.15.0").
    assert [(item.capability_id, item.provider_reference) for item in listed] == [
        ("runtime.python", PROVIDER_REFERENCE),
        ("runtime.python", OTHER_PROVIDER_REFERENCE),
        ("vcs.git", "vcs:git:2.51.0"),
    ]
    assert_reads_did_not_mutate(factory)


def test_reads_never_commit_or_mutate() -> None:
    durable = make_record(revision=3)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable
    registry = make_registry(factory)

    registry.get_current(DEFAULT_KEY)
    registry.list_current(WORKER_ID)

    assert_reads_did_not_mutate(factory)
    assert factory.capability_durable[DEFAULT_KEY].model_dump() == durable.model_dump()


# ---------------------------------------------------------------------------
# 6. Revoke: successful transitions
# ---------------------------------------------------------------------------


def _durable_for_revoke(status: CapabilityRecordStatus) -> CapabilityRecord:
    base = make_record(revision=4)
    if status is CapabilityRecordStatus.QUALIFIED:
        return as_qualified(base)
    if status is CapabilityRecordStatus.QUALIFICATION_PENDING:
        return as_pending(base)
    if status is CapabilityRecordStatus.DEGRADED:
        return make_record(
            revision=4,
            status=CapabilityRecordStatus.DEGRADED,
            failure_code=CapabilityFailureCode.OBSERVATION_INCOMPLETE,
        )
    return base


def _assert_revoked_shape(record: CapabilityRecord, durable: CapabilityRecord) -> None:
    assert record.capability_id == durable.capability_id
    assert record.worker_id == durable.worker_id
    assert record.provider_reference == durable.provider_reference
    assert record.provider_fingerprint == durable.provider_fingerprint
    assert record.worker_fingerprint == durable.worker_fingerprint
    assert record.observed_at == durable.observed_at
    assert record.evidence == durable.evidence
    assert record.provenance == durable.provenance
    assert record.status is CapabilityRecordStatus.REVOKED
    assert record.failure_code is CapabilityFailureCode.ELIGIBILITY_REVOKED
    assert record.qualified_at is None
    assert record.valid_until is None
    assert record.qualification_profile_version is None
    assert record.dependency_fingerprint is None
    assert record.revision == 5


@pytest.mark.parametrize(
    "status",
    (*REVOCABLE_STATUSES, CapabilityRecordStatus.UNAVAILABLE),
)
def test_revoke_from_every_allowed_source_produces_the_exact_revoked_record(
    status: CapabilityRecordStatus,
) -> None:
    durable = _durable_for_revoke(status)
    if status is CapabilityRecordStatus.UNAVAILABLE:
        durable = CapabilityRecord(
            **{
                **durable.model_dump(),
                "status": CapabilityRecordStatus.UNAVAILABLE,
                "failure_code": CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
                "provider_fingerprint": PROVIDER_FINGERPRINT,
            },
        )
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    revoked = make_registry(factory).revoke(
        DEFAULT_KEY,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
    )

    _assert_revoked_shape(revoked, durable)
    assert len(factory.require_for_update_calls) == 1
    assert factory.require_for_update_calls[0] == DEFAULT_KEY
    assert len(factory.put_calls) == 1
    stored_candidate, expected_revision = factory.put_calls[0]
    assert expected_revision == 4
    assert stored_candidate.revision == 4
    assert stored_candidate.status is CapabilityRecordStatus.REVOKED
    assert factory.commits == 1
    assert factory.capability_durable[DEFAULT_KEY].revision == 5

def test_revoke_never_fabricates_observed_at() -> None:
    durable = _durable_for_revoke(CapabilityRecordStatus.OBSERVED)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    revoked = make_registry(factory).revoke(
        DEFAULT_KEY,
        correlation_id=CORRELATION_ID,
    )

    assert revoked.observed_at == OBSERVED_AT
    assert revoked.observed_at == durable.observed_at


# ---------------------------------------------------------------------------
# 7. Invalid UNAVAILABLE revoke
# ---------------------------------------------------------------------------


def test_revoking_fingerprintless_unavailable_fails_with_exact_transition_error() -> None:
    transition, _ = domain_errors()
    durable = make_record(
        revision=4,
        status=CapabilityRecordStatus.UNAVAILABLE,
        provider_fingerprint=None,
        failure_code=CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
    )
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    with pytest.raises(transition) as raised:
        make_registry(factory).revoke(
            DEFAULT_KEY,
            correlation_id=CORRELATION_ID,
            causation_id=CAUSATION_ID,
        )

    assert type(raised.value) is transition
    assert str(raised.value) == (
        "revoke requires a capability with a provider fingerprint"
    )
    assert len(factory.require_for_update_calls) == 1
    assert factory.put_calls == []
    assert factory.append_calls == []
    assert factory.commits == 0
    assert factory.capability_durable[DEFAULT_KEY].model_dump() == durable.model_dump()
    assert durable.provider_fingerprint is None


def test_every_registry_created_revocation_carries_a_non_null_fingerprint() -> None:
    sources = (
        CapabilityRecordStatus.OBSERVED,
        CapabilityRecordStatus.QUALIFICATION_PENDING,
        CapabilityRecordStatus.QUALIFIED,
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE,
    )
    for status in sources:
        durable = _durable_for_revoke(status)
        if status is CapabilityRecordStatus.UNAVAILABLE:
            durable = CapabilityRecord(
                **{
                    **durable.model_dump(),
                    "status": CapabilityRecordStatus.UNAVAILABLE,
                    "failure_code": CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
                    "provider_fingerprint": PROVIDER_FINGERPRINT,
                },
            )
        factory = FakeUowFactory()
        factory.capability_durable[DEFAULT_KEY] = durable

        revoked = make_registry(factory).revoke(
            DEFAULT_KEY,
            correlation_id=CORRELATION_ID,
        )

        assert revoked.provider_fingerprint is not None
        assert revoked.provider_fingerprint == durable.provider_fingerprint

# ---------------------------------------------------------------------------
# 8. Repeated revoke
# ---------------------------------------------------------------------------


def test_repeated_revoke_is_idempotent_without_writes_or_commit() -> None:
    transition, _ = domain_errors()
    durable = as_revoked(make_record(revision=2))
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    result = make_registry(factory).revoke(
        DEFAULT_KEY,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
    )

    assert result.model_dump() == durable.model_dump()
    assert factory.put_calls == []
    assert factory.append_calls == []
    assert factory.commits == 0
    assert factory.capability_durable[DEFAULT_KEY].revision == 2
    assert transition is not None  # no transition error raised for REVOKED


# ---------------------------------------------------------------------------
# 9. Clear revocation
# ---------------------------------------------------------------------------


def _durable_revoked_for_clear() -> CapabilityRecord:
    return as_revoked(make_record(revision=3))


def test_clear_revocation_produces_the_exact_observed_record() -> None:
    durable = _durable_revoked_for_clear()
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    cleared = make_registry(factory).clear_revocation(
        DEFAULT_KEY,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
    )

    assert cleared.capability_id == durable.capability_id
    assert cleared.worker_id == durable.worker_id
    assert cleared.provider_reference == durable.provider_reference
    assert cleared.provider_fingerprint == durable.provider_fingerprint
    assert cleared.provider_fingerprint is not None
    assert cleared.worker_fingerprint == durable.worker_fingerprint
    assert cleared.evidence == durable.evidence
    assert cleared.provenance == durable.provenance
    assert cleared.observed_at == durable.observed_at
    assert cleared.status is CapabilityRecordStatus.OBSERVED
    assert cleared.failure_code is None
    assert cleared.qualified_at is None
    assert cleared.valid_until is None
    assert cleared.qualification_profile_version is None
    assert cleared.dependency_fingerprint is None
    assert cleared.revision == 4
    assert len(factory.put_calls) == 1
    stored_candidate, expected_revision = factory.put_calls[0]
    assert expected_revision == 3
    assert stored_candidate.revision == 3
    assert stored_candidate.status is CapabilityRecordStatus.OBSERVED
    assert factory.commits == 1
    assert factory.capability_durable[DEFAULT_KEY].revision == 4


@pytest.mark.parametrize("status", CLEAR_REJECTION_STATUSES)
def test_clear_revocation_rejects_every_non_revoked_state(
    status: CapabilityRecordStatus,
) -> None:
    transition, _ = domain_errors()
    durable = _durable_for_revoke(status)
    if status is CapabilityRecordStatus.UNAVAILABLE:
        durable = CapabilityRecord(
            **{
                **durable.model_dump(),
                "status": CapabilityRecordStatus.UNAVAILABLE,
                "failure_code": CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
                "provider_fingerprint": PROVIDER_FINGERPRINT,
            },
        )
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    with pytest.raises(transition) as raised:
        make_registry(factory).clear_revocation(
            DEFAULT_KEY,
            correlation_id=CORRELATION_ID,
        )

    assert type(raised.value) is transition
    assert str(raised.value) == "clear_revocation requires REVOKED capability"
    assert factory.put_calls == []
    assert factory.append_calls == []
    assert factory.commits == 0
    assert factory.capability_durable[DEFAULT_KEY].model_dump() == durable.model_dump()

# ---------------------------------------------------------------------------
# 10. Audit records and transaction atomicity
# ---------------------------------------------------------------------------


def audit_module() -> ModuleType:
    return importlib.import_module("orchestrator.operational.contracts.audit")


def _assert_transition_audit_shape(
    record: OperationalAuditRecord,
) -> None:
    audit_contracts = audit_module()
    event_type = audit_contracts.OperationalAuditEventType
    code = audit_contracts.OperationalAuditCode

    assert record.audit_id == AUDIT_ID
    assert record.system_identity_id == SYSTEM_IDENTITY_ID
    assert record.worker_id == WORKER_ID
    assert record.capability_id == DEFAULT_KEY.capability_id
    assert record.correlation_id == CORRELATION_ID
    assert record.report_id is None
    assert record.decision_id is None
    assert record.transition_id is None
    assert record.evidence_reference is None
    assert record.event_type in (event_type.CAPABILITY_REVOKED,
                                 event_type.CAPABILITY_REVOCATION_CLEARED)


def test_revoke_appends_the_exact_audit_record_in_the_same_uow() -> None:
    from orchestrator.operational.contracts.audit import (
        OperationalAuditCode,
        OperationalAuditEventType,
        OperationalAuditRecord,
    )

    durable = _durable_for_revoke(CapabilityRecordStatus.QUALIFIED)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    make_registry(factory).revoke(
        DEFAULT_KEY,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
    )

    assert len(factory.append_calls) == 1
    record = factory.append_calls[0]
    assert isinstance(record, OperationalAuditRecord)
    assert record.event_type is OperationalAuditEventType.CAPABILITY_REVOKED
    assert record.code is OperationalAuditCode.CAPABILITY_REVOKED
    _assert_transition_audit_shape(record)
    unit = factory.created[0]
    assert unit.capabilities.put_calls and unit.audit.append_calls
    assert unit.log == [
        ("capabilities.require_for_update", DEFAULT_KEY),
        ("capabilities.put", DEFAULT_KEY, 4),
        ("audit.append", AUDIT_ID),
        "commit",
    ]

def test_clear_revocation_appends_the_exact_audit_record_in_the_same_uow() -> None:
    from orchestrator.operational.contracts.audit import (
        OperationalAuditCode,
        OperationalAuditEventType,
    )

    durable = _durable_revoked_for_clear()
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    make_registry(factory).clear_revocation(
        DEFAULT_KEY,
        correlation_id=CORRELATION_ID,
    )

    record = factory.append_calls[0]
    assert record.event_type is OperationalAuditEventType.CAPABILITY_REVOCATION_CLEARED
    assert record.code is OperationalAuditCode.CAPABILITY_REVOCATION_CLEARED
    _assert_transition_audit_shape(record)
    unit = factory.created[0]
    assert unit.log == [
        ("capabilities.require_for_update", DEFAULT_KEY),
        ("capabilities.put", DEFAULT_KEY, 3),
        ("audit.append", AUDIT_ID),
        "commit",
    ]


def test_audit_causation_falls_back_exactly_to_correlation() -> None:
    durable = _durable_for_revoke(CapabilityRecordStatus.OBSERVED)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    make_registry(factory).revoke(DEFAULT_KEY, correlation_id=CORRELATION_ID)

    record = factory.append_calls[0]
    assert record.causation_id == CORRELATION_ID
    assert record.causation_id is not None


def test_audit_causation_preserves_explicit_causation() -> None:
    durable = _durable_for_revoke(CapabilityRecordStatus.OBSERVED)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    make_registry(factory).revoke(
        DEFAULT_KEY,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
    )

    assert factory.append_calls[0].causation_id == CAUSATION_ID


def test_audit_never_has_null_causation() -> None:
    for method in ("revoke", "clear_revocation"):
        if method == "revoke":
            durable = _durable_for_revoke(CapabilityRecordStatus.OBSERVED)
        else:
            durable = _durable_revoked_for_clear()
        factory = FakeUowFactory()
        factory.capability_durable[DEFAULT_KEY] = durable

        getattr(make_registry(factory), method)(
            DEFAULT_KEY,
            correlation_id=CORRELATION_ID,
        )

        assert factory.append_calls[0].causation_id is not None


def test_each_real_transition_consumes_exactly_one_clock_and_uuid_call() -> None:
    clock = ClockDouble()
    uuids = UuidDouble()
    durable = _durable_for_revoke(CapabilityRecordStatus.OBSERVED)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable
    registry = registry_module().CapabilityRegistry(
        factory,
        SYSTEM_IDENTITY_ID,
        clock,
        uuids,
    )

    registry.revoke(DEFAULT_KEY, correlation_id=CORRELATION_ID)

    assert clock.calls == 1
    assert uuids.calls == 1
    assert factory.append_calls[0].occurred_at == CLOCK_VALUE


def test_reads_consume_no_clock_or_uuid_and_no_audit() -> None:
    clock = ClockDouble()
    uuids = UuidDouble()
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = make_record(revision=2)
    registry = registry_module().CapabilityRegistry(
        factory,
        SYSTEM_IDENTITY_ID,
        clock,
        uuids,
    )

    registry.get_current(DEFAULT_KEY)
    registry.list_current(WORKER_ID)

    assert clock.calls == 0
    assert uuids.calls == 0
    assert factory.append_calls == []


def test_revoke_provenance_is_exactly_the_approved_entry() -> None:
    durable = _durable_for_revoke(CapabilityRecordStatus.DEGRADED)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    make_registry(factory).revoke(
        DEFAULT_KEY,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
    )

    assert factory.append_calls[0].provenance == (
        ProvenanceEntry(
            key="source",
            value="orchestrator.capability_registry.revoke",
        ),
    )


def test_clear_provenance_is_exactly_the_approved_entry() -> None:
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = _durable_revoked_for_clear()

    make_registry(factory).clear_revocation(
        DEFAULT_KEY,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
    )

    assert factory.append_calls[0].provenance == (
        ProvenanceEntry(
            key="source",
            value="orchestrator.capability_registry.clear_revocation",
        ),
    )

def test_transition_audit_uses_append_and_never_accepts_add() -> None:
    from pathlib import Path

    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = _durable_for_revoke(
        CapabilityRecordStatus.OBSERVED,
    )

    make_registry(factory).revoke(DEFAULT_KEY, correlation_id=CORRELATION_ID)

    unit = factory.created[0]
    assert unit.audit.append_calls != []
    assert not hasattr(unit.audit, "add")
    source = Path(registry_module().__file__).read_text(encoding="utf-8")
    assert "audit.add(" not in source
    assert ".append(" in source


def test_capability_mutation_and_audit_share_exactly_one_uow_and_one_commit() -> None:
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = _durable_for_revoke(
        CapabilityRecordStatus.OBSERVED,
    )

    make_registry(factory).revoke(
        DEFAULT_KEY,
        correlation_id=CORRELATION_ID,
        causation_id=CAUSATION_ID,
    )

    assert len(factory.created) == 1
    unit = factory.created[0]
    assert unit.commits == 1
    assert len(unit.capabilities.put_calls) == 1
    assert len(unit.audit.append_calls) == 1
    assert unit.log == [
        ("capabilities.require_for_update", DEFAULT_KEY),
        ("capabilities.put", DEFAULT_KEY, 4),
        ("audit.append", AUDIT_ID),
        "commit",
    ]


def test_reads_do_not_open_a_mutating_transaction_or_commit() -> None:
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = make_record(revision=2)
    registry = make_registry(factory)

    registry.get_current(DEFAULT_KEY)
    registry.list_current(WORKER_ID)

    for unit in factory.created:
        assert unit.commits == 0
        assert unit.capabilities.add_calls == []
        assert unit.capabilities.put_calls == []
        assert unit.audit.append_calls == []
        assert "commit" not in unit.log


# ---------------------------------------------------------------------------
# 11. Failure atomicity, rollback and no-retry guarantees
# ---------------------------------------------------------------------------


def test_invalid_candidate_occurs_before_add_put_or_audit() -> None:
    _, candidate_error = domain_errors()
    factory = FakeUowFactory()

    with pytest.raises(candidate_error) as raised:
        make_registry(factory).ingest((make_record(revision=2),))

    assert type(raised.value) is candidate_error
    assert str(raised.value) == "new capability candidate requires revision 1"
    assert factory.add_calls == []
    assert factory.put_calls == []
    assert factory.append_calls == []
    assert factory.commits == 0
    assert factory.capability_durable == {}


def test_invalid_transition_occurs_before_put_audit_and_commit() -> None:
    transition, _ = domain_errors()
    durable = make_record(
        revision=2,
        status=CapabilityRecordStatus.UNAVAILABLE,
        provider_fingerprint=None,
        failure_code=CapabilityFailureCode.OBSERVATION_UNAVAILABLE,
    )
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable

    with pytest.raises(transition):
        make_registry(factory).revoke(DEFAULT_KEY, correlation_id=CORRELATION_ID)

    assert factory.put_calls == []
    assert factory.append_calls == []
    assert factory.commits == 0
    assert factory.capability_durable[DEFAULT_KEY].model_dump() == durable.model_dump()


def test_optimistic_concurrency_error_propagates_unchanged_without_retry() -> None:
    durable = make_record(revision=2)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable
    factory.fail_put_key = DEFAULT_KEY
    changed = make_record(revision=3, observed_at=LATER_OBSERVED_AT)

    with pytest.raises(OptimisticConcurrencyError) as raised:
        make_registry(factory).ingest((changed,))

    assert str(raised.value) == "durable revision moved"
    assert len(factory.put_calls) == 1
    assert factory.commits == 0
    assert factory.capability_durable[DEFAULT_KEY].model_dump() == durable.model_dump()


def test_audit_failure_rolls_back_the_capability_transition() -> None:
    durable = make_record(revision=2)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable
    factory.fail_append = True

    with pytest.raises(RuntimeError, match="audit append failed"):
        make_registry(factory).revoke(DEFAULT_KEY, correlation_id=CORRELATION_ID)

    assert factory.append_calls == []
    assert len(factory.put_calls) == 1
    assert factory.commits == 0
    assert factory.capability_durable[DEFAULT_KEY].model_dump() == durable.model_dump()
    unit = factory.created[0]
    assert unit.capabilities.pending == {}
    assert unit.audit.pending == []
    assert unit.rollbacks == 1


def test_commit_failure_rolls_back_the_whole_transaction() -> None:
    durable = make_record(revision=2)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable
    factory.fail_commit = True

    with pytest.raises(OperationalPersistenceError):
        make_registry(factory).revoke(DEFAULT_KEY, correlation_id=CORRELATION_ID)

    assert factory.commits == 0
    assert factory.capability_durable[DEFAULT_KEY].model_dump() == durable.model_dump()
    assert factory.audit_durable == []
    unit = factory.created[0]
    assert unit.capabilities.pending == {}
    assert unit.audit.pending == []
    assert unit.rollbacks == 1


def test_no_partial_durable_capability_or_audit_state_after_failure() -> None:
    durable = make_record(revision=2)
    factory = FakeUowFactory()
    factory.capability_durable[DEFAULT_KEY] = durable
    factory.fail_commit = True

    with pytest.raises(OperationalPersistenceError):
        make_registry(factory).revoke(DEFAULT_KEY, correlation_id=CORRELATION_ID)

    assert factory.audit_durable == []
    assert list(factory.capability_durable) == [DEFAULT_KEY]
    assert factory.capability_durable[DEFAULT_KEY].model_dump() == durable.model_dump()


# ---------------------------------------------------------------------------
# 12. Missing durable record
# ---------------------------------------------------------------------------


def test_revoke_missing_record_propagates_persistence_error() -> None:
    factory = FakeUowFactory()

    with pytest.raises(OperationalPersistenceError) as raised:
        make_registry(factory).revoke(DEFAULT_KEY, correlation_id=CORRELATION_ID)

    assert type(raised.value) is OperationalPersistenceError
    assert str(raised.value) == "capability record not found"
    assert factory.require_for_update_calls == [DEFAULT_KEY]
    assert factory.put_calls == []
    assert factory.append_calls == []
    assert factory.commits == 0
    assert len(factory.created) == 1
    assert factory.capability_durable == {}
    assert factory.audit_durable == []


def test_clear_revocation_missing_record_propagates_persistence_error() -> None:
    factory = FakeUowFactory()

    with pytest.raises(OperationalPersistenceError) as raised:
        make_registry(factory).clear_revocation(
            DEFAULT_KEY,
            correlation_id=CORRELATION_ID,
        )

    assert type(raised.value) is OperationalPersistenceError
    assert str(raised.value) == "capability record not found"
    assert factory.require_for_update_calls == [DEFAULT_KEY]
    assert factory.put_calls == []
    assert factory.append_calls == []
    assert factory.commits == 0
    assert len(factory.created) == 1
    assert factory.capability_durable == {}
    assert factory.audit_durable == []
