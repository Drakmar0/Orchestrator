"""Contract tests for Task 18: the self-cleaning local storage probe.

The complete committed contract is pinned here: the exact public surface and
injected dependencies, the configured Orchestrator application/state directory
only, the exact ``104857600`` byte free-space minimum, accessibility checks,
the generated create-new probe file with its exact sentinel read-back, cleanup
on every path where a file may exist, cleanup-failure classification, path and
reparse escape rejection, the exact ``ProbeResult`` and evidence/provenance
contract, the clock/UUID lifecycle, the absence of any mutation outside the
configured root, and the absence of any Task-19 or Task-20 behavior.

``orchestrator.infrastructure.operational.storage_probe`` is resolved lazily
inside test execution through ``importlib.import_module`` so an unimplemented
module fails during execution instead of at collection time, keeping every RED
item attributable to the exact contract that is still missing.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import json
import threading
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.infrastructure.operational.probes import ProbeExecutionError
from orchestrator.operational.contracts.qualification import (
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
)
from orchestrator.operational.probe_environment import ProbeConfigurationError
from orchestrator.operational.profiles import create_initial_profile_catalog

STORAGE_PROBE_MODULE = "orchestrator.infrastructure.operational.storage_probe"

EXPECTED_ALL = (
    "LocalStorageFilesystem",
    "LocalStorageProbe",
    "MINIMUM_FREE_BYTES",
    "StorageFilesystemOperations",
)

# Exact ordered injected dependencies of LocalStorageProbe.__init__.
EXPECTED_DEPENDENCIES = (
    "state_directory",
    "worker_id",
    "provider_reference",
    "filesystem",
    "clock",
    "uuid_factory",
)

MINIMUM_FREE_BYTES = 104857600
EXPECTED_CAPABILITY_ID = "storage.local"
RESOURCE_CHECK_PROBE_ID = "storage.local.resource_check"
SELF_CLEANING_WRITE_PROBE_ID = "storage.local.self_cleaning_write"
EXPECTED_EVIDENCE_SOURCE = "storage_local_probe"
EXPECTED_PROVENANCE_VALUE = "orchestrator.storage_local_probe"
PASS_SELF_CLEANING_VALUE = "storage-local-self-cleaning-ok"
CLEANUP_DIAGNOSTIC = "storage probe cleanup failed"
VERIFICATION_DIAGNOSTIC = "storage probe read-back verification failed"

WORKER_ID = UUID("00000000-0000-0000-0000-000000000c01")
PROVIDER_REFERENCE = "sha256:" + "b" * 64
STARTED_AT = datetime(2026, 9, 24, 12, 0, 0, tzinfo=timezone.utc)
COMPLETED_AT = STARTED_AT + timedelta(seconds=1)
PROBE_RESULT_ID = UUID("00000000-0000-0000-0000-000000000c02")
SECOND_RESULT_ID = UUID("00000000-0000-0000-0000-000000000c03")

# Nothing outside the authorized Task-18 behavior may appear in the module.
FORBIDDEN_SOURCE_FRAGMENTS = (
    "postgres",
    "sqlalchemy",
    "psycopg",
    "alembic",
    "create_all",
    "integrity_probe",
    "qualification_policy",
    "readiness",
    "TRUNCATE",
    "DELETE FROM",
    "COMMIT",
)

FORBIDDEN_IDENTIFIER_SOURCES = frozenset(
    {"uuid1", "uuid4", "now", "utcnow", "today", "time", "monotonic", "getenv"},
)

FORBIDDEN_LAUNCH_ATTRIBUTES = frozenset(
    {"system", "popen", "call", "check_call", "check_output", "run", "spawn"},
)


def storage_probe_module() -> Any:
    """Resolve the production module lazily so RED fails during execution."""
    return importlib.import_module(STORAGE_PROBE_MODULE)


def _probe_type() -> type:
    return storage_probe_module().LocalStorageProbe


def _filesystem_type() -> type:
    return storage_probe_module().LocalStorageFilesystem


def _production_source() -> str:
    return Path(storage_probe_module().__file__).read_text(encoding="utf-8")


class RecordingClock:
    """Deterministic clock double that records every read."""

    def __init__(self, times: Sequence[datetime] = (STARTED_AT, COMPLETED_AT)) -> None:
        self._times = list(times)
        self.calls: list[datetime] = []

    def __call__(self) -> datetime:
        if len(self.calls) >= len(self._times):
            raise AssertionError("clock consumed more times than the contract allows")
        value = self._times[len(self.calls)]
        self.calls.append(value)
        return value


class RecordingUuids:
    """Deterministic UUID factory double that records every read."""

    def __init__(self, values: Iterable[UUID] = (PROBE_RESULT_ID,)) -> None:
        self._values = list(values)
        self.calls = 0

    def __call__(self) -> UUID:
        if self.calls >= len(self._values):
            raise AssertionError("uuid_factory consumed more UUIDs than allowed")
        value = self._values[self.calls]
        self.calls += 1
        return value


class FakeFilesystem:
    """Recording filesystem double implementing the probe filesystem port."""

    def __init__(
        self,
        *,
        is_directory: bool = True,
        directory_error: BaseException | None = None,
        free_bytes: int = MINIMUM_FREE_BYTES * 4,
        disk_usage_error: BaseException | None = None,
        reparse_root: bool = False,
        reparse_file: bool = False,
        reparse_error: BaseException | None = None,
        resolve_to: Path | None = None,
        write_error: BaseException | None = None,
        read_error: BaseException | None = None,
        read_payload: bytes | None = None,
        remove_error: BaseException | None = None,
        remove_leaves_file: bool = False,
    ) -> None:
        self.is_directory_value = is_directory
        self.directory_error = directory_error
        self.free_bytes = free_bytes
        self.disk_usage_error = disk_usage_error
        self.reparse_root = reparse_root
        self.reparse_file = reparse_file
        self.reparse_error = reparse_error
        self.resolve_to = resolve_to
        self.write_error = write_error
        self.read_error = read_error
        self.read_payload = read_payload
        self.remove_error = remove_error
        self.remove_leaves_file = remove_leaves_file
        self.present: set[Path] = set()
        self.payloads: dict[Path, bytes] = {}
        self.writes: list[tuple[Path, bytes]] = []
        self.reads: list[Path] = []
        self.removals: list[Path] = []
        self.resolutions: list[Path] = []
        self.directories: list[Path] = []
        self.reparse_checks: list[Path] = []
        self.disk_usage_calls: list[Path] = []

    def is_directory(self, path: Path) -> bool:
        self.directories.append(path)
        if self.directory_error is not None:
            raise self.directory_error
        return self.is_directory_value

    def is_reparse_point(self, path: Path) -> bool:
        self.reparse_checks.append(path)
        if self.reparse_error is not None:
            raise self.reparse_error
        # Paths already inspected as directories are roots (or pre-existing
        # files); anything else is the generated probe file candidate.
        if path in self.present or path in self.directories:
            return self.reparse_root
        return self.reparse_file

    def resolve(self, path: Path) -> Path:
        self.resolutions.append(path)
        return path if self.resolve_to is None else self.resolve_to

    def exists(self, path: Path) -> bool:
        return path in self.present

    def disk_usage_free_bytes(self, path: Path) -> int:
        self.disk_usage_calls.append(path)
        if self.disk_usage_error is not None:
            raise self.disk_usage_error
        return self.free_bytes

    def write_new(self, path: Path, payload: bytes) -> None:
        self.writes.append((path, payload))
        if self.write_error is not None:
            raise self.write_error
        self.present.add(path)
        self.payloads[path] = payload

    def read_bytes(self, path: Path) -> bytes:
        self.reads.append(path)
        if self.read_error is not None:
            raise self.read_error
        if path not in self.present:
            raise FileNotFoundError(str(path))
        if self.read_payload is not None:
            return self.read_payload
        return self.payloads[path]

    def remove(self, path: Path) -> None:
        self.removals.append(path)
        if self.remove_error is not None:
            raise self.remove_error
        if path not in self.present:
            raise FileNotFoundError(str(path))
        if self.remove_leaves_file:
            return
        self.present.discard(path)
def assert_result_shape(
    result: ProbeResult,
    *,
    probe_id: str,
    started_at: datetime,
    completed_at: datetime,
    outcome: ProbeOutcome,
    failure_code: ProbeFailureCode | None,
    normalized_value: Any,
    diagnostic: str | None,
) -> None:
    assert type(result) is ProbeResult
    assert result.probe_result_id == PROBE_RESULT_ID
    assert result.probe_id == probe_id
    assert result.capability_id == EXPECTED_CAPABILITY_ID
    assert result.worker_id == WORKER_ID
    assert result.provider_reference == PROVIDER_REFERENCE
    assert result.started_at == started_at
    assert result.completed_at == completed_at
    assert result.outcome is outcome
    assert result.failure_code is failure_code
    assert result.normalized_value == normalized_value
    assert len(result.evidence) == 1
    entry = result.evidence[0]
    assert entry.source == EXPECTED_EVIDENCE_SOURCE
    assert entry.key == probe_id
    assert entry.normalized_value == normalized_value
    assert entry.output_digest is None
    assert entry.diagnostic_excerpt == diagnostic
    assert entry.observed_at == completed_at
    assert entry.provenance == (
        ProvenanceEntry(key="source", value=EXPECTED_PROVENANCE_VALUE),
    )





def make_probe(
    filesystem: Any,
    state_directory: Path,
    *,
    clock: Callable[[], datetime] | None = None,
    uuid_factory: Callable[[], UUID] | None = None,
    worker_id: Any = WORKER_ID,
    provider_reference: Any = PROVIDER_REFERENCE,
) -> Any:
    return _probe_type()(
        state_directory=state_directory,
        worker_id=worker_id,
        provider_reference=provider_reference,
        filesystem=filesystem,
        clock=clock if clock is not None else RecordingClock(),
        uuid_factory=uuid_factory if uuid_factory is not None else RecordingUuids(),
    )


def fake_harness(
    tmp_path: Path,
    **filesystem_kwargs: Any,
) -> tuple[Any, FakeFilesystem, RecordingClock, RecordingUuids]:
    filesystem = FakeFilesystem(**filesystem_kwargs)
    clock = RecordingClock()
    uuids = RecordingUuids()
    probe = make_probe(filesystem, tmp_path, clock=clock, uuid_factory=uuids)
    return probe, filesystem, clock, uuids


def real_harness(
    tmp_path: Path,
    *,
    uuid_factory: Callable[[], UUID] | None = None,
) -> tuple[Any, RecordingClock, RecordingUuids]:
    used_clock = RecordingClock()
    used_uuids = RecordingUuids() if uuid_factory is None else uuid_factory
    probe = _probe_type()(
        state_directory=tmp_path,
        worker_id=WORKER_ID,
        provider_reference=PROVIDER_REFERENCE,
        filesystem=_filesystem_type()(),
        clock=used_clock,
        uuid_factory=used_uuids,
    )
    return probe, used_clock, used_uuids  # type: ignore[return-value]


def test_public_surface_is_exact() -> None:
    module = storage_probe_module()
    assert module.__all__ == EXPECTED_ALL
    assert module.MINIMUM_FREE_BYTES == MINIMUM_FREE_BYTES
    assert inspect.isclass(module.LocalStorageProbe)
    assert inspect.isclass(module.LocalStorageFilesystem)
    assert inspect.isclass(module.StorageFilesystemOperations)


def test_probe_constructor_has_exactly_six_mandatory_dependencies(
    tmp_path: Path,
) -> None:
    signature = inspect.signature(_probe_type().__init__)
    parameters = [p for name, p in signature.parameters.items() if name != "self"]
    assert tuple(p.name for p in parameters) == EXPECTED_DEPENDENCIES
    for parameter in parameters:
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
        assert parameter.default is inspect.Parameter.empty
    # Only the configured root is exposed; no user or agent target path.
    assert [p.name for p in parameters if "directory" in p.name] == [
        "state_directory"
    ]
    for forbidden in ("requested_path", "target", "user_path", "filename"):
        assert forbidden not in signature.parameters


def test_probe_methods_accept_no_runtime_arguments() -> None:
    probe_type = _probe_type()
    for method_name in ("resource_check", "self_cleaning_write"):
        signature = inspect.signature(getattr(probe_type, method_name))
        assert tuple(signature.parameters) == ("self",)


def test_probe_construction_rejects_invalid_configuration(tmp_path: Path) -> None:
    filesystem = FakeFilesystem()
    clock = RecordingClock()
    uuids = RecordingUuids()
    with pytest.raises(ProbeConfigurationError):
        make_probe(filesystem, Path("relative/state"), clock=clock, uuid_factory=uuids)
    with pytest.raises(ProbeConfigurationError):
        make_probe(
            filesystem,
            tmp_path / ".." / "escape",
            clock=clock,
            uuid_factory=uuids,
        )
    with pytest.raises(ProbeConfigurationError):
        make_probe(
            filesystem,
            str(tmp_path),  # type: ignore[arg-type]
            clock=clock,
            uuid_factory=uuids,
        )
    with pytest.raises(ProbeConfigurationError):
        make_probe(
            filesystem, tmp_path, clock=clock, uuid_factory=uuids, worker_id="nope"
        )
    with pytest.raises(ProbeConfigurationError):
        make_probe(
            filesystem,
            tmp_path,
            clock=clock,
            uuid_factory=uuids,
            provider_reference="",
        )
    with pytest.raises(ProbeConfigurationError):
        make_probe(
            filesystem,
            tmp_path,
            clock=clock,
            uuid_factory=uuids,
            provider_reference=123,  # type: ignore[arg-type]
        )
    with pytest.raises(ProbeConfigurationError):
        make_probe(object(), tmp_path, clock=clock, uuid_factory=uuids)
    # Structural configuration failures never consume clock or UUID calls.
    assert clock.calls == []
    assert uuids.calls == 0


def test_minimum_free_bytes_matches_the_storage_profile() -> None:
    module = storage_probe_module()
    assert module.MINIMUM_FREE_BYTES == 104857600
    profile = create_initial_profile_catalog().qualification("storage.local", "1")
    thresholds = {entry.key: entry.value for entry in profile.operational_thresholds}
    assert thresholds["storage.local.minimum_free_bytes"] == 104857600
    assert thresholds["storage.local.minimum_free_bytes"] == module.MINIMUM_FREE_BYTES


def test_resource_check_passes_at_exactly_the_minimum(tmp_path: Path) -> None:
    probe, filesystem, clock, uuids = fake_harness(
        tmp_path, free_bytes=MINIMUM_FREE_BYTES
    )

    result = probe.resource_check()

    assert filesystem.writes == []
    assert filesystem.reads == []
    assert filesystem.removals == []
    assert_result_shape(
        result,
        probe_id=RESOURCE_CHECK_PROBE_ID,
        started_at=STARTED_AT,
        completed_at=COMPLETED_AT,
        outcome=ProbeOutcome.PASS,
        failure_code=None,
        normalized_value=MINIMUM_FREE_BYTES,
        diagnostic=None,
    )
    assert clock.calls == [STARTED_AT, COMPLETED_AT]
    assert uuids.calls == 1


def test_resource_check_fails_one_byte_below_the_minimum(tmp_path: Path) -> None:
    probe, filesystem, _, _ = fake_harness(
        tmp_path, free_bytes=MINIMUM_FREE_BYTES - 1
    )

    result = probe.resource_check()

    assert result.outcome is ProbeOutcome.FAIL
    assert result.failure_code is ProbeFailureCode.RESOURCE_INSUFFICIENT
    assert_result_shape(
        result,
        probe_id=RESOURCE_CHECK_PROBE_ID,
        started_at=STARTED_AT,
        completed_at=COMPLETED_AT,
        outcome=ProbeOutcome.FAIL,
        failure_code=ProbeFailureCode.RESOURCE_INSUFFICIENT,
        normalized_value=None,
        diagnostic="storage probe free space is below the required minimum",
    )
    assert filesystem.writes == []
    assert filesystem.removals == []


def test_resource_check_reports_unavailable_directory_as_fail(
    tmp_path: Path,
) -> None:
    probe, filesystem, _, _ = fake_harness(tmp_path, is_directory=False)

    result = probe.resource_check()

    assert_result_shape(
        result,
        probe_id=RESOURCE_CHECK_PROBE_ID,
        started_at=STARTED_AT,
        completed_at=COMPLETED_AT,
        outcome=ProbeOutcome.FAIL,
        failure_code=ProbeFailureCode.RESOURCE_INSUFFICIENT,
        normalized_value=None,
        diagnostic="storage probe state directory is not available",
    )
    assert filesystem.disk_usage_calls == []


def test_resource_check_maps_permission_denied(tmp_path: Path) -> None:
    probe, _, _, _ = fake_harness(
        tmp_path, disk_usage_error=PermissionError("denied")
    )

    result = probe.resource_check()

    assert_result_shape(
        result,
        probe_id=RESOURCE_CHECK_PROBE_ID,
        started_at=STARTED_AT,
        completed_at=COMPLETED_AT,
        outcome=ProbeOutcome.ERROR,
        failure_code=ProbeFailureCode.PERMISSION_DENIED,
        normalized_value=None,
        diagnostic="storage probe state directory is not permitted",
    )


def test_resource_check_maps_unexpected_os_error(tmp_path: Path) -> None:
    probe, _, _, _ = fake_harness(
        tmp_path, disk_usage_error=OSError("E:\\secret\\detail")
    )

    result = probe.resource_check()

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    entry = result.evidence[0]
    assert entry.diagnostic_excerpt == "storage probe resource check failed"
    assert "secret" not in result.model_dump_json()


def test_resource_check_rejects_reparse_root(tmp_path: Path) -> None:
    probe, filesystem, _, _ = fake_harness(tmp_path, reparse_root=True)

    with pytest.raises(ProbeConfigurationError):
        probe.resource_check()

    assert filesystem.disk_usage_calls == []
    assert filesystem.writes == []


def test_resource_check_is_read_only_on_the_real_filesystem(tmp_path: Path) -> None:
    marker = tmp_path / "existing-state.json"
    marker.write_bytes(b'{"revision": 1}')
    probe, clock, uuids = real_harness(tmp_path)

    result = probe.resource_check()

    assert result.outcome is ProbeOutcome.PASS
    assert result.failure_code is None
    assert result.normalized_value >= MINIMUM_FREE_BYTES
    assert marker.read_bytes() == b'{"revision": 1}'
    assert tuple(sorted(p.name for p in tmp_path.iterdir())) == ("existing-state.json",)
    assert clock.calls == [STARTED_AT, COMPLETED_AT]
    assert uuids.calls == 1


def test_self_cleaning_write_creates_reads_and_deletes_only_own_file(
    tmp_path: Path,
) -> None:
    probe, filesystem, clock, uuids = fake_harness(tmp_path)

    result = probe.self_cleaning_write()

    assert len(filesystem.writes) == 1
    written_path, written_payload = filesystem.writes[0]
    assert written_path.parent == tmp_path
    assert written_path.name != ""
    assert "/" not in written_path.name and "\\" not in written_path.name
    assert filesystem.reads == [written_path]
    assert filesystem.removals == [written_path]
    assert not filesystem.exists(written_path)
    assert filesystem.payloads.get(written_path, b"") != b""
    assert filesystem.payloads[written_path] == written_payload
    assert_result_shape(
        result,
        probe_id=SELF_CLEANING_WRITE_PROBE_ID,
        started_at=STARTED_AT,
        completed_at=COMPLETED_AT,
        outcome=ProbeOutcome.PASS,
        failure_code=None,
        normalized_value=PASS_SELF_CLEANING_VALUE,
        diagnostic=None,
    )
    assert clock.calls == [STARTED_AT, COMPLETED_AT]
    assert uuids.calls == 1


def test_self_cleaning_write_passes_on_real_fs_and_leaves_it_empty(
    tmp_path: Path,
) -> None:
    probe, clock, uuids = real_harness(tmp_path)

    result = probe.self_cleaning_write()

    assert_result_shape(
        result,
        probe_id=SELF_CLEANING_WRITE_PROBE_ID,
        started_at=STARTED_AT,
        completed_at=COMPLETED_AT,
        outcome=ProbeOutcome.PASS,
        failure_code=None,
        normalized_value=PASS_SELF_CLEANING_VALUE,
        diagnostic=None,
    )
    assert tuple(tmp_path.iterdir()) == ()
    assert clock.calls == [STARTED_AT, COMPLETED_AT]
    assert uuids.calls == 1


def test_self_cleaning_write_generates_a_unique_filename_per_run(
    tmp_path: Path,
) -> None:
    probe, filesystem, _, _ = fake_harness(tmp_path)

    first = probe.self_cleaning_write()
    second_probe = make_probe(
        filesystem,
        tmp_path,
        clock=RecordingClock(
            (
                STARTED_AT + timedelta(seconds=2),
                STARTED_AT + timedelta(seconds=3),
            )
        ),
        uuid_factory=RecordingUuids((SECOND_RESULT_ID,)),
    )
    second = second_probe.self_cleaning_write()

    assert first.probe_result_id == PROBE_RESULT_ID
    assert second.probe_result_id == SECOND_RESULT_ID
    first_path = filesystem.writes[0][0]
    second_path = filesystem.writes[1][0]
    assert first_path != second_path
    assert first_path.parent == tmp_path
    assert second_path.parent == tmp_path


def test_filesystem_write_new_uses_create_new_semantics(tmp_path: Path) -> None:
    filesystem = _filesystem_type()()
    target = tmp_path / "probe-owned.tmp"

    filesystem.write_new(target, b"first")
    with pytest.raises(FileExistsError):
        filesystem.write_new(target, b"second")
    assert filesystem.read_bytes(target) == b"first"


def test_self_cleaning_write_verifies_exact_read_back(tmp_path: Path) -> None:
    probe, filesystem, _, _ = fake_harness(tmp_path)

    result = probe.self_cleaning_write()

    written_path, written_payload = filesystem.writes[0]
    assert result.outcome is ProbeOutcome.PASS
    assert len(written_payload) > 0
    assert filesystem.payloads[written_path] == written_payload


def test_self_cleaning_write_read_back_mismatch_fails_and_still_cleans(
    tmp_path: Path,
) -> None:
    probe, filesystem, _, _ = fake_harness(tmp_path, read_payload=b"tampered")

    result = probe.self_cleaning_write()

    assert_result_shape(
        result,
        probe_id=SELF_CLEANING_WRITE_PROBE_ID,
        started_at=STARTED_AT,
        completed_at=COMPLETED_AT,
        outcome=ProbeOutcome.FAIL,
        failure_code=ProbeFailureCode.INVALID_OUTPUT,
        normalized_value=None,
        diagnostic=VERIFICATION_DIAGNOSTIC,
    )
    written_path = filesystem.writes[0][0]
    assert filesystem.reads == [written_path]
    assert filesystem.removals == [written_path]
    assert not filesystem.exists(written_path)


def test_self_cleaning_write_cleans_up_after_write_failure(tmp_path: Path) -> None:
    probe, filesystem, _, _ = fake_harness(tmp_path, write_error=OSError("boom"))

    result = probe.self_cleaning_write()

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    written_path = filesystem.writes[0][0]
    assert filesystem.removals == [written_path]
    entry = result.evidence[0]
    assert entry.diagnostic_excerpt == "storage probe file could not be written"


def test_self_cleaning_write_cleans_up_after_read_failure(tmp_path: Path) -> None:
    probe, filesystem, _, _ = fake_harness(tmp_path, read_error=OSError("boom"))

    result = probe.self_cleaning_write()

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    written_path = filesystem.writes[0][0]
    assert filesystem.reads == [written_path]
    assert filesystem.removals == [written_path]
    assert not filesystem.exists(written_path)
    entry = result.evidence[0]
    assert entry.diagnostic_excerpt == "storage probe file could not be read"


def test_self_cleaning_write_maps_read_permission_denied(
    tmp_path: Path,
) -> None:
    probe, filesystem, _, _ = fake_harness(
        tmp_path, read_error=PermissionError("denied")
    )

    result = probe.self_cleaning_write()

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PERMISSION_DENIED
    written_path = filesystem.writes[0][0]
    assert filesystem.removals == [written_path]
    assert not filesystem.exists(written_path)
    entry = result.evidence[0]
    assert entry.diagnostic_excerpt == "storage probe file is not permitted"


def test_self_cleaning_write_cleanup_failure_is_error(tmp_path: Path) -> None:
    probe, filesystem, _, _ = fake_harness(
        tmp_path, remove_error=OSError("stuck")
    )

    result = probe.self_cleaning_write()

    assert_result_shape(
        result,
        probe_id=SELF_CLEANING_WRITE_PROBE_ID,
        started_at=STARTED_AT,
        completed_at=COMPLETED_AT,
        outcome=ProbeOutcome.ERROR,
        failure_code=ProbeFailureCode.PROBE_EXECUTION_FAILED,
        normalized_value=None,
        diagnostic=CLEANUP_DIAGNOSTIC,
    )
    written_path = filesystem.writes[0][0]
    assert filesystem.removals == [written_path]


def test_self_cleaning_write_surviving_file_is_error(tmp_path: Path) -> None:
    probe, filesystem, _, _ = fake_harness(tmp_path, remove_leaves_file=True)

    result = probe.self_cleaning_write()

    assert result.outcome is ProbeOutcome.ERROR
    assert result.failure_code is ProbeFailureCode.PROBE_EXECUTION_FAILED
    written_path = filesystem.writes[0][0]
    assert filesystem.removals == [written_path]
    assert filesystem.exists(written_path)
    assert result.evidence[0].diagnostic_excerpt == CLEANUP_DIAGNOSTIC


def test_self_cleaning_write_cleanup_failure_preserves_primary_failure(
    tmp_path: Path,
) -> None:
    probe, filesystem, _, _ = fake_harness(
        tmp_path, read_payload=b"tampered", remove_error=OSError("stuck")
    )

    result = probe.self_cleaning_write()

    assert result.outcome is ProbeOutcome.FAIL
    assert result.failure_code is ProbeFailureCode.INVALID_OUTPUT
    assert result.evidence[0].diagnostic_excerpt == VERIFICATION_DIAGNOSTIC
    written_path = filesystem.writes[0][0]
    assert filesystem.removals == [written_path]


def test_self_cleaning_write_rejects_path_outside_configured_root(
    tmp_path: Path,
) -> None:
    outside = tmp_path.parent / "user-file"
    probe, filesystem, _, _ = fake_harness(tmp_path, resolve_to=outside)

    with pytest.raises(ProbeConfigurationError):
        probe.self_cleaning_write()

    assert filesystem.writes == []
    assert filesystem.reads == []
    assert filesystem.removals == []


def test_self_cleaning_write_rejects_a_reparse_probe_file(tmp_path: Path) -> None:
    probe, filesystem, _, _ = fake_harness(tmp_path, reparse_file=True)
    sentinel = tmp_path / "existing-state.json"
    sentinel.write_bytes(b"{}")
    filesystem.present.add(sentinel)

    with pytest.raises(ProbeConfigurationError):
        probe.self_cleaning_write()

    # Only inspection calls happened; nothing was written or removed.
    assert filesystem.writes == []
    assert filesystem.removals == []
    assert filesystem.present == {sentinel}


def test_self_cleaning_write_rejects_an_unavailable_root(tmp_path: Path) -> None:
    probe, filesystem, _, _ = fake_harness(tmp_path, is_directory=False)

def test_backwards_clock_is_rejected(tmp_path: Path) -> None:
    backwards = RecordingClock((STARTED_AT, STARTED_AT - timedelta(seconds=1)))
    filesystem = FakeFilesystem()
    probe = make_probe(filesystem, tmp_path, clock=backwards)

    with pytest.raises(ProbeExecutionError) as captured:
        probe.resource_check()
    assert str(captured.value) == "storage probe clock moved backwards"


def test_result_and_evidence_never_leak_paths_sentinel_or_exception_text(
    tmp_path: Path,
) -> None:
    probe, filesystem, _, _ = fake_harness(
        tmp_path, disk_usage_error=OSError("E:\\secret\\detail password=hunter2")
    )

    failed: ProbeResult = probe.resource_check()

    payload = failed.model_dump_json()
    assert str(tmp_path) not in payload
    assert "secret" not in payload
    assert "password" not in payload
    assert "hunter2" not in payload
    for _, written_payload in filesystem.writes:
        assert written_payload.decode("ascii", "replace") not in payload

    passing, pass_filesystem, _, _ = fake_harness(tmp_path)
    passing._uuid_factory = RecordingUuids((SECOND_RESULT_ID,))
    passing._clock = RecordingClock(
        (
            STARTED_AT + timedelta(seconds=2),
            STARTED_AT + timedelta(seconds=3),
        )
    )
    passed: ProbeResult = passing.self_cleaning_write()
    written_path, written_payload = pass_filesystem.writes[0]

    leaked = passed.model_dump_json()
    assert str(tmp_path) not in leaked
    assert written_path.name not in leaked
    assert written_payload.decode("ascii", "replace") not in leaked
    assert str(PROBE_RESULT_ID) not in leaked
    assert json.loads(leaked)["evidence"][0]["output_digest"] is None


def test_no_mutation_happens_outside_the_configured_root(tmp_path: Path) -> None:
    root = tmp_path / "state"
    root.mkdir()
    foreign = tmp_path / "user-document.txt"
    foreign.write_bytes(b"untouched user data")
    used_clock = RecordingClock(
        (
            STARTED_AT,
            COMPLETED_AT,
            STARTED_AT + timedelta(seconds=2),
            STARTED_AT + timedelta(seconds=3),
        )
    )
    used_uuids = RecordingUuids((PROBE_RESULT_ID, SECOND_RESULT_ID))
    probe = make_probe(
        _filesystem_type()(),
        root,
        clock=used_clock,
        uuid_factory=used_uuids,
    )

    resource = probe.resource_check()
    written = probe.self_cleaning_write()

    assert resource.outcome is ProbeOutcome.PASS
    assert written.outcome is ProbeOutcome.PASS
    assert foreign.read_bytes() == b"untouched user data"
    assert tuple(sorted(p.name for p in tmp_path.iterdir())) == (
        "state",
        "user-document.txt",
    )
    assert tuple(root.iterdir()) == ()
    assert len(used_clock.calls) == 4


def test_concurrent_probes_use_distinct_generated_identities(
    tmp_path: Path,
) -> None:
    filesystem = _filesystem_type()()
    ids = iter((PROBE_RESULT_ID, SECOND_RESULT_ID))
    lock = threading.Lock()

    def next_uuid() -> UUID:
        with lock:
            return next(ids)

    clock = RecordingClock(
        (
            STARTED_AT,
            COMPLETED_AT,
            STARTED_AT + timedelta(seconds=2),
            STARTED_AT + timedelta(seconds=3),
        )
    )
    results: list[ProbeResult] = []
    errors: list[BaseException] = []

    def run_probe() -> None:
        probe = _probe_type()(
            state_directory=tmp_path,
            worker_id=WORKER_ID,
            provider_reference=PROVIDER_REFERENCE,
            filesystem=filesystem,
            clock=clock,
            uuid_factory=next_uuid,
        )
        try:
            results.append(probe.self_cleaning_write())
        except BaseException as error:  # pragma: no cover - safety only
            errors.append(error)

    threads = [threading.Thread(target=run_probe) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert len(results) == 2
    assert {result.outcome for result in results} == {ProbeOutcome.PASS}
    assert results[0].probe_result_id != results[1].probe_result_id
    assert tuple(tmp_path.iterdir()) == ()


def test_module_carries_no_task_19_or_task_20_behavior() -> None:
    module = storage_probe_module()
    for name in (
        "PostgreSQLIntegrityProbe",
        "PostgreSQLIntegrityProbeError",
        "DeterministicQualificationPolicy",
        "integrity",
        "qualification_policy",
    ):
        assert not hasattr(module, name), name
    source = _production_source().lower()
    for fragment in FORBIDDEN_SOURCE_FRAGMENTS:
        assert fragment.lower() not in source, fragment


def test_module_never_generates_its_own_identifiers_or_timestamps() -> None:
    _probe_type()  # the guard covers the complete Task-18 module
    tree = ast.parse(_production_source())
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in FORBIDDEN_IDENTIFIER_SOURCES, ast.unparse(node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in FORBIDDEN_IDENTIFIER_SOURCES, (
                ast.unparse(node)
            )


def test_module_never_launches_processes() -> None:
    _probe_type()  # the guard covers the complete Task-18 module
    tree = ast.parse(_production_source())
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in FORBIDDEN_LAUNCH_ATTRIBUTES, ast.unparse(node)


def test_resource_check_uses_exact_boundary_values(tmp_path: Path) -> None:
    below, _, _, _ = fake_harness(tmp_path, free_bytes=MINIMUM_FREE_BYTES - 1)
    filesystem = FakeFilesystem(free_bytes=MINIMUM_FREE_BYTES + 1)
    exact = make_probe(
        filesystem,
        tmp_path,
        clock=RecordingClock(
            (
                STARTED_AT,
                COMPLETED_AT,
                STARTED_AT + timedelta(seconds=2),
                STARTED_AT + timedelta(seconds=3),
            )
        ),
        uuid_factory=RecordingUuids((PROBE_RESULT_ID, SECOND_RESULT_ID)),
    )
    above = make_probe(FakeFilesystem(free_bytes=MINIMUM_FREE_BYTES + 2), tmp_path)

    assert below.resource_check().failure_code is ProbeFailureCode.RESOURCE_INSUFFICIENT
    assert exact.resource_check().outcome is ProbeOutcome.PASS
    assert exact.resource_check().outcome is ProbeOutcome.PASS
    assert above.resource_check().outcome is ProbeOutcome.PASS
