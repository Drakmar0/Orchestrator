"""Bounded shell-free subprocess executor and the safe probe runner."""

from __future__ import annotations

import hashlib
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID

from orchestrator.contracts.security import ProvenanceEntry, ScalarValue
from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.contracts.providers import (
    ProviderHandle,
    ProviderKind,
)
from orchestrator.operational.contracts.qualification import (
    ProbeDefinition,
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
    ProbeSafetyClass,
    ProbeType,
)
from orchestrator.operational.probe_environment import (
    EnvironmentEntry,
    ProbeConfigurationError,
    WINDOWS_PROBE_ENVIRONMENT,
)

__all__ = (
    "SubprocessExecutor",
    "SubprocessResult",
    "BoundedSubprocessExecutor",
    "ProbeOutputLimitExceeded",
    "ProbeExecutionError",
    "SafeProbeRunner",
)

_READ_CHUNK_BYTES = 4096
_POLL_INTERVAL_SECONDS = 0.01
_TERMINATE_GRACE_SECONDS = 0.5

_SAFE_PROBE_CMD_LABEL = "safe-probe"


class ProbeOutputLimitExceeded(RuntimeError):
    """Raised when combined captured output would exceed the limit."""


class ProbeExecutionError(RuntimeError):
    """Raised for sanitized subprocess execution and cleanup failures."""


@dataclass(frozen=True, slots=True)
class SubprocessResult:
    returncode: int
    stdout: bytes
    stderr: bytes

    def __post_init__(self) -> None:
        if type(self.returncode) is not int:
            raise TypeError("subprocess returncode must be int")

        if type(self.stdout) is not bytes:
            raise TypeError("subprocess stdout must be bytes")

        if type(self.stderr) is not bytes:
            raise TypeError("subprocess stderr must be bytes")


class SubprocessExecutor(Protocol):
    def run(
        self,
        *,
        argv: tuple[str, ...],
        cwd: Path | None,
        env: dict[str, str],
        timeout_seconds: float,
        max_output_bytes: int,
    ) -> SubprocessResult:
        ...


class _BoundedCollector:
    """Synchronized combined-limit collector for both output streams."""

    def __init__(self, max_output_bytes: int) -> None:
        self._max_output_bytes = max_output_bytes
        self._lock = threading.Lock()
        self._stdout = bytearray()
        self._stderr = bytearray()

    def append(self, stream: str, chunk: bytes) -> bool:
        """Append a whole chunk or reject it when it would exceed the limit.

        Returns False and flags the breach when the chunk does not fit;
        a chunk is never truncated into the limit.
        """
        with self._lock:
            retained = len(self._stdout) + len(self._stderr)
            if retained + len(chunk) > self._max_output_bytes:
                return False
            if stream == "stdout":
                self._stdout.extend(chunk)
            else:
                self._stderr.extend(chunk)
            return True

    def snapshot(self) -> tuple[bytes, bytes]:
        with self._lock:
            return bytes(self._stdout), bytes(self._stderr)


def _drain_pipe(
    pipe: object,
    stream: str,
    collector: _BoundedCollector,
    limit_event: threading.Event,
    failure_event: threading.Event,
) -> None:
    """Drain one pipe on a dedicated reader thread until EOF or a terminal
    condition. Only Exception is caught; BaseException propagates."""
    try:
        while not limit_event.is_set() and not failure_event.is_set():
            chunk = pipe.read(_READ_CHUNK_BYTES)  # type: ignore[attr-defined]
            if chunk == b"":
                return
            if not collector.append(stream, chunk):
                limit_event.set()
                return
    except Exception:
        failure_event.set()


class BoundedSubprocessExecutor:
    def __init__(
        self,
        popen_factory: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._popen_factory = popen_factory
        self._monotonic = monotonic

    def run(
        self,
        *,
        argv: tuple[str, ...],
        cwd: Path | None,
        env: dict[str, str],
        timeout_seconds: float,
        max_output_bytes: int,
    ) -> SubprocessResult:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")

        if max_output_bytes <= 0:
            raise ValueError("max_output_bytes must be greater than zero")

        process = self._popen_factory(
            argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=env,
        )

        stdout_pipe = process.stdout
        stderr_pipe = process.stderr
        if stdout_pipe is None or stderr_pipe is None:
            # Pipes-unavailable is the primary condition; cleanup failures
            # after it must not replace or enrich the sanitized message.
            self._terminate_and_reap(process)
            self._close_pipes(stdout_pipe, stderr_pipe)
            raise ProbeExecutionError("subprocess executor pipes unavailable")

        collector = _BoundedCollector(max_output_bytes)
        limit_event = threading.Event()
        failure_event = threading.Event()
        readers = (
            threading.Thread(
                target=_drain_pipe,
                args=(stdout_pipe, "stdout", collector, limit_event, failure_event),
            ),
            threading.Thread(
                target=_drain_pipe,
                args=(stderr_pipe, "stderr", collector, limit_event, failure_event),
            ),
        )
        for reader in readers:
            reader.start()

        start = self._monotonic()
        deadline = start + timeout_seconds
        while True:
            now = self._monotonic()
            # Terminal precedence within one monitoring iteration:
            # output limit, reader failure, timeout, completion.
            if limit_event.is_set():
                self._abort(
                    process,
                    stdout_pipe,
                    stderr_pipe,
                    readers,
                    ProbeOutputLimitExceeded("probe output limit exceeded"),
                )
            if failure_event.is_set():
                self._abort(
                    process,
                    stdout_pipe,
                    stderr_pipe,
                    readers,
                    ProbeExecutionError("subprocess output capture failed"),
                )
            if now >= deadline:
                self._abort(
                    process,
                    stdout_pipe,
                    stderr_pipe,
                    readers,
                    subprocess.TimeoutExpired(
                        cmd=_SAFE_PROBE_CMD_LABEL,
                        timeout=timeout_seconds,
                        output=None,
                        stderr=None,
                    ),
                )
            if process.poll() is not None:
                # Completion is only final once both readers have drained;
                # they may still surface a limit or capture failure.
                self._join_readers(readers)
                if limit_event.is_set():
                    self._abort(
                        process,
                        stdout_pipe,
                        stderr_pipe,
                        readers,
                        ProbeOutputLimitExceeded("probe output limit exceeded"),
                    )
                if failure_event.is_set():
                    self._abort(
                        process,
                        stdout_pipe,
                        stderr_pipe,
                        readers,
                        ProbeExecutionError("subprocess output capture failed"),
                    )
                return self._finish(
                    process,
                    stdout_pipe,
                    stderr_pipe,
                    readers,
                    collector,
                )
            time.sleep(_POLL_INTERVAL_SECONDS)

    def _abort(
        self,
        process: subprocess.Popen[bytes],
        stdout_pipe: object,
        stderr_pipe: object,
        readers: tuple[threading.Thread, threading.Thread],
        primary: BaseException,
    ) -> None:
        """Run the mandatory cleanup for an established terminal condition
        and always raise that primary condition; cleanup failures are
        collected but never exposed publicly."""
        self._terminate_and_reap(process)
        self._join_readers(readers)
        self._close_pipes(stdout_pipe, stderr_pipe)
        raise primary

    @staticmethod
    def _terminate_and_reap(process: subprocess.Popen[bytes]) -> list[BaseException]:
        errors: list[BaseException] = []
        try:
            process.terminate()
        except Exception as exc:
            errors.append(exc)

        reaped = False
        try:
            process.wait(timeout=_TERMINATE_GRACE_SECONDS)
            reaped = True
        except subprocess.TimeoutExpired:
            pass
        except Exception as exc:
            errors.append(exc)

        if not reaped:
            # Grace wait timed out (or failed): the process is still alive.
            try:
                process.kill()
            except Exception as exc:
                errors.append(exc)

        try:
            process.wait()
        except Exception as exc:
            errors.append(exc)
        return errors

    @staticmethod
    def _join_readers(
        readers: tuple[threading.Thread, threading.Thread],
    ) -> list[BaseException]:
        errors: list[BaseException] = []
        for reader in readers:
            try:
                reader.join()
            except Exception as exc:
                errors.append(exc)
        return errors

    @staticmethod
    def _close_pipes(*pipes: object) -> list[BaseException]:
        errors: list[BaseException] = []
        for pipe in pipes:
            if pipe is None:
                continue
            try:
                pipe.close()
            except Exception as exc:
                errors.append(exc)
        return errors

    def _finish(
        self,
        process: subprocess.Popen[bytes],
        stdout_pipe: object,
        stderr_pipe: object,
        readers: tuple[threading.Thread, threading.Thread],
        collector: _BoundedCollector,
    ) -> SubprocessResult:
        """Normal-completion finalization: wait, join readers, close pipes.

        Any cleanup failure here has no primary condition, so it becomes a
        sanitized ProbeExecutionError."""
        errors = self._join_readers(readers)
        returncode: int | None = None
        try:
            returncode = process.wait()
        except Exception as exc:
            errors.append(exc)
        errors.extend(self._close_pipes(stdout_pipe, stderr_pipe))
        if errors or returncode is None:
            raise ProbeExecutionError("subprocess cleanup failed")
        stdout, stderr = collector.snapshot()
        return SubprocessResult(returncode, stdout, stderr)


# ---------------------------------------------------------------------------
# Safe probe runner: fixed allowlist, fixed parsers, sanitized results
# ---------------------------------------------------------------------------

_SAFE_PROBE_EVIDENCE_SOURCE = "safe_probe_runner"
_SAFE_PROBE_PROVENANCE_VALUE = "orchestrator.safe_probe_runner"

_SAFE_PROBE_TIMEOUT_SECONDS = 5
_SAFE_PROBE_MAX_OUTPUT_BYTES = 4096
_SAFE_PROBE_WORKDIR_POLICY = "NO_WORKDIR"
_SAFE_PROBE_ENVIRONMENT_POLICY = "SANITIZED_MINIMAL"

_EXCERPT_LIMIT = 512
_DIGEST_PREFIX = "sha256:"

_VERSION_ARGV_TAIL = ("--version",)
_SMOKE_ARGV_TAIL = (
    "-I",
    "-c",
    "import sys; print(sys.version_info.major); print('ORCHESTRATOR_PROBE_OK')",
)
_POWERSHELL_ARGV_TAIL = (
    "-NoLogo",
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    "$PSVersionTable.PSVersion.ToString()",
)
_SMOKE_MARKER = "ORCHESTRATOR_PROBE_OK"

_PYTHON_VERSION_PATTERN = re.compile(
    r"^Python ([0-9]+(?:\.[0-9]+){1,3}(?:[A-Za-z0-9.+-]*)?)$",
)
_GIT_VERSION_PATTERN = re.compile(r"^git version ([0-9]+(?:\.[0-9A-Za-z-]+)+)$")
_POWERSHELL_VERSION_PATTERN = re.compile(r"^([0-9]+(?:\.[0-9]+){1,3})$")
_SEMVER_PATTERN = re.compile(
    r"^([0-9]+(?:\.[0-9]+){1,3}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$",
)
_NODE_VERSION_PATTERN = re.compile(
    r"^v([0-9]+(?:\.[0-9]+){1,3}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$",
)
_DOCKER_VERSION_PATTERN = re.compile(
    r"^Docker version ([0-9]+(?:\.[0-9]+){1,3}(?:[-+][0-9A-Za-z.-]+)?),(?:\s+.*)?$",
)
_SMOKE_MAJOR_PATTERN = re.compile(r"^[0-9]+$")


def _safe_read_only_definition(
    probe_id: str,
    capability_id: str,
    probe_type: ProbeType,
) -> ProbeDefinition:
    return ProbeDefinition(
        probe_id=probe_id,
        capability_id=capability_id,
        probe_type=probe_type,
        safety_class=ProbeSafetyClass.SAFE_READ_ONLY,
        command_id=probe_id,
        timeout_seconds=_SAFE_PROBE_TIMEOUT_SECONDS,
        max_output_bytes=_SAFE_PROBE_MAX_OUTPUT_BYTES,
        working_directory_policy=_SAFE_PROBE_WORKDIR_POLICY,
        environment_policy=_SAFE_PROBE_ENVIRONMENT_POLICY,
    )


_SAFE_PROBE_DEFINITIONS: tuple[ProbeDefinition, ...] = (
    _safe_read_only_definition(
        "runtime.python.presence",
        "runtime.python",
        ProbeType.PRESENCE,
    ),
    _safe_read_only_definition(
        "runtime.python.version",
        "runtime.python",
        ProbeType.VERSION,
    ),
    _safe_read_only_definition(
        "runtime.python.runtime_smoke",
        "runtime.python",
        ProbeType.READ_ONLY_OPERATION,
    ),
    _safe_read_only_definition(
        "vcs.git.presence",
        "vcs.git",
        ProbeType.PRESENCE,
    ),
    _safe_read_only_definition(
        "vcs.git.version",
        "vcs.git",
        ProbeType.VERSION,
    ),
    _safe_read_only_definition(
        "shell.powershell.presence",
        "shell.powershell",
        ProbeType.PRESENCE,
    ),
    _safe_read_only_definition(
        "shell.powershell.version",
        "shell.powershell",
        ProbeType.VERSION,
    ),
    _safe_read_only_definition(
        "runtime.node.presence",
        "runtime.node",
        ProbeType.PRESENCE,
    ),
    _safe_read_only_definition(
        "runtime.node.version",
        "runtime.node",
        ProbeType.VERSION,
    ),
    _safe_read_only_definition(
        "runtime.npm.presence",
        "runtime.npm",
        ProbeType.PRESENCE,
    ),
    _safe_read_only_definition(
        "runtime.npm.version",
        "runtime.npm",
        ProbeType.VERSION,
    ),
    _safe_read_only_definition(
        "editor.vscode.presence",
        "editor.vscode",
        ProbeType.PRESENCE,
    ),
    _safe_read_only_definition(
        "editor.vscode.version",
        "editor.vscode",
        ProbeType.VERSION,
    ),
    _safe_read_only_definition(
        "container.docker.presence",
        "container.docker",
        ProbeType.PRESENCE,
    ),
    _safe_read_only_definition(
        "container.docker.cli_version",
        "container.docker",
        ProbeType.VERSION,
    ),
)


_Classification = (
    tuple[ProbeOutcome, ProbeFailureCode | None, ScalarValue, str | None, str | None]
)


def _safe_probe_definition(probe_id: str) -> ProbeDefinition | None:
    """The owned definition for ``probe_id`` from the fixed allowlist."""
    for item in _SAFE_PROBE_DEFINITIONS:
        if item.probe_id == probe_id:
            return item
    return None


def _owned_definition(definition: ProbeDefinition) -> ProbeDefinition:
    """Ordered ownership, command and complete-definition validation."""
    probe_id = definition.probe_id
    owned = _safe_probe_definition(probe_id)
    if owned is None:
        raise ProbeConfigurationError(
            f"probe is not owned by safe probe runner: {probe_id}",
        )

    command_id = definition.command_id
    if command_id is None:
        raise ProbeConfigurationError(
            f"safe probe runner command_id is required: {probe_id}",
        )

    if _safe_probe_definition(command_id) is None:
        raise ProbeConfigurationError(
            f"unknown safe probe command_id: {command_id}",
        )

    if command_id != probe_id:
        raise ProbeConfigurationError(
            f"safe probe command_id mismatch: {probe_id}",
        )

    if definition != owned:
        raise ProbeConfigurationError(
            f"safe probe definition mismatch: {probe_id}",
        )
    return owned


def _validated_provider_kind(provider: ProviderHandle) -> ProviderKind:
    """Provider kind and executable extension must be coherent."""
    kind = provider.provider_kind
    suffix = provider.executable_path.suffix.lower()
    if kind is ProviderKind.EXECUTABLE:
        coherent = suffix not in (".cmd", ".bat")
    else:
        coherent = suffix == ".cmd"
    if not coherent:
        raise ProbeConfigurationError(
            "provider kind does not match executable extension",
        )
    return kind


def _validate_subprocess_environment(
    environment: tuple[EnvironmentEntry, ...],
) -> None:
    """Allowlisted, canonically written, unique names in allowlist order."""
    canonical_names: list[str] = []
    for entry in environment:
        canonical = entry.name.upper()
        if canonical not in WINDOWS_PROBE_ENVIRONMENT:
            raise ProbeConfigurationError(
                f"probe environment variable not allowed: {canonical}",
            )
        if entry.name != canonical:
            raise ProbeConfigurationError(
                "probe environment variable name is not canonical: " + entry.name,
            )
        if canonical in canonical_names:
            raise ProbeConfigurationError(
                f"duplicate probe environment variable: {canonical}",
            )
        canonical_names.append(canonical)

    positions = [WINDOWS_PROBE_ENVIRONMENT.index(name) for name in canonical_names]
    if positions != sorted(positions):
        raise ProbeConfigurationError(
            "probe environment variables are not in canonical order",
        )


def _environment_mapping(
    environment: tuple[EnvironmentEntry, ...],
) -> dict[str, str]:
    """Fresh subprocess mapping for exactly one invocation."""
    _validate_subprocess_environment(environment)
    return {entry.name: entry.value for entry in environment}


def _argv_tail(probe_id: str) -> tuple[str, ...]:
    """The fixed, allowlisted argv tail for one owned probe."""
    if probe_id == "runtime.python.runtime_smoke":
        return _SMOKE_ARGV_TAIL
    if probe_id == "shell.powershell.version":
        return _POWERSHELL_ARGV_TAIL
    return _VERSION_ARGV_TAIL


def _decoded_lines(payload: bytes) -> tuple[str, ...]:
    """Split and individually trim lines after UTF-8 replacement decoding."""
    return tuple(
        line.strip()
        for line in payload.decode("utf-8", errors="replace").splitlines()
    )


def _has_output(payload: bytes) -> bool:
    return any(line != "" for line in _decoded_lines(payload))


def _single_output_line(stdout: bytes, stderr: bytes) -> str | None:
    """Exactly one non-empty stdout line and no stderr output at all."""
    if _has_output(stderr):
        return None
    lines = _decoded_lines(stdout)
    if len(lines) != 1 or lines[0] == "":
        return None
    return lines[0]


def _python_version_line(stdout: bytes, stderr: bytes) -> str | None:
    """Exactly one non-empty line across stdout followed by stderr."""
    lines = tuple(
        line
        for line in (*_decoded_lines(stdout), *_decoded_lines(stderr))
        if line != ""
    )
    if len(lines) != 1:
        return None
    return lines[0]


def _first_match(pattern: re.Pattern[str], value: str) -> str | None:
    match = pattern.match(value)
    return None if match is None else match.group(1)


def _parse_smoke(stdout: bytes, stderr: bytes) -> str | None:
    """Exactly two stdout lines: a major version and the fixed marker."""
    if _has_output(stderr):
        return None
    lines = _decoded_lines(stdout)
    if len(lines) != 2:
        return None
    if _SMOKE_MAJOR_PATTERN.match(lines[0]) is None:
        return None
    if lines[1] != _SMOKE_MARKER:
        return None
    return lines[0]


def _parse_vscode(stdout: bytes, stderr: bytes) -> str | None:
    """The first stdout line, with every later line ignored."""
    if _has_output(stderr):
        return None
    lines = _decoded_lines(stdout)
    if not lines:
        return None
    return _first_match(_SEMVER_PATTERN, lines[0])


def _parse_normalized_value(
    probe_id: str,
    stdout: bytes,
    stderr: bytes,
) -> str | None:
    """The fixed parser for one owned probe, or None for invalid output."""
    if probe_id == "runtime.python.version":
        line = _python_version_line(stdout, stderr)
        return None if line is None else _first_match(_PYTHON_VERSION_PATTERN, line)
    if probe_id == "runtime.python.runtime_smoke":
        return _parse_smoke(stdout, stderr)
    if probe_id == "vcs.git.version":
        line = _single_output_line(stdout, stderr)
        return None if line is None else _first_match(_GIT_VERSION_PATTERN, line)
    if probe_id == "shell.powershell.version":
        line = _single_output_line(stdout, stderr)
        return (
            None
            if line is None
            else _first_match(_POWERSHELL_VERSION_PATTERN, line)
        )
    if probe_id == "runtime.node.version":
        line = _single_output_line(stdout, stderr)
        return None if line is None else _first_match(_NODE_VERSION_PATTERN, line)
    if probe_id == "editor.vscode.version":
        return _parse_vscode(stdout, stderr)
    if probe_id == "container.docker.cli_version":
        line = _single_output_line(stdout, stderr)
        return None if line is None else _first_match(_DOCKER_VERSION_PATTERN, line)
    line = _single_output_line(stdout, stderr)
    return None if line is None else _first_match(_SEMVER_PATTERN, line)


def _output_digest(stdout: bytes, stderr: bytes) -> str:
    """Exact digest framing over the complete bounded output bytes."""
    framed = b"stdout\0" + stdout + b"\0stderr\0" + stderr
    return _DIGEST_PREFIX + hashlib.sha256(framed).hexdigest()


def _sanitize_excerpt(payload: bytes) -> str:
    """Bounded, control-free, whitespace-collapsed diagnostic text."""
    text = payload.decode("utf-8", errors="replace")
    for control in ("\r", "\n", "\t"):
        text = text.replace(control, " ")
    return " ".join(text.split())[:_EXCERPT_LIMIT]


def _fixed_diagnostic(code: ProbeFailureCode) -> str:
    """Fixed, leak-free diagnostics for results without usable output."""
    if code is ProbeFailureCode.EXECUTABLE_NOT_FOUND:
        return "probe executable is not available"
    if code is ProbeFailureCode.PERMISSION_DENIED:
        return "probe executable is not permitted"
    if code is ProbeFailureCode.TIMEOUT:
        return "probe did not complete within its fixed timeout"
    if code is ProbeFailureCode.OUTPUT_LIMIT_EXCEEDED:
        return "probe output exceeded the fixed capture limit"
    if code is ProbeFailureCode.VERSION_UNAVAILABLE:
        return "provider wrapper version cannot be queried safely"
    if code is ProbeFailureCode.INVALID_OUTPUT:
        return "probe output is invalid"
    return "probe execution failed"


def _excerpt_diagnostic(
    captured: SubprocessResult,
    fallback: ProbeFailureCode,
) -> str:
    """Sanitized stderr, else sanitized stdout, else the fixed message."""
    from_stderr = _sanitize_excerpt(captured.stderr)
    if from_stderr:
        return from_stderr
    from_stdout = _sanitize_excerpt(captured.stdout)
    if from_stdout:
        return from_stdout
    return _fixed_diagnostic(fallback)


def _failure(
    code: ProbeFailureCode,
) -> tuple[ProbeOutcome, ProbeFailureCode, None, None, str]:
    """Execution-exception classification: ERROR, or TIMEOUT when timed out,
    with no digest and no normalized value."""
    if code is ProbeFailureCode.TIMEOUT:
        outcome = ProbeOutcome.TIMEOUT
    else:
        outcome = ProbeOutcome.ERROR
    return (outcome, code, None, None, _fixed_diagnostic(code))


class SafeProbeRunner:
    """Serialized, allowlisted read-only probe runner with sanitized results."""

    def __init__(
        self,
        executor: SubprocessExecutor,
        clock: Callable[[], datetime],
        uuid_factory: Callable[[], UUID],
    ) -> None:
        self._executor = executor
        self._clock = clock
        self._uuid_factory = uuid_factory
        self._lock = threading.Lock()

    def run(
        self,
        definition: ProbeDefinition,
        provider: ProviderHandle,
        environment: tuple[EnvironmentEntry, ...],
    ) -> ProbeResult:
        """Validate, execute and classify one owned probe under the lock."""
        with self._lock:
            return self._run_locked(definition, provider, environment)

    def _run_locked(
        self,
        definition: ProbeDefinition,
        provider: ProviderHandle,
        environment: tuple[EnvironmentEntry, ...],
    ) -> ProbeResult:
        if type(environment) is not tuple:
            raise ProbeConfigurationError("probe environment must be tuple")
        for entry in environment:
            if type(entry) is not EnvironmentEntry:
                raise ProbeConfigurationError(
                    "probe environment entry must be EnvironmentEntry",
                )

        owned = _owned_definition(definition)
        provider_kind = _validated_provider_kind(provider)
        if (
            provider_kind is ProviderKind.CMD_WRAPPER
            and owned.probe_type is ProbeType.READ_ONLY_OPERATION
        ):
            raise ProbeConfigurationError(
                "safe probe command does not support CMD provider: "
                + definition.probe_id,
            )

        subprocess_run = (
            provider_kind is ProviderKind.EXECUTABLE
            and owned.probe_type is not ProbeType.PRESENCE
        )
        if subprocess_run:
            _validate_subprocess_environment(environment)

        started_at = self._clock()
        probe_result_id = self._uuid_factory()

        outcome: ProbeOutcome
        failure_code: ProbeFailureCode | None
        normalized_value: ScalarValue
        digest: str | None
        diagnostic: str | None

        if owned.probe_type is ProbeType.PRESENCE:
            outcome = ProbeOutcome.PASS
            failure_code = None
            normalized_value = provider.provider_reference
            digest = None
            diagnostic = None
        elif provider_kind is ProviderKind.CMD_WRAPPER:
            outcome = ProbeOutcome.UNSUPPORTED
            failure_code = ProbeFailureCode.VERSION_UNAVAILABLE
            normalized_value = None
            digest = None
            diagnostic = _fixed_diagnostic(ProbeFailureCode.VERSION_UNAVAILABLE)
        else:
            (
                outcome,
                failure_code,
                normalized_value,
                digest,
                diagnostic,
            ) = self._execute(
                owned,
                provider,
                _environment_mapping(environment),
            )

        completed_at = self._clock()
        if completed_at < started_at:
            raise ProbeExecutionError("probe clock moved backwards")

        evidence = EvidenceEntry(
            source=_SAFE_PROBE_EVIDENCE_SOURCE,
            key=definition.probe_id,
            normalized_value=normalized_value,
            output_digest=digest,
            diagnostic_excerpt=diagnostic,
            observed_at=completed_at,
            provenance=(
                ProvenanceEntry(
                    key="source",
                    value=_SAFE_PROBE_PROVENANCE_VALUE,
                ),
            ),
        )
        return ProbeResult(
            probe_result_id=probe_result_id,
            probe_id=definition.probe_id,
            capability_id=definition.capability_id,
            worker_id=provider.worker_id,
            provider_reference=provider.provider_reference,
            started_at=started_at,
            completed_at=completed_at,
            outcome=outcome,
            normalized_value=normalized_value,
            failure_code=failure_code,
            evidence=(evidence,),
        )

    def _execute(
        self,
        definition: ProbeDefinition,
        provider: ProviderHandle,
        env: dict[str, str],
    ) -> _Classification:
        """One fixed-argv invocation, its defensive checks and classification."""
        argv = (str(provider.executable_path), *_argv_tail(definition.probe_id))
        try:
            captured = self._executor.run(
                argv=argv,
                cwd=None,
                env=env,
                timeout_seconds=definition.timeout_seconds,
                max_output_bytes=definition.max_output_bytes,
            )
        except ProbeExecutionError:
            raise
        except FileNotFoundError:
            return _failure(ProbeFailureCode.EXECUTABLE_NOT_FOUND)
        except PermissionError:
            return _failure(ProbeFailureCode.PERMISSION_DENIED)
        except subprocess.TimeoutExpired:
            return _failure(ProbeFailureCode.TIMEOUT)
        except ProbeOutputLimitExceeded:
            return _failure(ProbeFailureCode.OUTPUT_LIMIT_EXCEEDED)
        except Exception:
            return _failure(ProbeFailureCode.PROBE_EXECUTION_FAILED)

        if type(captured) is not SubprocessResult:
            raise ProbeExecutionError("subprocess executor returned invalid result")

        if (
            len(captured.stdout) + len(captured.stderr) > definition.max_output_bytes
        ):
            raise ProbeExecutionError(
                "subprocess executor violated output limit contract",
            )

        digest = _output_digest(captured.stdout, captured.stderr)
        if captured.returncode != 0:
            code = ProbeFailureCode.PROBE_EXECUTION_FAILED
            return (
                ProbeOutcome.FAIL,
                code,
                None,
                digest,
                _excerpt_diagnostic(captured, code),
            )

        normalized = _parse_normalized_value(
            definition.probe_id,
            captured.stdout,
            captured.stderr,
        )
        if normalized is None:
            code = ProbeFailureCode.INVALID_OUTPUT
            return (
                ProbeOutcome.FAIL,
                code,
                None,
                digest,
                _excerpt_diagnostic(captured, code),
            )
        return (ProbeOutcome.PASS, None, normalized, digest, None)
