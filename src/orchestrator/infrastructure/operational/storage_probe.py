"""Self-cleaning local storage probe for the ``storage.local`` capability.

Task-18 scope only: the probe operates exclusively inside the configured
Orchestrator application/state directory. It owns ``resource_check()`` for
the application data directory, accessibility and the exact
``storage.local.minimum_free_bytes`` minimum from the ``storage.local``
profile, and ``self_cleaning_write()`` for the create/read-back/delete of a
generated probe-owned temporary file with verified cleanup. Neither method
receives an arbitrary target path from an agent or user payload; paths that
fall outside the configured root or escape through a link are rejected as
configuration errors.

Every returned result follows the canonical ``ProbeResult`` contract with one
``EvidenceEntry`` (``output_digest=None``, ``observed_at=completed_at`` and
provenance ``(source, orchestrator.storage_local_probe)``). Only fixed
sanitized diagnostics ever appear in results or evidence; no user path,
sentinel payload, exception text or sensitive filesystem detail leaks through
them. A cleanup failure never downgrades a ``PASS`` silently: it classifies
the result as ``ERROR``. A primary ``FAIL``/``ERROR`` is preserved when a
secondary cleanup also fails.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable
from uuid import UUID

from orchestrator.contracts.security import ProvenanceEntry, ScalarValue
from orchestrator.infrastructure.operational.probes import ProbeExecutionError
from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.contracts.qualification import (
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
)
from orchestrator.operational.probe_environment import ProbeConfigurationError

__all__ = (
    "LocalStorageFilesystem",
    "LocalStorageProbe",
    "MINIMUM_FREE_BYTES",
    "StorageFilesystemOperations",
)

# Exact 100 MiB minimum from the storage.local qualification profile
# (ThresholdEntry ``storage.local.minimum_free_bytes``).
MINIMUM_FREE_BYTES: int = 104857600

_RESOURCE_CHECK_PROBE_ID = "storage.local.resource_check"
_SELF_CLEANING_WRITE_PROBE_ID = "storage.local.self_cleaning_write"
_STORAGE_CAPABILITY_ID = "storage.local"
_EVIDENCE_SOURCE = "storage_local_probe"
_PROVENANCE_VALUE = "orchestrator.storage_local_probe"
_PROBE_FILE_PREFIX = ".orchestrator-storage-probe-"
_PROBE_FILE_SUFFIX = ".tmp"
_SENTINEL_PREFIX = b"orchestrator.storage.local.self_cleaning_write:"
_PASS_SELF_CLEANING_VALUE = "storage-local-self-cleaning-ok"

_DIRECTORY_UNAVAILABLE = "storage probe state directory is not available"
_DIRECTORY_NOT_PERMITTED = "storage probe state directory is not permitted"
_FREE_SPACE_BELOW_MINIMUM = "storage probe free space is below the required minimum"
_RESOURCE_CHECK_FAILED = "storage probe resource check failed"
_FILE_ALREADY_EXISTS = "storage probe file already exists"
_FILE_NOT_PERMITTED = "storage probe file is not permitted"
_FILE_WRITE_FAILED = "storage probe file could not be written"

@runtime_checkable
class StorageFilesystemOperations(Protocol):
    """Injected filesystem port owned by the storage probe."""

    def is_directory(self, path: Path) -> bool: ...
    def is_reparse_point(self, path: Path) -> bool: ...
    def resolve(self, path: Path) -> Path: ...
    def exists(self, path: Path) -> bool: ...
    def disk_usage_free_bytes(self, path: Path) -> int: ...
    def write_new(self, path: Path, payload: bytes) -> None: ...
    def read_bytes(self, path: Path) -> bytes: ...
    def remove(self, path: Path) -> None: ...


class LocalStorageFilesystem:
    """Default create-new/read/delete implementation of the filesystem port."""

    def is_directory(self, path: Path) -> bool:
        try:
            return path.is_dir()
        except OSError:
            return False

    def is_reparse_point(self, path: Path) -> bool:
        """Detect symlinks and Windows reparse points without following them."""
        try:
            status = os.lstat(path)
        except FileNotFoundError:
            return False
        if path.is_symlink():
            return True
        attributes = getattr(status, "st_file_attributes", 0)
        flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        return bool(attributes & flag)

    def resolve(self, path: Path) -> Path:
        return Path(os.path.realpath(path))

    def exists(self, path: Path) -> bool:
        try:
            return path.exists()
        except OSError:
            return False

    def disk_usage_free_bytes(self, path: Path) -> int:
        return shutil.disk_usage(path).free

    def write_new(self, path: Path, payload: bytes) -> None:
        """Create a brand-new file; an existing entry is never overwritten."""
        with path.open("xb") as handle:
            handle.write(payload)

    def read_bytes(self, path: Path) -> bytes:
        return path.read_bytes()

    def remove(self, path: Path) -> None:
        path.unlink()


@dataclass(frozen=True, slots=True)
class _Classification:
    """Internal outcome, failure code, normalized value and diagnostic."""

    outcome: ProbeOutcome
    failure_code: ProbeFailureCode | None
    normalized_value: ScalarValue
    diagnostic: str | None

_FILE_READ_FAILED = "storage probe file could not be read"
_READ_BACK_VERIFICATION_FAILED = "storage probe read-back verification failed"
_CLEANUP_FAILED = "storage probe cleanup failed"


def _failure(
    code: ProbeFailureCode,
    diagnostic: str,
) -> _Classification:
    """One classified refusal with no normalized value."""
    if code is ProbeFailureCode.RESOURCE_INSUFFICIENT:
        outcome = ProbeOutcome.FAIL
    elif code is ProbeFailureCode.INVALID_OUTPUT:
        outcome = ProbeOutcome.FAIL
    else:
        outcome = ProbeOutcome.ERROR
    return _Classification(outcome, code, None, diagnostic)


def _classify_filesystem_error(
    error: BaseException,
    *,
    permission_diagnostic: str,
    fallback_diagnostic: str,
) -> _Classification:
    """Classify by exception type only; exception text never escapes."""
    if isinstance(error, PermissionError):
        return _failure(
            ProbeFailureCode.PERMISSION_DENIED,
            permission_diagnostic,
        )
    return _failure(
        ProbeFailureCode.PROBE_EXECUTION_FAILED,
        fallback_diagnostic,
    )


class LocalStorageProbe:
    """Self-cleaning probe bound to one configured state directory."""

    def __init__(
        self,
        *,
        state_directory: Path,
        worker_id: UUID,
        provider_reference: str,
        filesystem: StorageFilesystemOperations,
        clock: Callable[[], datetime],
        uuid_factory: Callable[[], UUID],
    ) -> None:
        if not isinstance(state_directory, Path):
            raise ProbeConfigurationError("storage probe state directory must be Path")
        if not state_directory.is_absolute():
            raise ProbeConfigurationError(
                "storage probe state directory must be absolute"
            )
        if ".." in state_directory.parts:
            raise ProbeConfigurationError(
                "storage probe state directory must not contain parent traversal"
            )
        if type(worker_id) is not UUID:
            raise ProbeConfigurationError("storage probe worker_id must be UUID")
        if type(provider_reference) is not str:
            raise ProbeConfigurationError(
                "storage probe provider_reference must be str"
            )
        if not provider_reference:
            raise ProbeConfigurationError(
                "storage probe provider_reference must be non-empty"
            )
        if not isinstance(filesystem, StorageFilesystemOperations):
            raise ProbeConfigurationError(
                "storage probe filesystem must implement StorageFilesystemOperations"
            )
        if not callable(clock):
            raise ProbeConfigurationError("storage probe clock must be callable")
        if not callable(uuid_factory):
            raise ProbeConfigurationError(
                "storage probe uuid_factory must be callable"
            )
        self._state_directory = state_directory
        self._worker_id = worker_id
        self._provider_reference = provider_reference
        self._filesystem = filesystem
        self._clock = clock
        self._uuid_factory = uuid_factory
    def resource_check(self) -> ProbeResult:
        """Observe the configured state directory without touching files."""
        started_at = self._clock()
        probe_result_id = self._uuid_factory()
        try:
            classification = self._resource_check_locked()
        except ProbeConfigurationError:
            raise
        except Exception as error:
            classification = _classify_filesystem_error(
                error,
                permission_diagnostic=_DIRECTORY_NOT_PERMITTED,
                fallback_diagnostic=_RESOURCE_CHECK_FAILED,
            )
        return self._finish(
            _RESOURCE_CHECK_PROBE_ID,
            started_at,
            probe_result_id,
            classification,
        )

    def self_cleaning_write(self) -> ProbeResult:
        """Write, verify and remove exactly one probe-owned file."""
        started_at = self._clock()
        probe_result_id = self._uuid_factory()
        try:
            classification = self._self_cleaning_write_locked(probe_result_id)
        except ProbeConfigurationError:
            raise
        except Exception as error:
            classification = _classify_filesystem_error(
                error,
                permission_diagnostic=_FILE_NOT_PERMITTED,
                fallback_diagnostic=_FILE_WRITE_FAILED,
            )
        return self._finish(
            _SELF_CLEANING_WRITE_PROBE_ID,
            started_at,
            probe_result_id,
            classification,
        )

    def _resource_check_locked(self) -> _Classification:
        root = self._state_directory
        if not self._filesystem.is_directory(root):
            return _failure(
                ProbeFailureCode.RESOURCE_INSUFFICIENT,
                _DIRECTORY_UNAVAILABLE,
            )
        if self._filesystem.is_reparse_point(root):
            raise ProbeConfigurationError(
                "storage probe state directory must not be a reparse point"
            )
        free_bytes = self._filesystem.disk_usage_free_bytes(root)
        if type(free_bytes) is not int or free_bytes < 0:
            return _failure(
                ProbeFailureCode.PROBE_EXECUTION_FAILED,
                _RESOURCE_CHECK_FAILED,
            )
        if free_bytes < MINIMUM_FREE_BYTES:
            return _failure(
                ProbeFailureCode.RESOURCE_INSUFFICIENT,
                _FREE_SPACE_BELOW_MINIMUM,
            )
        return _Classification(ProbeOutcome.PASS, None, free_bytes, None)

    def _self_cleaning_write_locked(self, probe_result_id: UUID) -> _Classification:
        root = self._state_directory
        if not self._filesystem.is_directory(root):
            return _failure(
                ProbeFailureCode.RESOURCE_INSUFFICIENT,
                _DIRECTORY_UNAVAILABLE,
            )
        if self._filesystem.is_reparse_point(root):
            raise ProbeConfigurationError(
                "storage probe state directory must not be a reparse point"
            )
        candidate = self._probe_file_path(root, probe_result_id)
        payload = self._sentinel_payload(probe_result_id)
        classification: _Classification | None = None
        file_owned = False
        try:
            file_owned = True
            try:
                self._filesystem.write_new(candidate, payload)
            except FileExistsError:
                # A collision means the entry is foreign: never remove it.
                file_owned = False
                classification = _failure(
                    ProbeFailureCode.PROBE_EXECUTION_FAILED,
                    _FILE_ALREADY_EXISTS,
                )
            except Exception as error:
                classification = _classify_filesystem_error(
                    error,
                    permission_diagnostic=_FILE_NOT_PERMITTED,
                    fallback_diagnostic=_FILE_WRITE_FAILED,
                )
            else:
                try:
                    observed = self._filesystem.read_bytes(candidate)
                except Exception as error:
                    classification = _classify_filesystem_error(
                        error,
                        permission_diagnostic=_FILE_NOT_PERMITTED,
                        fallback_diagnostic=_FILE_READ_FAILED,
                    )
                else:
                    if observed != payload:
                        classification = _failure(
                            ProbeFailureCode.INVALID_OUTPUT,
                            _READ_BACK_VERIFICATION_FAILED,
                        )
                    else:
                        classification = _Classification(
                            ProbeOutcome.PASS,
                            None,
                            _PASS_SELF_CLEANING_VALUE,
                            None,
                        )
        finally:
            cleanup_failed = file_owned and not self._cleanup_file(candidate)
        if classification is None:
            classification = _failure(
                ProbeFailureCode.PROBE_EXECUTION_FAILED,
                _FILE_WRITE_FAILED,
            )
        if cleanup_failed and classification.outcome is ProbeOutcome.PASS:
            return _failure(
                ProbeFailureCode.PROBE_EXECUTION_FAILED,
                _CLEANUP_FAILED,
            )
        return classification

    def _probe_file_path(self, root: Path, probe_result_id: UUID) -> Path:
        candidate = root / self._generated_filename(probe_result_id)
        if self._filesystem.resolve(candidate).parent != self._filesystem.resolve(
            root
        ):
            raise ProbeConfigurationError(
                "storage probe file must stay inside the configured state directory"
            )
        if self._filesystem.is_reparse_point(candidate):
            raise ProbeConfigurationError(
                "storage probe file must not be a reparse point"
            )
        return candidate

    @staticmethod
    def _generated_filename(probe_result_id: UUID) -> str:
        return f"{_PROBE_FILE_PREFIX}{probe_result_id.hex}{_PROBE_FILE_SUFFIX}"

    @staticmethod
    def _sentinel_payload(probe_result_id: UUID) -> bytes:
        return _SENTINEL_PREFIX + str(probe_result_id).encode("ascii")

    def _cleanup_file(self, candidate: Path) -> bool:
        """Remove an owned probe file; report whether the entry is gone."""
        try:
            self._filesystem.remove(candidate)
        except FileNotFoundError:
            return True
        except Exception:
            return False
        try:
            return not self._filesystem.exists(candidate)
        except Exception:
            return False

    def _finish(
        self,
        probe_id: str,
        started_at: datetime,
        probe_result_id: UUID,
        classification: _Classification,
    ) -> ProbeResult:
        completed_at = self._clock()
        if completed_at < started_at:
            raise ProbeExecutionError("storage probe clock moved backwards")
        evidence = EvidenceEntry(
            source=_EVIDENCE_SOURCE,
            key=probe_id,
            normalized_value=classification.normalized_value,
            output_digest=None,
            diagnostic_excerpt=classification.diagnostic,
            observed_at=completed_at,
            provenance=(
                ProvenanceEntry(key="source", value=_PROVENANCE_VALUE),
            ),
        )
        return ProbeResult(
            probe_result_id=probe_result_id,
            probe_id=probe_id,
            capability_id=_STORAGE_CAPABILITY_ID,
            worker_id=self._worker_id,
            provider_reference=self._provider_reference,
            started_at=started_at,
            completed_at=completed_at,
            outcome=classification.outcome,
            normalized_value=classification.normalized_value,
            failure_code=classification.failure_code,
            evidence=(evidence,),
        )
