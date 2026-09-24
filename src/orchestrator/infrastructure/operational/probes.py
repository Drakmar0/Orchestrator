"""Bounded, shell-free subprocess executor for safe probe runs."""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

__all__ = (
    "SubprocessExecutor",
    "SubprocessResult",
    "BoundedSubprocessExecutor",
    "ProbeOutputLimitExceeded",
    "ProbeExecutionError",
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
