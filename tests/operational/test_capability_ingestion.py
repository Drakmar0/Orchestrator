"""Task 7 tests: deterministic capability observation ingestion."""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TypeAlias
from uuid import UUID

import pytest
from pydantic import ValidationError

from orchestrator.contracts.discovery import (
    DiscoveryEvidence,
    EnvironmentSnapshot,
    HardwareSnapshot,
    ResourceSnapshot,
    RuntimeObservation,
    RuntimeSnapshot,
    SoftwareSnapshot,
)
from orchestrator.contracts.identity import IdentityType
from orchestrator.contracts.runtime import LocalRuntimeSnapshot
from orchestrator.contracts.security import (
    IdentitySnapshot,
    ProvenanceEntry,
    SecurityContext,
    TrustState,
)
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import Worker, WorkerStatus, WorkerType
from orchestrator.operational.capability_ingestion import (
    CapabilityObservationIngestor,
)
from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)

_BASE = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)
WORKER_ID = UUID("00000000-0000-0000-0000-000000000101")
FOREIGN_WORKER_ID = UUID("00000000-0000-0000-0000-000000000201")
SYSTEM_IDENTITY_ID = UUID("00000000-0000-0000-0000-000000000001")
WORKER_IDENTITY_ID = UUID("00000000-0000-0000-0000-000000000102")
WORKER_FINGERPRINT = "sha256:" + "a" * 64
OTHER_WORKER_FINGERPRINT = "sha256:" + "c" * 64
DEPENDENCY_FINGERPRINT = "sha256:" + "b" * 64
STATE_DIR = Path("C:/Users/tester/AppData/Local/Orchestrator/state")
PYTHON_PATH = "C:\\Users\\tester\\AppData\\Local\\Programs\\Python\\python.exe"
OTHER_PYTHON_PATH = "C:\\Python315\\python.exe"

_RUNTIME_CAPABILITIES: dict[str, tuple[str, str, str]] = {
    "Python": ("runtime.python", PYTHON_PATH, "3.14.6"),
    "Git": ("vcs.git", "C:\\Program Files\\Git\\cmd\\git.exe", "2.51.0"),
    "PowerShell": (
        "shell.powershell",
        "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
        "7.5.2",
    ),
    "Node.js": ("runtime.node", "C:\\Program Files\\nodejs\\node.exe", "24.6.0"),
    "npm": ("runtime.npm", "C:\\Program Files\\nodejs\\npm.cmd", "11.5.1"),
    "VS Code": (
        "editor.vscode",
        "C:\\Users\\tester\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe",
        "1.103.0",
    ),
    "Docker": (
        "container.docker",
        "C:\\Program Files\\Docker\\Docker\\resources\\bin\\docker.exe",
        "28.3.0",
    ),
}

_APPROVED_CAPABILITY_IDS = (
    "container.docker",
    "editor.vscode",
    "os.windows",
    "runtime.node",
    "runtime.npm",
    "runtime.python",
    "shell.powershell",
    "storage.local",
    "vcs.git",
)

_DEFAULT_PATH = object()


def aware_time(minutes: int = 0) -> datetime:
    return _BASE + timedelta(minutes=minutes)


def discovery_evidence(
    source: str,
    collector: str,
    *,
    normalized_value: str | int | float | bool | None,
    timestamp: datetime = _BASE,
    method: str = "stdlib",
    confidence: float = 1.0,
) -> DiscoveryEvidence:
    return DiscoveryEvidence(
        source=source,
        collector=collector,
        timestamp=timestamp,
        method=method,
        confidence=confidence,
        normalized_value=normalized_value,
    )


def observation_evidence(
    name: str,
    *,
    available: bool,
    version: str | None,
    timestamp: datetime = _BASE,
) -> tuple[DiscoveryEvidence, ...]:
    entries = [
        discovery_evidence(
            f"runtime.{name.lower().replace(' ', '')}.available",
            "runtime",
            normalized_value=available,
            timestamp=timestamp,
            method="shutil.which",
        ),
    ]
    if available:
        entries.append(
            discovery_evidence(
                f"runtime.{name.lower().replace(' ', '')}.version",
                "runtime",
                normalized_value=version,
                timestamp=timestamp,
                method="fixed-version-command",
                confidence=1.0 if version is not None else 0.25,
            ),
        )
    return tuple(entries)


def runtime_observation(
    name: str,
    *,
    available: bool = True,
    version: str | None = "1.0",
    path: str | None | object = _DEFAULT_PATH,
    architecture: str | None = "64bit",
    evidence: tuple[DiscoveryEvidence, ...] | None = None,
    timestamp: datetime = _BASE,
) -> RuntimeObservation:
    if path is _DEFAULT_PATH:
        path = _RUNTIME_CAPABILITIES[name][1]
    if not available:
        path = None
        version = None
        architecture = None
    if evidence is None:
        evidence = observation_evidence(
            name,
            available=available,
            version=version,
            timestamp=timestamp,
        )
    return RuntimeObservation(
        name=name,
        path=path,  # type: ignore[arg-type]
        version=version,
        architecture=architecture,
        available=available,
        evidence=evidence,
    )


def all_runtime_observations(
    *,
    docker_available: bool = True,
    timestamp: datetime = _BASE,
) -> tuple[RuntimeObservation, ...]:
    return tuple(
        runtime_observation(
            name,
            available=(name != "Docker" or docker_available),
            version=facts[2],
            timestamp=timestamp,
        )
        for name, facts in _RUNTIME_CAPABILITIES.items()
    )


def environment_snapshot(
    *,
    os_name: str = "Windows",
    collected_at: datetime = _BASE,
) -> EnvironmentSnapshot:
    return EnvironmentSnapshot(
        collected_at=collected_at,
        os_name=os_name,
        os_version="11",
        architecture="AMD64",
        hostname="ROGFLOWX13",
        locale="es-CL",
        timezone="America/Santiago",
        python_version="3.14.6",
        process_architecture="64bit",
        evidence=(
            discovery_evidence(
                "platform.system",
                "environment",
                normalized_value=os_name,
            ),
        ),
    )


def hardware_snapshot(collected_at: datetime = _BASE) -> HardwareSnapshot:
    return HardwareSnapshot(
        collected_at=collected_at,
        manufacturer=None,
        model=None,
        cpu_name=None,
        storage=(),
        accelerators=(),
        firmware_version=None,
        network_interfaces=(),
        power_source=None,
        evidence=(
            discovery_evidence("platform", "hardware", normalized_value="fixed"),
        ),
    )


def software_snapshot(collected_at: datetime = _BASE) -> SoftwareSnapshot:
    return SoftwareSnapshot(
        collected_at=collected_at,
        products=(),
        evidence=(
            discovery_evidence("registry", "software", normalized_value="fixed"),
        ),
    )


def resource_snapshot(collected_at: datetime = _BASE) -> ResourceSnapshot:
    return ResourceSnapshot(
        collected_at=collected_at,
        metrics=(),
        evidence=(
            discovery_evidence("psutil", "resources", normalized_value="fixed"),
        ),
    )


def local_snapshot(
    runtimes: tuple[RuntimeObservation, ...],
    *,
    os_name: str = "Windows",
    collected_at: datetime = _BASE,
    runtime_collected_at: datetime = _BASE,
    created_at: datetime | None = None,
    worker_id: UUID = WORKER_ID,
    worker_fingerprint: str = WORKER_FINGERPRINT,
) -> LocalRuntimeSnapshot:
    resolved_created_at = created_at if created_at is not None else aware_time(1)
    return LocalRuntimeSnapshot(
        system_identity=IdentitySnapshot(
            identity_id=SYSTEM_IDENTITY_ID,
            identity_type=IdentityType.SYSTEM,
            name="Orchestrator",
            owner="local-user",
            origin="local",
            trust_level=50,
            status="ACTIVE",
            provenance=(ProvenanceEntry(key="source", value="test"),),
        ),
        worker=Worker(
            worker_id=worker_id,
            system_identity_id=SYSTEM_IDENTITY_ID,
            identity=IdentitySnapshot(
                identity_id=WORKER_IDENTITY_ID,
                identity_type=IdentityType.WORKER,
                name="Worker-001",
                owner="local-user",
                origin="local",
                trust_level=25,
                status="ACTIVE",
                provenance=(ProvenanceEntry(key="source", value="test"),),
            ),
            worker_type=WorkerType.LOCAL_MACHINE,
            status=WorkerStatus.ACTIVE,
            trust_state=TrustState.UNVERIFIED,
            health=HealthState.HEALTHY,
            fingerprint=worker_fingerprint,
            inventory_reference="snapshot:inventory",
            resources_reference="snapshot:resources",
            capability_observations=(),
            observed_at=resolved_created_at,
            provenance=(ProvenanceEntry(key="source", value="test"),),
        ),
        environment=environment_snapshot(
            os_name=os_name,
            collected_at=collected_at,
        ),
        hardware=hardware_snapshot(collected_at),
        software=software_snapshot(collected_at),
        runtimes=RuntimeSnapshot(
            collected_at=runtime_collected_at,
            runtimes=runtimes,
            evidence=(
                discovery_evidence("runtime", "runtime", normalized_value="fixed"),
            ),
        ),
        resources=resource_snapshot(collected_at),
        security_context=SecurityContext(
            trust_state=TrustState.UNVERIFIED,
            identity_integrity=True,
            provenance=(ProvenanceEntry(key="source", value="test"),),
        ),
        health=HealthState.HEALTHY,
        capabilities=(),
        evidence=(),
        created_at=resolved_created_at,
    )


def runtime_snapshot(
    *,
    docker_available: bool = True,
    timestamp: datetime = _BASE,
) -> LocalRuntimeSnapshot:
    return local_snapshot(
        all_runtime_observations(
            docker_available=docker_available,
            timestamp=timestamp,
        ),
        collected_at=timestamp,
        runtime_collected_at=timestamp,
    )


INGESTOR = CapabilityObservationIngestor()

_BASE_RECORDS = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())


def find(
    records: tuple[CapabilityRecord, ...],
    capability_id: str,
) -> CapabilityRecord:
    matches = [
        record for record in records if record.capability_id == capability_id
    ]
    assert len(matches) == 1, f"expected one {capability_id} record"
    return matches[0]


def rebuild(record: CapabilityRecord, **updates: object) -> CapabilityRecord:
    return CapabilityRecord(**{**record.model_dump(), **updates})


def as_qualified(record: CapabilityRecord) -> CapabilityRecord:
    return rebuild(
        record,
        status=CapabilityRecordStatus.QUALIFIED,
        qualified_at=record.observed_at,
        valid_until=record.observed_at + timedelta(hours=24),
        qualification_profile_version="1",
        dependency_fingerprint=DEPENDENCY_FINGERPRINT,
    )


def as_revoked(record: CapabilityRecord) -> CapabilityRecord:
    return rebuild(
        record,
        status=CapabilityRecordStatus.REVOKED,
        failure_code=CapabilityFailureCode.ELIGIBILITY_REVOKED,
    )


QUALIFIED_PYTHON = as_qualified(find(_BASE_RECORDS, "runtime.python"))
REVOKED_GIT = as_revoked(find(_BASE_RECORDS, "vcs.git"))


def test_ingestion_keeps_node_and_npm_separate() -> None:
    records = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())

    assert {record.capability_id for record in records} >= {
        "runtime.node",
        "runtime.npm",
    }


def test_ingestion_preserves_fresh_qualification_and_revocation() -> None:
    records = INGESTOR.ingest(
        runtime_snapshot(),
        STATE_DIR,
        (QUALIFIED_PYTHON, REVOKED_GIT),
    )

    assert find(records, "runtime.python").status is CapabilityRecordStatus.QUALIFIED
    assert find(records, "vcs.git").status is CapabilityRecordStatus.REVOKED


@pytest.mark.parametrize(
    ("runtime_name", "capability_id"),
    sorted((name, facts[0]) for name, facts in _RUNTIME_CAPABILITIES.items()),
)
def test_seven_runtime_mapping_produces_approved_capability_id(
    runtime_name: str,
    capability_id: str,
) -> None:
    snapshot = local_snapshot((runtime_observation(runtime_name),))

    records = INGESTOR.ingest(snapshot, STATE_DIR, ())

    record = find(records, capability_id)
    assert record.capability_id == capability_id
    assert record.status is CapabilityRecordStatus.OBSERVED
    assert record.failure_code is None
    assert record.provider_fingerprint is not None


def test_full_observation_set_has_exactly_nine_canonical_records() -> None:
    records = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())

    assert tuple(record.capability_id for record in records) == (
        _APPROVED_CAPABILITY_IDS
    )


@pytest.mark.parametrize("os_name", ["Windows", "windows"])
def test_os_windows_is_observed_case_insensitively(os_name: str) -> None:
    snapshot = local_snapshot((), os_name=os_name)

    record = find(INGESTOR.ingest(snapshot, STATE_DIR, ()), "os.windows")

    assert record.status is CapabilityRecordStatus.OBSERVED
    assert record.failure_code is None


def test_non_windows_os_is_unavailable() -> None:
    snapshot = local_snapshot((), os_name="Linux")

    record = find(INGESTOR.ingest(snapshot, STATE_DIR, ()), "os.windows")

    assert record.status is CapabilityRecordStatus.UNAVAILABLE
    assert record.failure_code is CapabilityFailureCode.OBSERVATION_UNAVAILABLE
    assert record.provider_fingerprint is None


def test_storage_local_observes_provider_without_personal_path() -> None:
    records = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())

    record = find(records, "storage.local")
    assert record.status is CapabilityRecordStatus.OBSERVED
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", record.provider_reference)
    assert record.provider_fingerprint is not None
    dumps = "".join(item.model_dump_json() for item in records)
    assert str(STATE_DIR) not in dumps
    assert "Users" not in dumps


def test_version_change_preserves_provider_and_drops_qualification() -> None:
    updated = tuple(
        runtime_observation("Python", version="3.15.0")
        if name == "Python"
        else observation
        for name, observation in (
            (item.name, item) for item in all_runtime_observations()
        )
    )
    snapshot = local_snapshot(updated)

    records = INGESTOR.ingest(snapshot, STATE_DIR, (QUALIFIED_PYTHON,))

    record = find(records, "runtime.python")
    assert record.status is CapabilityRecordStatus.OBSERVED
    assert record.provider_reference == QUALIFIED_PYTHON.provider_reference
    assert record.provider_fingerprint != QUALIFIED_PYTHON.provider_fingerprint
    assert record.qualified_at is None
    assert record.valid_until is None
    assert record.qualification_profile_version is None
    assert record.dependency_fingerprint is None
    assert record.revision == QUALIFIED_PYTHON.revision + 1


def test_worker_fingerprint_change_drops_qualification() -> None:
    snapshot = local_snapshot(
        all_runtime_observations(),
        worker_fingerprint=OTHER_WORKER_FINGERPRINT,
    )

    records = INGESTOR.ingest(snapshot, STATE_DIR, (QUALIFIED_PYTHON,))

    record = find(records, "runtime.python")
    assert record.status is CapabilityRecordStatus.OBSERVED
    assert record.worker_fingerprint == OTHER_WORKER_FINGERPRINT
    assert record.qualified_at is None
    assert record.valid_until is None
    assert record.qualification_profile_version is None


def test_path_change_creates_new_provider_and_marks_old_unavailable() -> None:
    observations = tuple(
        runtime_observation("Python", path=OTHER_PYTHON_PATH)
        if name == "Python"
        else runtime_observation(name)
        for name in _RUNTIME_CAPABILITIES
    )
    snapshot = local_snapshot(observations)

    records = INGESTOR.ingest(snapshot, STATE_DIR, (QUALIFIED_PYTHON,))

    pythons = [
        record for record in records if record.capability_id == "runtime.python"
    ]
    new_provider = [
        record
        for record in pythons
        if record.provider_reference != QUALIFIED_PYTHON.provider_reference
    ]
    old_provider = [
        record
        for record in pythons
        if record.provider_reference == QUALIFIED_PYTHON.provider_reference
    ]
    assert len(new_provider) == 1
    assert len(old_provider) == 1
    assert new_provider[0].status is CapabilityRecordStatus.OBSERVED
    assert new_provider[0].provider_fingerprint is not None
    assert old_provider[0].status is CapabilityRecordStatus.UNAVAILABLE
    assert old_provider[0].failure_code is (
        CapabilityFailureCode.OBSERVATION_UNAVAILABLE
    )
    assert old_provider[0].provider_fingerprint is None


def test_available_runtime_without_version_is_degraded() -> None:
    snapshot = local_snapshot((runtime_observation("Python", version=None),))

    record = find(INGESTOR.ingest(snapshot, STATE_DIR, ()), "runtime.python")

    assert record.status is CapabilityRecordStatus.DEGRADED
    assert record.failure_code is CapabilityFailureCode.OBSERVATION_INCOMPLETE
    assert record.provider_fingerprint is not None


def test_available_runtime_without_path_is_unavailable() -> None:
    snapshot = local_snapshot((runtime_observation("Python", path=None),))

    record = find(INGESTOR.ingest(snapshot, STATE_DIR, ()), "runtime.python")

    assert record.status is CapabilityRecordStatus.UNAVAILABLE
    assert record.failure_code is CapabilityFailureCode.OBSERVATION_UNAVAILABLE
    assert record.provider_fingerprint is None


@pytest.mark.parametrize(
    ("runtime_name", "expected_reference"),
    [
        ("Python", "runtime:python:unavailable"),
        ("Node.js", "runtime:node.js:unavailable"),
        ("npm", "runtime:npm:unavailable"),
    ],
)
def test_unavailable_runtime_uses_stable_logical_reference(
    runtime_name: str,
    expected_reference: str,
) -> None:
    snapshot = local_snapshot((runtime_observation(runtime_name, available=False),))

    record = find(
        INGESTOR.ingest(snapshot, STATE_DIR, ()),
        _RUNTIME_CAPABILITIES[runtime_name][0],
    )

    assert record.status is CapabilityRecordStatus.UNAVAILABLE
    assert record.provider_reference == expected_reference
    assert record.provider_fingerprint is None


def test_disappeared_provider_becomes_unavailable() -> None:
    base = find(_BASE_RECORDS, "vcs.git")
    snapshot = local_snapshot(
        tuple(
            runtime_observation(name, available=False)
            if name == "Git"
            else runtime_observation(name)
            for name in _RUNTIME_CAPABILITIES
        ),
    )

    records = INGESTOR.ingest(snapshot, STATE_DIR, (base,))

    disappeared = [
        record
        for record in records
        if record.capability_id == "vcs.git"
        and record.provider_reference == base.provider_reference
    ]
    assert len(disappeared) == 1
    assert disappeared[0].status is CapabilityRecordStatus.UNAVAILABLE
    assert disappeared[0].failure_code is (
        CapabilityFailureCode.OBSERVATION_UNAVAILABLE
    )
    assert disappeared[0].provider_fingerprint is None
    assert disappeared[0].qualified_at is None
    assert disappeared[0].revision == base.revision + 1


def test_active_pending_claim_is_not_overwritten() -> None:
    pending = rebuild(
        find(_BASE_RECORDS, "runtime.python"),
        status=CapabilityRecordStatus.QUALIFICATION_PENDING,
    )

    records = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, (pending,))

    assert find(records, "runtime.python") == pending


def test_absent_revoked_provider_is_never_recovered() -> None:
    revoked_docker = as_revoked(find(_BASE_RECORDS, "container.docker"))
    snapshot = local_snapshot(all_runtime_observations(docker_available=False))

    records = INGESTOR.ingest(snapshot, STATE_DIR, (revoked_docker,))

    preserved = [
        record
        for record in records
        if record.capability_id == "container.docker"
        and record.provider_reference == revoked_docker.provider_reference
    ]
    assert len(preserved) == 1
    assert preserved[0] == revoked_docker


def test_output_uses_canonical_ordering() -> None:
    records = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())

    keys = [
        (record.capability_id, record.provider_reference) for record in records
    ]
    assert keys == sorted(keys)


def test_worker_identity_and_fingerprint_are_preserved() -> None:
    records = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())

    assert {record.worker_id for record in records} == {WORKER_ID}
    assert {record.worker_fingerprint for record in records} == {
        WORKER_FINGERPRINT,
    }


def test_capability_ids_remain_provider_neutral() -> None:
    records = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())

    assert {record.capability_id for record in records} == set(
        _APPROVED_CAPABILITY_IDS,
    )
    dumps = "".join(record.model_dump_json() for record in records)
    for capability_id in (record.capability_id for record in records):
        assert capability_id in _APPROVED_CAPABILITY_IDS
        assert ".exe" not in capability_id
        assert capability_id == capability_id.strip()
    assert "python.exe" not in dumps.lower().replace("runtime.python", "")


def test_evidence_is_preserved_canonically_and_deduplicated() -> None:
    available = discovery_evidence(
        "runtime.python.available",
        "runtime",
        normalized_value=True,
        method="shutil.which",
    )
    version = discovery_evidence(
        "runtime.python.version",
        "runtime",
        normalized_value="3.14.6",
        method="fixed-version-command",
    )
    snapshot = local_snapshot(
        (
            runtime_observation(
                "Python",
                evidence=(available, version, available),
            ),
        ),
    )

    record = find(INGESTOR.ingest(snapshot, STATE_DIR, ()), "runtime.python")

    assert len(record.evidence) == 2
    assert {entry.source for entry in record.evidence} == {
        "runtime.python.available",
        "runtime.python.version",
    }
    version_entry = next(
        entry
        for entry in record.evidence
        if entry.source == "runtime.python.version"
    )
    assert version_entry.normalized_value == "3.14.6"
    provenance = dict(
        (item.key, item.value) for item in version_entry.provenance
    )
    assert provenance["method"] == "fixed-version-command"
    assert provenance["confidence"] == 1.0
    for entry in record.evidence:
        assert entry.observed_at.utcoffset() == timedelta(0)
        assert entry.diagnostic_excerpt is None
        assert entry.output_digest is None


def test_deterministic_result_for_equivalent_inputs() -> None:
    first = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())
    second = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())

    assert [item.model_dump_json() for item in first] == [
        item.model_dump_json() for item in second
    ]


def test_repeated_ingestion_is_idempotent() -> None:
    first = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())
    second = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, first)

    assert [item.model_dump_json() for item in second] == [
        item.model_dump_json() for item in first
    ]


def test_non_utc_observation_timestamp_is_rejected() -> None:
    snapshot = local_snapshot(
        all_runtime_observations(),
        runtime_collected_at=datetime(
            2026,
            9,
            15,
            14,
            0,
            tzinfo=timezone(timedelta(hours=2)),
        ),
    )

    with pytest.raises(ValidationError):
        INGESTOR.ingest(snapshot, STATE_DIR, ())


def test_relative_state_directory_is_rejected() -> None:
    with pytest.raises(ValueError, match="absolute"):
        INGESTOR.ingest(runtime_snapshot(), Path("relative/state"), ())


def test_unknown_runtime_name_is_ignored() -> None:
    unknown = RuntimeObservation(
        name="Bazel",
        path="C:\\bazel.exe",
        version="1.0",
        architecture="64bit",
        available=True,
        evidence=observation_evidence(
            "Bazel",
            available=True,
            version="1.0",
        ),
    )
    snapshot = local_snapshot((*all_runtime_observations(), unknown))

    records = INGESTOR.ingest(snapshot, STATE_DIR, ())

    assert {record.capability_id for record in records} == set(
        _APPROVED_CAPABILITY_IDS,
    )


def test_foreign_worker_records_pass_through_unchanged() -> None:
    foreign = rebuild(find(_BASE_RECORDS, "vcs.git"), worker_id=FOREIGN_WORKER_ID)

    records = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, (foreign,))

    assert foreign in records
    local_git = [
        record
        for record in records
        if record.capability_id == "vcs.git" and record.worker_id == WORKER_ID
    ]
    assert len(local_git) == 1
    assert local_git[0].status is CapabilityRecordStatus.OBSERVED


def test_fresh_ingestion_never_emits_qualification_state() -> None:
    records = INGESTOR.ingest(runtime_snapshot(), STATE_DIR, ())

    assert {record.status for record in records} <= {
        CapabilityRecordStatus.OBSERVED,
        CapabilityRecordStatus.DEGRADED,
        CapabilityRecordStatus.UNAVAILABLE,
    }
    for record in records:
        assert record.qualified_at is None
        assert record.valid_until is None
        assert record.qualification_profile_version is None


def test_produced_records_are_deeply_immutable() -> None:
    record = find(_BASE_RECORDS, "runtime.python")

    with pytest.raises(ValidationError):
        record.status = CapabilityRecordStatus.UNAVAILABLE
    with pytest.raises(ValidationError):
        record.evidence = ()


def test_missing_evidence_does_not_produce_observed() -> None:
    snapshot = local_snapshot((runtime_observation("Python", evidence=()),))

    record = find(INGESTOR.ingest(snapshot, STATE_DIR, ()), "runtime.python")

    assert record.status is CapabilityRecordStatus.DEGRADED
    assert record.failure_code is CapabilityFailureCode.OBSERVATION_INCOMPLETE
