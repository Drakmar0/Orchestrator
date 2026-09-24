"""Contract tests for Task 17: bounded executor and SafeProbeRunner.

Phase B pins the public surface, ``SubprocessResult``, both error types and
``BoundedSubprocessExecutor``. Phase C extends this same file with
``SafeProbeRunner``: its API, per-instance lock, static allowlist, ordered
validation, provider policy, fixed argv and parsers, classification,
digest/diagnostic/evidence construction, clock/UUID lifecycle, per-runner
serialization and raw-output lifetime.

Both phases exercise the real production module
``orchestrator.infrastructure.operational.probes``. It is resolved lazily
inside test execution via ``importlib.import_module`` so an unimplemented
symbol fails during execution instead of at collection, keeping every RED
item attributable to the exact contract that is still missing.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import hashlib
import importlib
import inspect
import pathlib
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any, get_args, get_origin, get_type_hints
from unittest import mock
from uuid import UUID

import pytest

PROBES_MODULE = "orchestrator.infrastructure.operational.probes"

# Closed Task-17 contract literals (Phase B subset; Phase C adds SafeProbeRunner).
EXPECTED_ALL = (
    "SubprocessExecutor",
    "SubprocessResult",
    "BoundedSubprocessExecutor",
    "ProbeOutputLimitExceeded",
    "ProbeExecutionError",
)

READ_CHUNK_BYTES = 4096
POLL_INTERVAL_SECONDS = 0.01
TERMINATE_GRACE_SECONDS = 0.5

ARGV = ("C:\\probe-harness\\fake-probe.exe", "--flag", "sentinel-argv-value")
CWD = Path("C:\\probe-harness\\work")
ENV = {"PATH": "C:\\probe-harness\\bin", "SYSTEMROOT": "C:\\Windows"}

GATE_TIMEOUT_SECONDS = 5.0
SAFETY_ITERATIONS = 8


def probes_module() -> Any:
    """Resolve the production module lazily so RED fails during execution."""
    return importlib.import_module(PROBES_MODULE)


def _executor_type() -> type:
    return probes_module().BoundedSubprocessExecutor



# ---------------------------------------------------------------------------
# Deterministic test doubles (no real processes; threads only those started
# by the future executor; no filesystem or network access)
# ---------------------------------------------------------------------------


class FakePipe:
    """Deterministic binary pipe double with chunked reads and EOF."""

    def __init__(
        self,
        chunks: bytes | Sequence[bytes] = (),
        *,
        fail_with: BaseException | None = None,
        block_until: threading.Event | None = None,
        block_timeout: float = GATE_TIMEOUT_SECONDS,
        close_error: BaseException | None = None,
    ) -> None:
        if type(chunks) is bytes:
            self._chunks: list[bytes] = [] if chunks == b"" else [chunks]
        else:
            self._chunks = list(chunks)
        self._fail_with = fail_with
        self._fail_pending = fail_with is not None
        self._block_until = block_until
        self._block_timeout = block_timeout
        self._close_error = close_error
        self.read_sizes: list[int] = []
        self.read_threads: list[threading.Thread] = []
        self.eof_reached = False
        self.close_calls = 0

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        self.read_threads.append(threading.current_thread())
        if self._block_until is not None:
            if not self._block_until.wait(self._block_timeout):
                # Surface a sequential-drain bug as a bounded reader failure
                # instead of deadlocking the suite.
                raise RuntimeError(
                    "fake pipe block timeout: streams not drained concurrently",
                )
        if self._chunks:
            chunk = self._chunks.pop(0)
            if len(chunk) > size:
                self._chunks.insert(0, chunk[size:])
                return chunk[:size]
            return chunk
        if self._fail_pending:
            # Deliver every prepared chunk first; fail on the next read.
            self._fail_pending = False
            assert self._fail_with is not None
            raise self._fail_with
        self.eof_reached = True
        return b""

    def close(self) -> None:
        self.close_calls += 1
        if self._close_error is not None:
            raise self._close_error


class FakeProcess:
    """Deterministic Popen double exposing only the contract surface."""

    def __init__(
        self,
        stdout: FakePipe | None,
        stderr: FakePipe | None,
        *,
        returncode: int = 0,
        running: bool = False,
        terminate_stops: bool = True,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self._returncode = returncode
        self._running = running
        self._terminate_stops = terminate_stops
        self.poll_calls = 0
        self.wait_calls: list[float | None] = []
        self.terminate_calls = 0
        self.kill_calls = 0

    def poll(self) -> int | None:
        self.poll_calls += 1
        if self._running:
            return None
        return self._returncode

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls.append(timeout)
        if not self._running:
            return self._returncode
        if timeout is None:
            raise RuntimeError("fake process wait would block forever")
        raise subprocess.TimeoutExpired(cmd="fake-process", timeout=timeout)

    def terminate(self) -> None:
        self.terminate_calls += 1
        if self._terminate_stops:
            self._running = False

    def kill(self) -> None:
        self.kill_calls += 1
        self._running = False
        self._returncode = -9



class RecordingFactory:
    """popen_factory double recording exactly the launch invocation."""

    def __init__(
        self,
        process: FakeProcess | None = None,
        error: BaseException | None = None,
    ) -> None:
        self._process = process
        self._error = error
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def __call__(self, *args: Any, **kwargs: Any) -> FakeProcess:
        self.calls.append((args, kwargs))
        if self._error is not None:
            raise self._error
        assert self._process is not None
        return self._process


class FakeClock:
    """Injected monotonic double with optional gate on a chosen call index."""

    def __init__(
        self,
        values: Sequence[float],
        *,
        gate_on_call: int | None = None,
        gate_condition: Callable[[], bool] | None = None,
        raise_on_call: int | None = None,
        raise_error: BaseException | None = None,
    ) -> None:
        self._values: list[float] = list(values)
        self._gate_on_call = gate_on_call
        self._gate_condition = gate_condition
        self._raise_on_call = raise_on_call
        self._raise_error = raise_error
        self.calls = 0
        self.gate_timed_out = False

    def __call__(self) -> float:
        self.calls += 1
        if self._raise_on_call is not None and self.calls == self._raise_on_call:
            assert self._raise_error is not None
            raise self._raise_error
        if (
            self._gate_on_call is not None
            and self.calls == self._gate_on_call
            and self._gate_condition is not None
        ):
            deadline = time.monotonic() + GATE_TIMEOUT_SECONDS
            while not self._gate_condition():
                if time.monotonic() >= deadline:
                    self.gate_timed_out = True
                    break
                time.sleep(0.001)
        if len(self._values) > 1:
            return self._values.pop(0)
        if self._values:
            return self._values[0]
        return 0.0


def _safety_clock(gate_condition: Callable[[], bool] | None = None) -> FakeClock:
    """Within deadline for a bounded number of iterations, then force-expire,
    so a broken implementation fails instead of hanging the suite."""
    values = [0.0] * SAFETY_ITERATIONS + [10_000.0]
    return FakeClock(
        values,
        gate_on_call=2 if gate_condition is not None else None,
        gate_condition=gate_condition,
    )


def _readers_drained(pipes: tuple[FakePipe, ...]) -> Callable[[], bool]:
    """Gate condition: every reading thread has exited (terminal conditions
    are signalled before thread exit)."""

    def condition() -> bool:
        threads = [
            thread
            for pipe in pipes
            for thread in set(pipe.read_threads)
        ]
        if not threads:
            return False
        return all(not thread.is_alive() for thread in threads)

    return condition


def _run(
    executor: Any,
    *,
    argv: tuple[str, ...] = ARGV,
    cwd: Path | None = CWD,
    env: dict[str, str] | None = None,
    timeout_seconds: float = 1.0,
    max_output_bytes: int = 1024,
) -> Any:
    return executor.run(
        argv=argv,
        cwd=cwd,
        env=dict(ENV) if env is None else env,
        timeout_seconds=timeout_seconds,
        max_output_bytes=max_output_bytes,
    )


def _executor(
    factory: RecordingFactory,
    monotonic: Callable[[], float] | None = None,
) -> Any:
    return _executor_type()(
        popen_factory=factory,
        monotonic=time.monotonic if monotonic is None else monotonic,
    )


def _launch_setup(
    stdout_chunks: bytes | Sequence[bytes] = (),
    stderr_chunks: bytes | Sequence[bytes] = (),
    *,
    returncode: int = 0,
    running: bool = False,
    terminate_stops: bool = True,
    stdout_pipe: FakePipe | None = None,
    stderr_pipe: FakePipe | None = None,
    stdout_available: bool = True,
    stderr_available: bool = True,
) -> tuple[RecordingFactory, FakeProcess, FakePipe, FakePipe]:
    out = stdout_pipe if stdout_pipe is not None else FakePipe(stdout_chunks)
    err = stderr_pipe if stderr_pipe is not None else FakePipe(stderr_chunks)
    process = FakeProcess(
        out if stdout_available else None,
        err if stderr_available else None,
        returncode=returncode,
        running=running,
        terminate_stops=terminate_stops,
    )
    return RecordingFactory(process), process, out, err


# ---------------------------------------------------------------------------
# Module surface and error types
# ---------------------------------------------------------------------------


def test_module_exports_exact_phase_b_public_surface() -> None:
    module = probes_module()
    # Phase C extends this closed surface with exactly SafeProbeRunner, so the
    # Phase-B names stay the exact leading order of ``__all__`` and no other
    # export may be added (the full tuple is pinned by the Phase-C test).
    exported = tuple(module.__all__)
    assert exported[: len(EXPECTED_ALL)] == EXPECTED_ALL
    assert exported[len(EXPECTED_ALL) :] == EXPECTED_ALL_PHASE_C[len(EXPECTED_ALL) :]
    for name in EXPECTED_ALL:
        assert hasattr(module, name), name


def test_error_types_are_exception_classes() -> None:
    module = probes_module()
    for name in ("ProbeOutputLimitExceeded", "ProbeExecutionError"):
        error_type = getattr(module, name)
        assert isinstance(error_type, type)
        assert issubclass(error_type, Exception)


def test_error_types_derive_from_runtime_error() -> None:
    module = probes_module()
    assert issubclass(module.ProbeOutputLimitExceeded, RuntimeError)
    assert issubclass(module.ProbeExecutionError, RuntimeError)


def test_error_types_are_distinct() -> None:
    module = probes_module()
    limit = module.ProbeOutputLimitExceeded
    execution = module.ProbeExecutionError
    assert limit is not execution
    assert not issubclass(limit, execution)
    assert not issubclass(execution, limit)


# ---------------------------------------------------------------------------
# SubprocessResult
# ---------------------------------------------------------------------------


def test_subprocess_result_is_frozen_slotted_dataclass() -> None:
    result_type = probes_module().SubprocessResult
    assert dataclasses.is_dataclass(result_type)
    assert result_type.__dataclass_params__.frozen is True
    assert getattr(result_type, "__slots__", None) == (
        "returncode",
        "stdout",
        "stderr",
    )
    instance = result_type(0, b"", b"")
    assert not hasattr(instance, "__dict__")
    assert not hasattr(instance, "__weakref__")


def test_subprocess_result_fields_exact_order_and_type_hints() -> None:
    result_type = probes_module().SubprocessResult
    assert tuple(field.name for field in dataclasses.fields(result_type)) == (
        "returncode",
        "stdout",
        "stderr",
    )
    assert get_type_hints(result_type) == {
        "returncode": int,
        "stdout": bytes,
        "stderr": bytes,
    }


@pytest.mark.parametrize("returncode", (1, 7, 0, -1, -9))
def test_subprocess_result_accepts_exact_int_returncodes(returncode: int) -> None:
    result_type = probes_module().SubprocessResult
    result = result_type(returncode, b"out", b"err")
    assert result.returncode == returncode
    assert result.stdout == b"out"
    assert result.stderr == b"err"


def test_subprocess_result_rejects_bool_returncode() -> None:
    result_type = probes_module().SubprocessResult
    with pytest.raises(TypeError) as excinfo:
        result_type(True, b"", b"")
    assert str(excinfo.value) == "subprocess returncode must be int"


def test_subprocess_result_accepts_empty_bytes() -> None:
    result_type = probes_module().SubprocessResult
    result = result_type(0, b"", b"")
    assert result.stdout == b""
    assert result.stderr == b""


def test_subprocess_result_preserves_content_verbatim() -> None:
    result_type = probes_module().SubprocessResult
    stdout = bytes(range(256))
    stderr = b"\x00\xff\n\r\t tail"
    result = result_type(3, stdout, stderr)
    assert result.stdout is stdout
    assert result.stderr is stderr


def test_subprocess_result_structural_equality() -> None:
    result_type = probes_module().SubprocessResult
    left = result_type(0, b"same", b"data")
    right = result_type(0, b"same", b"data")
    other = result_type(1, b"same", b"data")
    assert left == right
    assert left != other
    assert not (left == other)


def test_subprocess_result_is_naturally_hashable() -> None:
    result_type = probes_module().SubprocessResult
    left = result_type(0, b"same", b"data")
    right = result_type(0, b"same", b"data")
    assert hash(left) == hash(right)
    assert len({left, right}) == 1


# ---------------------------------------------------------------------------
# SubprocessExecutor protocol surface
# ---------------------------------------------------------------------------


def test_subprocess_executor_declares_exact_run_signature() -> None:
    module = probes_module()
    protocol_type = module.SubprocessExecutor
    signature = inspect.signature(protocol_type.run)
    parameters = tuple(signature.parameters.items())
    assert tuple(name for name, _ in parameters) == (
        "self",
        "argv",
        "cwd",
        "env",
        "timeout_seconds",
        "max_output_bytes",
    )
    assert parameters[0][1].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    for _, parameter in parameters[1:]:
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, parameter.name
    assert not any(
        parameter.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        )
        for _, parameter in parameters
    )
    assert "shell" not in signature.parameters


def test_subprocess_executor_declares_exact_type_hints() -> None:
    module = probes_module()
    hints = get_type_hints(module.SubprocessExecutor.run)
    assert hints == {
        "argv": tuple[str, ...],
        "cwd": Path | None,
        "env": dict[str, str],
        "timeout_seconds": float,
        "max_output_bytes": int,
        "return": module.SubprocessResult,
    }


def test_subprocess_executor_is_a_protocol_declaration() -> None:
    from typing import Protocol

    protocol_type = probes_module().SubprocessExecutor
    assert Protocol in inspect.getmro(protocol_type)



@pytest.mark.parametrize("returncode", (1.0, "0", None, [0]))
def test_subprocess_result_rejects_non_int_returncode(returncode: object) -> None:
    result_type = probes_module().SubprocessResult
    with pytest.raises(TypeError) as excinfo:
        result_type(returncode, b"", b"")  # type: ignore[arg-type]
    assert str(excinfo.value) == "subprocess returncode must be int"


@pytest.mark.parametrize("stdout", (bytearray(b"x"), memoryview(b"x"), "x", None))
def test_subprocess_result_rejects_non_bytes_stdout(stdout: object) -> None:
    result_type = probes_module().SubprocessResult
    with pytest.raises(TypeError) as excinfo:
        result_type(0, stdout, b"")  # type: ignore[arg-type]
    assert str(excinfo.value) == "subprocess stdout must be bytes"


@pytest.mark.parametrize("stderr", (bytearray(b"x"), memoryview(b"x"), "x", None))
def test_subprocess_result_rejects_non_bytes_stderr(stderr: object) -> None:
    result_type = probes_module().SubprocessResult
    with pytest.raises(TypeError) as excinfo:
        result_type(0, b"", stderr)  # type: ignore[arg-type]
    assert str(excinfo.value) == "subprocess stderr must be bytes"



# ---------------------------------------------------------------------------
# BoundedSubprocessExecutor constructor and private constants
# ---------------------------------------------------------------------------


def test_bounded_executor_constructor_exact_signature() -> None:
    signature = inspect.signature(_executor_type().__init__)
    parameters = tuple(signature.parameters.items())
    assert tuple(name for name, _ in parameters) == (
        "self",
        "popen_factory",
        "monotonic",
    )
    assert parameters[1][1].default is subprocess.Popen
    assert parameters[2][1].default is time.monotonic
    assert parameters[1][1].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert parameters[2][1].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD


def test_bounded_executor_constructs_with_default_dependencies() -> None:
    instance = _executor_type()()
    assert isinstance(instance, _executor_type())


def _executor_constant(name: str) -> Any:
    module = probes_module()
    executor_type = module.BoundedSubprocessExecutor
    for owner in (module, executor_type):
        if hasattr(owner, name):
            return getattr(owner, name)
    pytest.fail(f"private constant {name} not observable on module or class")


def test_private_constant_read_chunk_bytes_is_4096() -> None:
    assert _executor_constant("_READ_CHUNK_BYTES") == READ_CHUNK_BYTES


def test_private_constant_poll_interval_is_001() -> None:
    assert _executor_constant("_POLL_INTERVAL_SECONDS") == POLL_INTERVAL_SECONDS


def test_private_constant_terminate_grace_is_0_5() -> None:
    assert _executor_constant("_TERMINATE_GRACE_SECONDS") == TERMINATE_GRACE_SECONDS


# ---------------------------------------------------------------------------
# Direct input validation before process launch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("timeout_seconds", (0, 0.0, -1, -0.5))
def test_non_positive_timeout_rejected_before_launch(timeout_seconds: float) -> None:
    factory = RecordingFactory(FakeProcess(FakePipe(), FakePipe()))
    executor = _executor(factory)
    with pytest.raises(ValueError) as excinfo:
        _run(executor, timeout_seconds=timeout_seconds)
    assert str(excinfo.value) == "timeout_seconds must be greater than zero"
    assert factory.calls == []


@pytest.mark.parametrize("max_output_bytes", (0, -1, -4096))
def test_non_positive_output_limit_rejected_before_launch(
    max_output_bytes: int,
) -> None:
    factory = RecordingFactory(FakeProcess(FakePipe(), FakePipe()))
    executor = _executor(factory)
    with pytest.raises(ValueError) as excinfo:
        _run(executor, max_output_bytes=max_output_bytes)
    assert str(excinfo.value) == "max_output_bytes must be greater than zero"
    assert factory.calls == []


# ---------------------------------------------------------------------------
# Process launch contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cwd", (None, CWD))
def test_launch_uses_exact_shell_free_binary_invocation(cwd: Path | None) -> None:
    factory, process, _, _ = _launch_setup(b"out", b"err")
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, cwd=cwd, timeout_seconds=30.0)

    assert len(factory.calls) == 1
    args, kwargs = factory.calls[0]
    assert args == (ARGV,)
    assert isinstance(args[0], tuple)
    assert kwargs == {
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "cwd": cwd,
        "env": dict(ENV),
    }
    assert type(result) is probes_module().SubprocessResult
    assert process.terminate_calls == 0
    assert process.kill_calls == 0


# ---------------------------------------------------------------------------
# Successful bounded capture
# ---------------------------------------------------------------------------


def test_success_captures_stdout_only() -> None:
    factory, process, out, err = _launch_setup(b"hello stdout", b"")
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, timeout_seconds=30.0)

    assert type(result) is probes_module().SubprocessResult
    assert result.stdout == b"hello stdout"
    assert result.stderr == b""
    assert result.returncode == 0
    assert out.eof_reached and err.eof_reached
    assert out.close_calls >= 1 and err.close_calls >= 1
    assert process.terminate_calls == 0
    assert process.kill_calls == 0


def test_success_captures_stderr_only() -> None:
    factory, process, _, err = _launch_setup(b"", b"hello stderr")
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, timeout_seconds=30.0)

    assert type(result) is probes_module().SubprocessResult
    assert result.stdout == b""
    assert result.stderr == b"hello stderr"
    assert err.eof_reached
    assert process.terminate_calls == 0
    assert process.kill_calls == 0


def test_success_captures_stdout_and_stderr_together() -> None:
    stdout = bytes(range(256)) * 2
    stderr = b"\xff\x00 diagnostic"
    factory, _, _, _ = _launch_setup(stdout, stderr, returncode=7)
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, timeout_seconds=30.0)

    assert type(result) is probes_module().SubprocessResult
    assert result.stdout == stdout
    assert result.stderr == stderr
    assert result.returncode == 7
    assert len(result.stdout) + len(result.stderr) <= 1024


def test_success_with_empty_output() -> None:
    factory, process, out, err = _launch_setup(b"", b"")
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, timeout_seconds=30.0)

    assert result.stdout == b""
    assert result.stderr == b""
    assert out.close_calls >= 1 and err.close_calls >= 1
    assert process.terminate_calls == 0
    assert process.kill_calls == 0


def test_success_completes_process_and_joins_both_readers() -> None:
    factory, process, out, err = _launch_setup(b"partial ", b"data")
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, timeout_seconds=30.0)

    assert type(result) is probes_module().SubprocessResult
    assert process.wait_calls or process.poll_calls
    assert out.read_threads and err.read_threads
    assert all(not thread.is_alive() for thread in out.read_threads)
    assert all(not thread.is_alive() for thread in err.read_threads)
    assert out.eof_reached and err.eof_reached
    assert out.close_calls >= 1 and err.close_calls >= 1


# ---------------------------------------------------------------------------
# Two-reader strategy
# ---------------------------------------------------------------------------


def test_exactly_two_reader_threads_drain_one_stream_each() -> None:
    factory, _, out, err = _launch_setup(b"stdout-data", b"stderr-data")
    executor = _executor(factory, monotonic=_safety_clock())
    _run(executor, timeout_seconds=30.0)

    out_threads = set(out.read_threads)
    err_threads = set(err.read_threads)
    assert len(out_threads) == 1
    assert len(err_threads) == 1
    assert out_threads.isdisjoint(err_threads)
    assert len(out_threads | err_threads) == 2


def test_one_full_stream_cannot_block_the_other() -> None:
    stderr_drained = threading.Event()
    # stdout blocks its first read until stderr has reached EOF; a
    # sequential single-threaded drain would hit the bounded fake timeout
    # and surface as a reader failure instead of succeeding.
    out_pipe = FakePipe([b"stdout-payload"], block_until=stderr_drained)
    err_pipe = FakePipe([b"stderr-payload"])
    original_read = err_pipe.read

    def read_and_signal(size: int = -1) -> bytes:
        data = original_read(size)
        if data == b"":
            stderr_drained.set()
        return data

    err_pipe.read = read_and_signal  # type: ignore[method-assign]

    factory, _, _, _ = _launch_setup(stdout_pipe=out_pipe, stderr_pipe=err_pipe)
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, timeout_seconds=30.0)

    assert stderr_drained.is_set()
    assert not out_pipe.read_sizes or out_pipe.eof_reached
    assert result.stdout == b"stdout-payload"
    assert result.stderr == b"stderr-payload"


def test_launch_never_wraps_argv_or_merges_environment() -> None:
    factory, _, _, _ = _launch_setup(b"", b"")
    executor = _executor(factory, monotonic=_safety_clock())
    _run(executor, timeout_seconds=30.0)

    args, kwargs = factory.calls[0]
    assert args[0][0] == ARGV[0]
    assert args[0] == ARGV
    for forbidden in ("text", "encoding", "errors", "check", "capture_output"):
        assert forbidden not in kwargs
    assert kwargs["shell"] is False
    lowered = " ".join(str(part) for part in args[0]).lower()
    assert "cmd.exe" not in lowered
    assert "comspec" not in lowered
    assert set(kwargs["env"]) == set(ENV)
    assert all(key in ENV for key in kwargs["env"])



# ---------------------------------------------------------------------------
# Combined output limit
# ---------------------------------------------------------------------------


def test_output_below_limit_succeeds() -> None:
    factory, _, _, _ = _launch_setup(b"1234", b"5678")
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, timeout_seconds=30.0, max_output_bytes=16)
    assert len(result.stdout) + len(result.stderr) <= 16
    assert result.stdout == b"1234"
    assert result.stderr == b"5678"


def test_output_exactly_at_limit_succeeds() -> None:
    factory, process, out, err = _launch_setup(b"1234", b"5678")
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, timeout_seconds=30.0, max_output_bytes=8)
    assert type(result) is probes_module().SubprocessResult
    assert len(result.stdout) + len(result.stderr) == 8
    assert result.stdout == b"1234"
    assert result.stderr == b"5678"
    assert process.terminate_calls == 0
    assert out.close_calls >= 1 and err.close_calls >= 1


def test_stdout_alone_exceeding_limit_fails_without_partial_output() -> None:
    factory, process, out, err = _launch_setup(b"x" * 32, b"")
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeOutputLimitExceeded) as excinfo:
        _run(executor, timeout_seconds=30.0, max_output_bytes=8)
    assert str(excinfo.value) == "probe output limit exceeded"
    assert "x" * 8 not in str(excinfo.value)
    assert process.terminate_calls >= 1
    assert out.close_calls >= 1 and err.close_calls >= 1


def test_stderr_alone_exceeding_limit_fails() -> None:
    factory, process, _, err = _launch_setup(b"", b"y" * 32)
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeOutputLimitExceeded) as excinfo:
        _run(executor, timeout_seconds=30.0, max_output_bytes=8)
    assert str(excinfo.value) == "probe output limit exceeded"
    assert "y" * 8 not in str(excinfo.value)
    assert process.terminate_calls >= 1
    assert err.close_calls >= 1


def test_combined_output_exceeding_limit_fails_when_neither_stream_alone_does() -> None:
    factory, process, _, _ = _launch_setup(b"a" * 60, b"b" * 60)
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeOutputLimitExceeded) as excinfo:
        _run(executor, timeout_seconds=30.0, max_output_bytes=100)
    assert str(excinfo.value) == "probe output limit exceeded"
    assert "a" * 60 not in str(excinfo.value)
    assert "b" * 60 not in str(excinfo.value)
    assert process.terminate_calls >= 1


def test_multiple_chunks_crossing_the_limit_trigger_breach() -> None:
    factory, process, _, _ = _launch_setup(
        (b"a" * 30, b"b" * 30, b"c" * 30),
        (b"d" * 30,),
    )
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeOutputLimitExceeded) as excinfo:
        _run(executor, timeout_seconds=30.0, max_output_bytes=50)
    assert str(excinfo.value) == "probe output limit exceeded"
    assert process.terminate_calls >= 1


def test_overshooting_chunk_is_rejected_whole_not_truncated_into_the_limit() -> None:
    # Retained so far: 40 bytes of a 100-byte limit. The next single chunk
    # (70 bytes) would overflow only partially; truncating it to fill the
    # limit exactly must NOT count as success — the whole chunk is rejected.
    factory, process, _, _ = _launch_setup((b"a" * 40, b"b" * 70), b"")
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeOutputLimitExceeded) as excinfo:
        _run(executor, timeout_seconds=30.0, max_output_bytes=100)
    assert str(excinfo.value) == "probe output limit exceeded"
    assert "b" * 70 not in str(excinfo.value)
    assert process.terminate_calls >= 1


def test_output_limit_failure_discards_all_partial_output() -> None:
    factory, process, _, _ = _launch_setup(
        b"unique-prefix-stdout",
        b"unique-suffix-stderr",
    )
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeOutputLimitExceeded) as excinfo:
        _run(executor, timeout_seconds=30.0, max_output_bytes=4)
    message = str(excinfo.value)
    assert message == "probe output limit exceeded"
    assert "unique-prefix" not in message
    assert "unique-suffix" not in message


# ---------------------------------------------------------------------------
# Memory bound observables
# ---------------------------------------------------------------------------


def test_readers_request_at_most_chunk_bytes_per_read() -> None:
    stdout = b"S" * 10_000
    stderr = b"E" * 5_000
    factory, _, out, err = _launch_setup(stdout, stderr)
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, timeout_seconds=30.0, max_output_bytes=64 * 1024)

    for pipe in (out, err):
        assert pipe.read_sizes, "pipe was never drained"
        for size in pipe.read_sizes:
            assert isinstance(size, int)
            assert 1 <= size <= READ_CHUNK_BYTES, size
    assert result.stdout == stdout
    assert result.stderr == stderr
    assert len(result.stdout) + len(result.stderr) <= 64 * 1024


def test_executor_source_never_uses_communicate() -> None:
    module = probes_module()
    tree = ast.parse(inspect.getsource(module))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = getattr(func, "attr", None)
            if name is None:
                name = getattr(func, "id", None)
            assert name != "communicate", "communicate() buffering is forbidden"



# ---------------------------------------------------------------------------
# Reader failure
# ---------------------------------------------------------------------------


def _reader_failure_setup(failing: str) -> tuple[RecordingFactory, FakeProcess, FakePipe, FakePipe]:
    failure = OSError("PRIVATE_READER_FAILURE_DETAIL")
    if failing == "stdout":
        out = FakePipe([b"partial-stdout-prefix"], fail_with=failure)
        err = FakePipe([b"stderr-data"])
    else:
        out = FakePipe([b"stdout-data"])
        err = FakePipe([b"partial-stderr-prefix"], fail_with=failure)
    process = FakeProcess(out, err, running=True, terminate_stops=True)
    return RecordingFactory(process), process, out, err


@pytest.mark.parametrize("failing", ("stdout", "stderr"))
def test_reader_failure_raises_exact_sanitized_execution_error(failing: str) -> None:
    factory, process, out, err = _reader_failure_setup(failing)
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        _run(executor, timeout_seconds=30.0)

    message = str(excinfo.value)
    assert message == "subprocess output capture failed"
    assert "PRIVATE_READER_FAILURE_DETAIL" not in message
    assert "OSError" not in message
    assert "Traceback" not in message
    assert "partial-stdout-prefix" not in message
    assert "partial-stderr-prefix" not in message
    assert process.terminate_calls >= 1
    assert out.close_calls >= 1 and err.close_calls >= 1


@pytest.mark.parametrize("failing", ("stdout", "stderr"))
def test_reader_failure_joins_both_readers_and_discards_output(failing: str) -> None:
    factory, process, out, err = _reader_failure_setup(failing)
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        _run(executor, timeout_seconds=30.0)

    assert str(excinfo.value) == "subprocess output capture failed"
    failed_pipe = out if failing == "stdout" else err
    assert failed_pipe.read_threads, "the failing pipe must have a reader thread"
    observed = set(out.read_threads) | set(err.read_threads)
    assert all(not thread.is_alive() for thread in observed)
    assert set(out.read_threads).isdisjoint(set(err.read_threads))
    assert out.close_calls >= 1 and err.close_calls >= 1
    assert process.wait_calls, "final wait must occur after reader failure"


def test_reader_failure_cleanup_uses_terminate_grace_wait_without_kill() -> None:
    factory, process, _, _ = _reader_failure_setup("stderr")
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeExecutionError):
        _run(executor, timeout_seconds=30.0)

    assert process.terminate_calls == 1
    assert TERMINATE_GRACE_SECONDS in process.wait_calls
    assert process.kill_calls == 0
    assert len(process.wait_calls) >= 2



# ---------------------------------------------------------------------------
# Timeout monitoring and sanitized TimeoutExpired
# ---------------------------------------------------------------------------


def test_timeout_raises_new_sanitized_timeout_expired() -> None:
    factory, process, out, err = _launch_setup(
        (b"SECRET_PARTIAL_STDOUT",),
        (b"",),
        running=True,
    )
    clock = FakeClock([0.0, 10_000.0])
    executor = _executor(factory, monotonic=clock)
    with pytest.raises(subprocess.TimeoutExpired) as excinfo:
        _run(executor, timeout_seconds=1.0)

    error = excinfo.value
    assert type(error) is subprocess.TimeoutExpired
    assert error.cmd == "safe-probe"
    assert error.timeout == 1.0
    assert error.output is None
    assert error.stderr is None
    public = str(error) + repr(error)
    assert ARGV[0] not in public
    assert "sentinel-argv-value" not in public
    assert "SECRET_PARTIAL_STDOUT" not in public
    assert str(CWD) not in public
    assert clock.calls >= 2
    assert process.terminate_calls == 1
    assert TERMINATE_GRACE_SECONDS in process.wait_calls
    assert process.kill_calls == 0
    assert len(process.wait_calls) >= 2
    assert out.close_calls >= 1 and err.close_calls >= 1


def test_timeout_monitor_uses_injected_start_plus_deadline() -> None:
    factory, process, _, _ = _launch_setup(running=True)
    clock = FakeClock([5.0, 6.9, 7.0, 100.0])
    executor = _executor(factory, monotonic=clock)
    with pytest.raises(subprocess.TimeoutExpired) as excinfo:
        _run(executor, timeout_seconds=2.0)

    # start = 5.0, deadline = 7.0: the 6.9 sample must not expire, so the
    # monitor has to poll at least three times through the injected clock.
    assert clock.calls >= 3
    assert excinfo.value.timeout == 2.0
    assert excinfo.value.cmd == "safe-probe"


def test_timeout_kills_when_terminate_grace_wait_times_out() -> None:
    factory, process, _, _ = _launch_setup(running=True, terminate_stops=False)
    clock = FakeClock([0.0, 10_000.0])
    executor = _executor(factory, monotonic=clock)
    with pytest.raises(subprocess.TimeoutExpired):
        _run(executor, timeout_seconds=1.0)

    assert process.terminate_calls == 1
    assert process.wait_calls[0] == TERMINATE_GRACE_SECONDS
    assert process.kill_calls == 1
    assert len(process.wait_calls) >= 2


def test_timeout_joins_both_readers_before_raising() -> None:
    factory, _, out, err = _launch_setup((b"chunk",), (b"chunk",), running=True)
    clock = FakeClock([0.0, 10_000.0])
    executor = _executor(factory, monotonic=clock)
    with pytest.raises(subprocess.TimeoutExpired):
        _run(executor, timeout_seconds=1.0)

    assert out.read_threads and err.read_threads
    assert all(not thread.is_alive() for thread in out.read_threads)
    assert all(not thread.is_alive() for thread in err.read_threads)
    assert out.close_calls >= 1 and err.close_calls >= 1


# ---------------------------------------------------------------------------
# Termination and cleanup invariants
# ---------------------------------------------------------------------------


def test_output_limit_cleanup_terminate_grace_wait_join_close() -> None:
    factory, process, out, err = _launch_setup(b"z" * 64, b"")
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeOutputLimitExceeded):
        _run(executor, timeout_seconds=30.0, max_output_bytes=8)

    assert process.terminate_calls == 1
    assert process.wait_calls[0] == TERMINATE_GRACE_SECONDS
    assert process.kill_calls == 0
    assert len(process.wait_calls) >= 2
    assert out.close_calls >= 1 and err.close_calls >= 1


def test_normal_completion_waits_without_terminate_or_kill() -> None:
    factory, process, out, err = _launch_setup(b"ok", b"fine")
    executor = _executor(factory, monotonic=_safety_clock())
    result = _run(executor, timeout_seconds=30.0)

    assert type(result) is probes_module().SubprocessResult
    assert len(process.wait_calls) >= 1
    assert process.terminate_calls == 0
    assert process.kill_calls == 0
    assert out.close_calls >= 1 and err.close_calls >= 1



# ---------------------------------------------------------------------------
# Cleanup failure handling
# ---------------------------------------------------------------------------


def test_cleanup_failure_preserves_primary_output_limit_error() -> None:
    out = FakePipe([b"z" * 64])
    err = FakePipe(b"", close_error=RuntimeError("PRIVATE_CLEANUP_FAILURE"))
    factory, process, _, _ = _launch_setup(stdout_pipe=out, stderr_pipe=err)
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeOutputLimitExceeded) as excinfo:
        _run(executor, timeout_seconds=30.0, max_output_bytes=8)

    message = str(excinfo.value)
    assert message == "probe output limit exceeded"
    assert "PRIVATE_CLEANUP_FAILURE" not in message


def test_cleanup_failure_preserves_primary_reader_failure() -> None:
    out = FakePipe([b"stdout-data"], close_error=RuntimeError("PRIVATE_CLEANUP_FAILURE"))
    err = FakePipe(fail_with=OSError("PRIVATE_READER_FAILURE_DETAIL"))
    factory, process, _, _ = _launch_setup(stdout_pipe=out, stderr_pipe=err)
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        _run(executor, timeout_seconds=30.0)

    message = str(excinfo.value)
    assert message == "subprocess output capture failed"
    assert "PRIVATE_CLEANUP_FAILURE" not in message


def test_cleanup_failure_preserves_primary_timeout() -> None:
    out = FakePipe(b"", close_error=RuntimeError("PRIVATE_CLEANUP_FAILURE"))
    err = FakePipe(b"")
    factory, process, _, _ = _launch_setup(stdout_pipe=out, stderr_pipe=err, running=True)
    clock = FakeClock([0.0, 10_000.0])
    executor = _executor(factory, monotonic=clock)
    with pytest.raises(subprocess.TimeoutExpired) as excinfo:
        _run(executor, timeout_seconds=1.0)

    public = str(excinfo.value) + repr(excinfo.value)
    assert "PRIVATE_CLEANUP_FAILURE" not in public
    assert excinfo.value.cmd == "safe-probe"


def test_cleanup_failure_on_normal_path_raises_execution_error() -> None:
    out = FakePipe([b"ok"])
    err = FakePipe([b"fine"], close_error=RuntimeError("PRIVATE_CLOSE_FAILURE"))
    factory, process, _, _ = _launch_setup(stdout_pipe=out, stderr_pipe=err)
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        _run(executor, timeout_seconds=30.0)

    message = str(excinfo.value)
    assert message == "subprocess cleanup failed"
    assert "PRIVATE_CLOSE_FAILURE" not in message
    assert process.terminate_calls == 0


# ---------------------------------------------------------------------------
# Pipes unavailable
# ---------------------------------------------------------------------------


def test_missing_stdout_pipe_raises_exact_error_after_cleanup() -> None:
    factory, process, _, err = _launch_setup(b"", b"data", stdout_available=False)
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        _run(executor, timeout_seconds=30.0)

    assert str(excinfo.value) == "subprocess executor pipes unavailable"
    assert len(factory.calls) == 1
    cleanup_calls = process.terminate_calls + len(process.wait_calls)
    assert cleanup_calls >= 1, "cleanup must be attempted for missing pipes"


def test_missing_stderr_pipe_raises_exact_error_after_cleanup() -> None:
    factory, process, out, _ = _launch_setup(b"data", b"", stderr_available=False)
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        _run(executor, timeout_seconds=30.0)

    assert str(excinfo.value) == "subprocess executor pipes unavailable"
    assert len(factory.calls) == 1
    cleanup_calls = process.terminate_calls + len(process.wait_calls)
    assert cleanup_calls >= 1, "cleanup must be attempted for missing pipes"


def test_both_pipes_unavailable_raises_exact_error() -> None:
    factory, process, _, _ = _launch_setup(
        stdout_available=False,
        stderr_available=False,
    )
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        _run(executor, timeout_seconds=30.0)

    assert str(excinfo.value) == "subprocess executor pipes unavailable"
    assert len(factory.calls) == 1


# ---------------------------------------------------------------------------
# Factory exceptions propagate unchanged for Phase-C classification
# ---------------------------------------------------------------------------


def test_file_not_found_propagates_as_same_type() -> None:
    factory = RecordingFactory(error=FileNotFoundError())
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(FileNotFoundError) as excinfo:
        _run(executor, timeout_seconds=30.0)
    assert type(excinfo.value) is FileNotFoundError


def test_permission_error_propagates_as_same_type() -> None:
    factory = RecordingFactory(error=PermissionError())
    executor = _executor(factory, monotonic=_safety_clock())
    with pytest.raises(PermissionError) as excinfo:
        _run(executor, timeout_seconds=30.0)
    assert type(excinfo.value) is PermissionError



# ---------------------------------------------------------------------------
# No BaseException catching
# ---------------------------------------------------------------------------

_FORBIDDEN_HANDLER_NAMES = ("BaseException", "KeyboardInterrupt", "SystemExit")


def _production_source_tree() -> ast.Module:
    module = probes_module()
    return ast.parse(inspect.getsource(module))


def test_source_handlers_never_catch_base_exception() -> None:
    tree = _production_source_tree()
    handlers = [
        node for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler)
    ]
    assert handlers, "executor must contain exception handling"
    saw_exception_handler = False
    for handler in handlers:
        assert handler.type is not None, "bare except clauses catch BaseException"
        rendered = ast.unparse(handler.type)
        terminal = rendered.split(".")[-1]
        assert terminal not in _FORBIDDEN_HANDLER_NAMES, rendered
        if terminal == "Exception":
            saw_exception_handler = True
    # Readers must catch Exception (not BaseException) to signal failures.
    assert saw_exception_handler


@pytest.mark.parametrize("error_type", (KeyboardInterrupt, SystemExit))
def test_executor_does_not_translate_base_exceptions(
    error_type: type[BaseException],
) -> None:
    factory, _, _, _ = _launch_setup(running=True)
    clock = FakeClock(
        [0.0],
        raise_on_call=1,
        raise_error=error_type(),
    )
    executor = _executor(factory, monotonic=clock)
    with pytest.raises(error_type):
        _run(executor, timeout_seconds=1.0)


# ---------------------------------------------------------------------------
# Event precedence in the same monitoring iteration
# ---------------------------------------------------------------------------


def test_output_limit_wins_over_reader_failure() -> None:
    out = FakePipe([b"q" * 64])
    err = FakePipe(fail_with=OSError("PRIVATE_READER_FAILURE_DETAIL"))
    factory, process, _, _ = _launch_setup(stdout_pipe=out, stderr_pipe=err)
    gate = _readers_drained((out, err))
    clock = _safety_clock(gate_condition=gate)
    executor = _executor(factory, monotonic=clock)
    with pytest.raises(probes_module().ProbeOutputLimitExceeded) as excinfo:
        _run(executor, timeout_seconds=1.0, max_output_bytes=8)

    assert not clock.gate_timed_out, "reader threads must terminate after terminal conditions"
    assert str(excinfo.value) == "probe output limit exceeded"
    assert "PRIVATE_READER_FAILURE_DETAIL" not in str(excinfo.value)
    assert process.terminate_calls >= 1


def test_reader_failure_wins_over_timeout() -> None:
    out = FakePipe([b"stdout-data"])
    err = FakePipe(fail_with=OSError("PRIVATE_READER_FAILURE_DETAIL"))
    factory, process, _, _ = _launch_setup(stdout_pipe=out, stderr_pipe=err)
    gate = _readers_drained((out, err))
    # start = 0.0; first deadline check (call 2) is gated until both readers
    # have signalled and exited; from call 3 the deadline (0 + 1.0) is long
    # past, so failure and timeout both hold in the deciding iteration.
    clock = FakeClock(
        [0.0, 0.0, 10_000.0],
        gate_on_call=2,
        gate_condition=gate,
    )
    executor = _executor(factory, monotonic=clock)
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        _run(executor, timeout_seconds=1.0)

    assert not clock.gate_timed_out, "reader threads must terminate after terminal conditions"
    assert str(excinfo.value) == "subprocess output capture failed"
    assert process.terminate_calls >= 1


def test_timeout_wins_over_normal_completion() -> None:
    factory, process, _, _ = _launch_setup(b"done", b"already")
    clock = FakeClock([0.0, 10_000.0])
    executor = _executor(factory, monotonic=clock)
    with pytest.raises(subprocess.TimeoutExpired) as excinfo:
        _run(executor, timeout_seconds=1.0)

    assert type(excinfo.value) is subprocess.TimeoutExpired
    assert excinfo.value.cmd == "safe-probe"


# ===========================================================================
# Phase C, Part A: SafeProbeRunner public contract (RED)
#
# ``SafeProbeRunner`` is absent from the Phase-B production module, so every
# item in this section resolves it lazily inside test execution and must
# fail with ``AttributeError`` until Phase C Step 2 implements it.
# ===========================================================================

QUALIFICATION_MODULE = "orchestrator.operational.contracts.qualification"
PROVIDERS_MODULE = "orchestrator.operational.contracts.providers"
PROBE_ENVIRONMENT_MODULE = "orchestrator.operational.probe_environment"

# Phase C extends the closed Phase-B surface with exactly SafeProbeRunner.
EXPECTED_ALL_PHASE_C = EXPECTED_ALL + ("SafeProbeRunner",)

_LOCK_TYPE = type(threading.Lock())
_RLOCK_TYPE = type(threading.RLock())

# Filesystem-touching Path methods the runner must never invoke while it
# validates providers and builds argv.
_FORBIDDEN_PATH_METHODS = (
    "resolve",
    "exists",
    "is_file",
    "is_dir",
    "is_symlink",
    "stat",
    "lstat",
)

_FIXED_INSTANT = datetime(2026, 9, 24, 12, 0, 0, tzinfo=timezone.utc)
_WORKER_ID = UUID("00000000-0000-0000-0000-00000000c701")
_PROVIDER_REFERENCE = "sha256:" + "c" * 64

# None of these paths exists; construction and validation must never query
# the filesystem.
EXECUTABLE_PROVIDER_PATH = Path("C:\\Orchestrator\\bin\\probe.exe")
CMD_PROVIDER_PATH = Path("C:\\Orchestrator\\bin\\wrapper.cmd")

# Sentinel subprocess environment values; exact-dict assertions prove the
# runner never merges or reads the process-global environment.
CANONICAL_ENV_VALUES = {
    "PATH": "C:\\probe\\bin",
    "SYSTEMROOT": "C:\\Windows",
}

PRESENCE_PROBE_IDS = (
    "runtime.python.presence",
    "vcs.git.presence",
    "shell.powershell.presence",
    "runtime.node.presence",
    "runtime.npm.presence",
    "editor.vscode.presence",
    "container.docker.presence",
)

VERSION_PROBE_IDS = (
    "runtime.python.version",
    "vcs.git.version",
    "shell.powershell.version",
    "runtime.node.version",
    "runtime.npm.version",
    "editor.vscode.version",
    "container.docker.cli_version",
)

# (probe_id, capability_id, ProbeType member name). Every row is
# SAFE_READ_ONLY with command_id == probe_id, timeout_seconds == 5,
# max_output_bytes == 4096, working_directory_policy == "NO_WORKDIR" and
# environment_policy == "SANITIZED_MINIMAL".
ALLOWLIST_SHAPE = (
    ("runtime.python.presence", "runtime.python", "PRESENCE"),
    ("runtime.python.version", "runtime.python", "VERSION"),
    ("runtime.python.runtime_smoke", "runtime.python", "READ_ONLY_OPERATION"),
    ("vcs.git.presence", "vcs.git", "PRESENCE"),
    ("vcs.git.version", "vcs.git", "VERSION"),
    ("shell.powershell.presence", "shell.powershell", "PRESENCE"),
    ("shell.powershell.version", "shell.powershell", "VERSION"),
    ("runtime.node.presence", "runtime.node", "PRESENCE"),
    ("runtime.node.version", "runtime.node", "VERSION"),
    ("runtime.npm.presence", "runtime.npm", "PRESENCE"),
    ("runtime.npm.version", "runtime.npm", "VERSION"),
    ("editor.vscode.presence", "editor.vscode", "PRESENCE"),
    ("editor.vscode.version", "editor.vscode", "VERSION"),
    ("container.docker.presence", "container.docker", "PRESENCE"),
    ("container.docker.cli_version", "container.docker", "VERSION"),
)

# Probes owned by other tasks; they must never appear in the runner's
# private allowlist.
INTERNAL_PROBE_IDS = frozenset(
    {
        "storage.local.self_cleaning_write",
        "storage.local.resource_check",
        "os.windows.local_observation",
    },
)


def _qualification_module() -> Any:
    return importlib.import_module(QUALIFICATION_MODULE)


def _providers_module() -> Any:
    return importlib.import_module(PROVIDERS_MODULE)


def _probe_environment_module() -> Any:
    return importlib.import_module(PROBE_ENVIRONMENT_MODULE)


def _runner_type() -> type:
    """Resolve the Phase-C symbol lazily; RED raises AttributeError here."""
    return getattr(probes_module(), "SafeProbeRunner")


def _config_error_type() -> type[Exception]:
    return _probe_environment_module().ProbeConfigurationError


def _entry(name: str, value: str) -> Any:
    return _probe_environment_module().EnvironmentEntry(name=name, value=value)


def _provider(path: Path, kind: str) -> Any:
    provider_kinds = _providers_module().ProviderKind
    provider_kind = (
        provider_kinds.EXECUTABLE
        if kind == "executable"
        else provider_kinds.CMD_WRAPPER
    )
    return _providers_module().ProviderHandle(
        worker_id=_WORKER_ID,
        provider_reference=_PROVIDER_REFERENCE,
        executable_path=path,
        provider_kind=provider_kind,
    )



def _definition(
    probe_id: str,
    capability_id: str,
    probe_type: Any,
    **overrides: Any,
) -> Any:
    """Build a complete nine-field ProbeDefinition from the spec table."""
    fields: dict[str, Any] = {
        "probe_id": probe_id,
        "capability_id": capability_id,
        "probe_type": probe_type,
        "safety_class": _qualification_module().ProbeSafetyClass.SAFE_READ_ONLY,
        "command_id": probe_id,
        "timeout_seconds": 5,
        "max_output_bytes": 4096,
        "working_directory_policy": "NO_WORKDIR",
        "environment_policy": "SANITIZED_MINIMAL",
    }
    fields.update(overrides)
    return _qualification_module().ProbeDefinition(**fields)


def _expected_allowlist() -> dict[str, Any]:
    """The exact fifteen SafeProbeRunner-owned definitions from the spec."""
    qualification = _qualification_module()
    return {
        probe_id: _definition(
            probe_id,
            capability_id,
            getattr(qualification.ProbeType, type_name),
        )
        for probe_id, capability_id, type_name in ALLOWLIST_SHAPE
    }


def _self_cleaning_definition() -> Any:
    qualification = _qualification_module()
    return _definition(
        "storage.local.self_cleaning_write",
        "storage.local",
        qualification.ProbeType.EPHEMERAL_SELF_CLEANING_PROBE,
        safety_class=qualification.ProbeSafetyClass.SANDBOXED_LOCAL_MUTATION,
        working_directory_policy="EPHEMERAL_TEMP",
    )


def _resource_check_definition() -> Any:
    qualification = _qualification_module()
    return _definition(
        "storage.local.resource_check",
        "storage.local",
        qualification.ProbeType.RESOURCE_CHECK,
        command_id=None,
        working_directory_policy="NOT_APPLICABLE",
        environment_policy="NOT_APPLICABLE",
    )


def _local_observation_definition() -> Any:
    qualification = _qualification_module()
    return _definition(
        "os.windows.local_observation",
        "os.windows",
        qualification.ProbeType.READ_ONLY_OPERATION,
        safety_class=qualification.ProbeSafetyClass.LOCAL_OBSERVATION,
        command_id=None,
        working_directory_policy="NOT_APPLICABLE",
        environment_policy="NOT_APPLICABLE",
    )


def _canonical_environment(*names: str) -> tuple[Any, ...]:
    """Entries for allowlisted names, already in canonical allowlist order."""
    allowlist = _probe_environment_module().WINDOWS_PROBE_ENVIRONMENT
    for name in names:
        assert name in allowlist, name
    return tuple(
        _entry(name, CANONICAL_ENV_VALUES.get(name, f"sentinel-{name}"))
        for name in names
    )


class _TupleSubclass(tuple):
    """Container that is tuple-like but not exactly tuple."""


class _DuckEnvironmentEntry:
    """Object exposing EnvironmentEntry attributes without its exact type."""

    def __init__(self, name: str = "PATH", value: str = "sentinel") -> None:
        self.name = name
        self.value = value


class _CountingClock:
    """Injected runner clock recording every consumption.

    Returns the configured instants in order (repeating the last one) so
    tests can pin started_at/completed_at or simulate a backward clock.
    """

    def __init__(self, values: Sequence[datetime] | None = None) -> None:
        self._values: list[datetime] = list(values) if values else []
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        if len(self._values) > 1:
            return self._values.pop(0)
        if self._values:
            return self._values[0]
        return _FIXED_INSTANT


class _CountingUUIDFactory:
    """Injected UUID factory recording every consumption."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> UUID:
        self.calls += 1
        return UUID(int=self.calls)


class _RecordingExecutor:
    """SubprocessExecutor double recording the exact keyword invocation.

    Optionally returns ``result`` or raises ``error`` on every call so
    Phase-C classification tests can drive the runner deterministically.
    """

    def __init__(
        self,
        result: Any = None,
        error: BaseException | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.result_objects: list[Any] = []
        self._result = result
        self._error = error

    def run(
        self,
        *,
        argv: tuple[str, ...],
        cwd: Path | None,
        env: dict[str, str],
        timeout_seconds: float,
        max_output_bytes: int,
    ) -> Any:
        self.calls.append(
            {
                "argv": argv,
                "cwd": cwd,
                "env": env,
                "timeout_seconds": timeout_seconds,
                "max_output_bytes": max_output_bytes,
            },
        )
        if self._error is not None:
            raise self._error
        value = (
            probes_module().SubprocessResult(0, b"", b"")
            if self._result is None
            else self._result
        )
        self.result_objects.append(value)
        return value


def _make_runner(
    executor: Any = None,
    clock: Any = None,
    uuid_factory: Any = None,
) -> tuple[
    Any,
    _CountingClock,
    _CountingUUIDFactory,
    Any,
]:
    """Construct a runner with counting spies; RED fails in _runner_type()."""
    clock = _CountingClock() if clock is None else clock
    uuid_factory = _CountingUUIDFactory() if uuid_factory is None else uuid_factory
    executor = _RecordingExecutor() if executor is None else executor
    runner = _runner_type()(
        executor=executor,
        clock=clock,
        uuid_factory=uuid_factory,
    )
    return runner, clock, uuid_factory, executor


def _assert_no_consumption(
    clock: _CountingClock,
    uuid_factory: _CountingUUIDFactory,
    executor: _RecordingExecutor,
) -> None:
    """A configuration failure must consume zero clocks, UUIDs, executions."""
    assert clock.calls == 0, "configuration failure consumed the clock"
    assert uuid_factory.calls == 0, "configuration failure consumed the UUID factory"
    assert executor.calls == [], "configuration failure reached the executor"



# ---------------------------------------------------------------------------
# Phase-C public surface and exact SafeProbeRunner API
# ---------------------------------------------------------------------------


def test_module_exports_exact_phase_c_public_surface() -> None:
    module = probes_module()
    runner_type = _runner_type()  # RED: SafeProbeRunner is absent
    assert tuple(module.__all__) == EXPECTED_ALL_PHASE_C
    for name in EXPECTED_ALL_PHASE_C:
        assert hasattr(module, name), name
    assert getattr(module, "SafeProbeRunner") is runner_type


def test_runner_constructor_exact_signature_without_defaults() -> None:
    runner_type = _runner_type()
    signature = inspect.signature(runner_type.__init__)
    parameters = tuple(signature.parameters.items())
    assert tuple(name for name, _ in parameters) == (
        "self",
        "executor",
        "clock",
        "uuid_factory",
    )
    for name, parameter in parameters:
        assert parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD, name
        if name != "self":
            assert parameter.default is inspect.Parameter.empty, name
    assert not any(
        parameter.kind
        in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        for _, parameter in parameters
    )


def test_runner_constructor_exact_dependency_type_hints() -> None:
    runner_type = _runner_type()
    hints = get_type_hints(runner_type.__init__)
    assert hints["executor"] is probes_module().SubprocessExecutor
    assert get_origin(hints["clock"]) is Callable
    assert list(get_args(hints["clock"])[0]) == []
    assert get_args(hints["clock"])[1:] == (datetime,)
    assert get_origin(hints["uuid_factory"]) is Callable
    assert list(get_args(hints["uuid_factory"])[0]) == []
    assert get_args(hints["uuid_factory"])[1:] == (UUID,)


def test_runner_run_exact_signature_and_type_hints() -> None:
    runner_type = _runner_type()
    signature = inspect.signature(runner_type.run)
    parameters = tuple(signature.parameters.items())
    assert tuple(name for name, _ in parameters) == (
        "self",
        "definition",
        "provider",
        "environment",
    )
    for name, parameter in parameters:
        assert parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD, name
        assert parameter.default is inspect.Parameter.empty, name
    hints = get_type_hints(runner_type.run)
    qualification = _qualification_module()
    assert hints["definition"] is qualification.ProbeDefinition
    assert hints["provider"] is _providers_module().ProviderHandle
    assert hints["environment"] == tuple[
        _probe_environment_module().EnvironmentEntry,
        ...,
    ]
    assert hints["return"] is qualification.ProbeResult



# ---------------------------------------------------------------------------
# Per-instance private threading.Lock
# ---------------------------------------------------------------------------


def _runner_locks(runner: Any) -> list[tuple[str, Any]]:
    """Every lock-typed attribute owned by the instance, slots or class.

    The authoritative sources fix ownership, count and type of the lock but
    not its name, so the scan looks for lock-typed values only.
    """
    found: list[tuple[str, Any]] = []
    instance_dict = getattr(runner, "__dict__", None)
    if isinstance(instance_dict, dict):
        for name, value in instance_dict.items():
            if type(value) is _LOCK_TYPE:
                found.append((f"instance.{name}", value))
    slots = getattr(type(runner), "__slots__", ())
    if isinstance(slots, str):
        slots = (slots,)
    for name in slots:
        if hasattr(runner, name):
            value = getattr(runner, name)
            if type(value) is _LOCK_TYPE:
                found.append((f"slots.{name}", value))
    for name, value in vars(type(runner)).items():
        if type(value) is _LOCK_TYPE:
            found.append((f"class.{name}", value))
    return found


def test_runner_owns_exactly_one_private_threading_lock() -> None:
    runner, _, _, _ = _make_runner()
    locks = _runner_locks(runner)
    assert len(locks) == 1, f"observed locks: {[label for label, _ in locks]}"
    label, lock = locks[0]
    attribute_name = label.split(".", 1)[1]
    assert attribute_name.startswith("_"), "the runner lock must be private"
    assert type(lock) is _LOCK_TYPE
    assert type(lock) is not _RLOCK_TYPE, "the runner lock must not be an RLock"


def test_runner_lock_is_not_injectable() -> None:
    runner_type = _runner_type()
    with pytest.raises(TypeError):
        runner_type(
            executor=_RecordingExecutor(),
            clock=_CountingClock(),
            uuid_factory=_CountingUUIDFactory(),
            lock=threading.Lock(),
        )


def test_two_runner_instances_own_distinct_locks() -> None:
    first, _, _, _ = _make_runner()
    second, _, _, _ = _make_runner()
    first_locks = _runner_locks(first)
    second_locks = _runner_locks(second)
    assert len(first_locks) == 1, f"observed locks: {[label for label, _ in first_locks]}"
    assert len(second_locks) == 1, (
        f"observed locks: {[label for label, _ in second_locks]}"
    )
    assert first_locks[0][1] is not second_locks[0][1]


def test_runner_lock_is_never_a_module_global() -> None:
    runner, _, _, _ = _make_runner()
    locks = _runner_locks(runner)
    assert len(locks) == 1, f"observed locks: {[label for label, _ in locks]}"
    lock = locks[0][1]
    module = probes_module()
    for name, value in vars(module).items():
        assert value is not lock, f"module attribute {name} aliases the instance lock"



# ---------------------------------------------------------------------------
# Complete private static allowlist (fifteen owned definitions)
# ---------------------------------------------------------------------------


def _extract_definition_collection(value: Any) -> tuple[Any, ...] | None:
    """Return the ProbeDefinition items of a candidate collection, if any."""
    definition_type = _qualification_module().ProbeDefinition
    items: tuple[Any, ...] | None = None
    if isinstance(value, (tuple, list, frozenset, set)) and value:
        items = tuple(value)
    elif isinstance(value, Mapping) and value:
        items = tuple(value.values())
    if items is None:
        return None
    if not all(isinstance(item, definition_type) for item in items):
        return None
    return items


def _private_definition_collections(
    module: Any,
    runner_type: Any,
) -> list[tuple[str, Any, tuple[Any, ...]]]:
    """Private static module/class attributes holding definition collections."""
    found: list[tuple[str, Any, tuple[Any, ...]]] = []
    for owner_label, owner in (("module", module), ("class", runner_type)):
        for name, value in vars(owner).items():
            if not name.startswith("_"):
                continue
            definitions = _extract_definition_collection(value)
            if definitions is not None:
                found.append((f"{owner_label}.{name}", value, definitions))
    return found


def test_allowlist_is_one_private_static_immutable_complete_collection() -> None:
    module = probes_module()
    runner_type = _runner_type()
    found = _private_definition_collections(module, runner_type)
    assert len(found) == 1, (
        "expected exactly one private static definition allowlist, observed "
        + repr([name for name, _, _ in found])
    )
    label, container, definitions = found[0]
    assert (
        type(container) is tuple
        or type(container) is frozenset
        or type(container) is MappingProxyType
    ), f"allowlist {label} must be immutable, observed {type(container).__name__}"

    actual_ids = {item.probe_id for item in definitions}
    assert not (actual_ids & INTERNAL_PROBE_IDS), (
        "Task 18/internal probes must not be owned by SafeProbeRunner: "
        + repr(sorted(actual_ids & INTERNAL_PROBE_IDS))
    )
    assert len(definitions) == len(ALLOWLIST_SHAPE)
    assert actual_ids == {shape[0] for shape in ALLOWLIST_SHAPE}

    expected = _expected_allowlist()
    by_id = {item.probe_id: item for item in definitions}
    for probe_id, expected_definition in expected.items():
        assert by_id[probe_id] == expected_definition, probe_id



# ---------------------------------------------------------------------------
# Ordered structural validation with zero side effects
# ---------------------------------------------------------------------------

CONFIG_FAILURE_CASE_KEYS = (
    "env-container-list",
    "env-container-subclass",
    "env-entry-duck",
    "env-entry-subclass",
    "not-owned-self-cleaning",
    "not-owned-resource-check",
    "not-owned-local-observation",
    "not-owned-unknown-probe",
    "command-id-missing",
    "command-id-unknown",
    "command-id-mismatch",
    "definition-mismatch-timeout",
    "definition-mismatch-output-limit",
    "subprocess-env-not-allowed",
    "subprocess-env-not-canonical",
    "subprocess-env-duplicate",
    "subprocess-env-out-of-order",
    "smoke-with-cmd-wrapper",
)


def _config_failure_case(key: str) -> tuple[Any, Any, Any, str]:
    """One configuration failure: (environment, definition, provider, message)."""
    expected = _expected_allowlist()
    presence = expected["runtime.python.presence"]
    version = expected["runtime.python.version"]
    smoke = expected["runtime.python.runtime_smoke"]
    qualification = _qualification_module()
    entry_type = _probe_environment_module().EnvironmentEntry
    exe_provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    cmd_provider = _provider(CMD_PROVIDER_PATH, "cmd")
    canonical_env = _canonical_environment("PATH", "SYSTEMROOT")

    if key == "env-container-list":
        return (
            [_entry("PATH", "v")],
            presence,
            exe_provider,
            "probe environment must be tuple",
        )
    if key == "env-container-subclass":
        return (
            _TupleSubclass((_entry("PATH", "v"),)),
            presence,
            exe_provider,
            "probe environment must be tuple",
        )
    if key == "env-entry-duck":
        return (
            (_DuckEnvironmentEntry(),),
            presence,
            exe_provider,
            "probe environment entry must be EnvironmentEntry",
        )
    if key == "env-entry-subclass":
        subclass = type("EntrySubclass", (entry_type,), {})
        entry = subclass(name="PATH", value="v")
        return (
            (entry,),
            presence,
            exe_provider,
            "probe environment entry must be EnvironmentEntry",
        )
    if key == "not-owned-self-cleaning":
        return (
            canonical_env,
            _self_cleaning_definition(),
            exe_provider,
            "probe is not owned by safe probe runner: "
            "storage.local.self_cleaning_write",
        )
    if key == "not-owned-resource-check":
        return (
            canonical_env,
            _resource_check_definition(),
            exe_provider,
            "probe is not owned by safe probe runner: storage.local.resource_check",
        )
    if key == "not-owned-local-observation":
        return (
            canonical_env,
            _local_observation_definition(),
            exe_provider,
            "probe is not owned by safe probe runner: os.windows.local_observation",
        )
    if key == "not-owned-unknown-probe":
        definition = _definition(
            "runtime.java.presence",
            "runtime.java",
            qualification.ProbeType.PRESENCE,
        )
        return (
            canonical_env,
            definition,
            exe_provider,
            "probe is not owned by safe probe runner: runtime.java.presence",
        )
    if key == "command-id-missing":
        definition = _definition(
            "runtime.python.presence",
            "runtime.python",
            qualification.ProbeType.PRESENCE,
            command_id=None,
        )
        return (
            canonical_env,
            definition,
            exe_provider,
            "safe probe runner command_id is required: runtime.python.presence",
        )
    if key == "command-id-unknown":
        definition = _definition(
            "runtime.python.presence",
            "runtime.python",
            qualification.ProbeType.PRESENCE,
            command_id="runtime.python.other",
        )
        return (
            canonical_env,
            definition,
            exe_provider,
            "unknown safe probe command_id: runtime.python.other",
        )
    if key == "command-id-mismatch":
        definition = _definition(
            "runtime.python.presence",
            "runtime.python",
            qualification.ProbeType.PRESENCE,
            command_id="runtime.python.version",
        )
        return (
            canonical_env,
            definition,
            exe_provider,
            "safe probe command_id mismatch: runtime.python.presence",
        )
    if key == "definition-mismatch-timeout":
        definition = _definition(
            "runtime.python.presence",
            "runtime.python",
            qualification.ProbeType.PRESENCE,
            timeout_seconds=7,
        )
        return (
            canonical_env,
            definition,
            exe_provider,
            "safe probe definition mismatch: runtime.python.presence",
        )
    if key == "definition-mismatch-output-limit":
        definition = _definition(
            "runtime.python.presence",
            "runtime.python",
            qualification.ProbeType.PRESENCE,
            max_output_bytes=8192,
        )
        return (
            canonical_env,
            definition,
            exe_provider,
            "safe probe definition mismatch: runtime.python.presence",
        )
    if key == "subprocess-env-not-allowed":
        return (
            (_entry("FOO", "x"),),
            version,
            exe_provider,
            "probe environment variable not allowed: FOO",
        )
    if key == "subprocess-env-not-canonical":
        return (
            (_entry("path", "x"),),
            version,
            exe_provider,
            "probe environment variable name is not canonical: path",
        )
    if key == "subprocess-env-duplicate":
        return (
            (_entry("PATH", "C:\\probe\\bin"), _entry("PATH", "other")),
            version,
            exe_provider,
            "duplicate probe environment variable: PATH",
        )
    if key == "subprocess-env-out-of-order":
        return (
            (
                _entry("SYSTEMROOT", "C:\\Windows"),
                _entry("PATH", "C:\\probe\\bin"),
            ),
            version,
            exe_provider,
            "probe environment variables are not in canonical order",
        )
    if key == "smoke-with-cmd-wrapper":
        return (
            canonical_env,
            smoke,
            cmd_provider,
            "safe probe command does not support CMD provider: "
            "runtime.python.runtime_smoke",
        )
    raise AssertionError(f"unknown configuration failure case: {key}")


@pytest.mark.parametrize("case_key", CONFIG_FAILURE_CASE_KEYS)
def test_configuration_failures_raise_exact_messages_without_side_effects(
    case_key: str,
) -> None:
    environment, definition, provider, expected_message = _config_failure_case(
        case_key,
    )
    runner, clock, uuid_factory, executor = _make_runner()
    with pytest.raises(_config_error_type()) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == expected_message
    _assert_no_consumption(clock, uuid_factory, executor)



# ---------------------------------------------------------------------------
# Validation precedence between ordered stages
# ---------------------------------------------------------------------------


def test_environment_container_check_precedes_ownership() -> None:
    environment: Any = [_entry("PATH", "v")]
    definition = _self_cleaning_definition()
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    runner, clock, uuid_factory, executor = _make_runner()
    with pytest.raises(_config_error_type()) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == "probe environment must be tuple"
    _assert_no_consumption(clock, uuid_factory, executor)


def test_environment_entry_check_precedes_ownership() -> None:
    environment = (_DuckEnvironmentEntry(),)
    definition = _self_cleaning_definition()
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    runner, clock, uuid_factory, executor = _make_runner()
    with pytest.raises(_config_error_type()) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == "probe environment entry must be EnvironmentEntry"
    _assert_no_consumption(clock, uuid_factory, executor)


def test_ownership_precedes_command_id_requirement() -> None:
    environment = _canonical_environment("PATH")
    definition = _resource_check_definition()
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    runner, clock, uuid_factory, executor = _make_runner()
    with pytest.raises(_config_error_type()) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == (
        "probe is not owned by safe probe runner: storage.local.resource_check"
    )
    _assert_no_consumption(clock, uuid_factory, executor)


def test_ownership_precedes_provider_coherence() -> None:
    environment = _canonical_environment("PATH")
    definition = _self_cleaning_definition()
    provider = _provider(Path("C:\\Orchestrator\\bin\\mismatch.cmd"), "executable")
    runner, clock, uuid_factory, executor = _make_runner()
    with pytest.raises(_config_error_type()) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == (
        "probe is not owned by safe probe runner: storage.local.self_cleaning_write"
    )
    _assert_no_consumption(clock, uuid_factory, executor)


def test_definition_equality_precedes_provider_coherence() -> None:
    qualification = _qualification_module()
    environment = _canonical_environment("PATH")
    definition = _definition(
        "runtime.python.presence",
        "runtime.python",
        qualification.ProbeType.PRESENCE,
        timeout_seconds=7,
    )
    provider = _provider(Path("C:\\Orchestrator\\bin\\mismatch.cmd"), "executable")
    runner, clock, uuid_factory, executor = _make_runner()
    with pytest.raises(_config_error_type()) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == "safe probe definition mismatch: runtime.python.presence"
    _assert_no_consumption(clock, uuid_factory, executor)


def test_definition_equality_precedes_subprocess_environment() -> None:
    qualification = _qualification_module()
    environment = (_entry("FOO", "x"),)
    definition = _definition(
        "runtime.python.version",
        "runtime.python",
        qualification.ProbeType.VERSION,
        timeout_seconds=7,
    )
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    runner, clock, uuid_factory, executor = _make_runner()
    with pytest.raises(_config_error_type()) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == "safe probe definition mismatch: runtime.python.version"
    _assert_no_consumption(clock, uuid_factory, executor)


def test_provider_coherence_precedes_cmd_compatibility() -> None:
    environment = _canonical_environment("PATH")
    definition = _expected_allowlist()["runtime.python.runtime_smoke"]
    provider = _provider(Path("C:\\Orchestrator\\bin\\smoke.cmd"), "executable")
    runner, clock, uuid_factory, executor = _make_runner()
    with pytest.raises(_config_error_type()) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == "provider kind does not match executable extension"
    _assert_no_consumption(clock, uuid_factory, executor)


def test_cmd_compatibility_precedes_subprocess_environment() -> None:
    environment = (_entry("FOO", "x"),)
    definition = _expected_allowlist()["runtime.python.runtime_smoke"]
    provider = _provider(CMD_PROVIDER_PATH, "cmd")
    runner, clock, uuid_factory, executor = _make_runner()
    with pytest.raises(_config_error_type()) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == (
        "safe probe command does not support CMD provider: "
        "runtime.python.runtime_smoke"
    )
    _assert_no_consumption(clock, uuid_factory, executor)



# ---------------------------------------------------------------------------
# Provider kind and executable extension coherence (case-insensitive)
# ---------------------------------------------------------------------------

PROVIDER_MISMATCH_CASES = (
    ("C:\\Orchestrator\\bin\\probe.cmd", "executable", "executable-lower-cmd"),
    ("C:\\Orchestrator\\bin\\probe.CMD", "executable", "executable-upper-cmd"),
    ("C:\\Orchestrator\\bin\\probe.bat", "executable", "executable-lower-bat"),
    ("C:\\Orchestrator\\bin\\probe.BAT", "executable", "executable-upper-bat"),
    ("C:\\Orchestrator\\bin\\probe.exe", "cmd", "cmd-lower-exe"),
    ("C:\\Orchestrator\\bin\\probe.EXE", "cmd", "cmd-upper-exe"),
    ("C:\\Orchestrator\\bin\\probe.bat", "cmd", "cmd-bat"),
)

PROVIDER_MATCH_CASES = (
    ("C:\\Orchestrator\\bin\\probe.exe", "executable", "executable-exe"),
    ("C:\\Orchestrator\\bin\\probe.EXE", "executable", "executable-upper-exe"),
    ("C:\\Orchestrator\\bin\\probe.cmd", "cmd", "cmd-lower-cmd"),
    ("C:\\Orchestrator\\bin\\probe.CMD", "cmd", "cmd-upper-cmd"),
    ("C:\\Orchestrator\\bin\\probe.Cmd", "cmd", "cmd-mixed-cmd"),
)


@pytest.mark.parametrize(
    ("path_text", "kind"),
    [(path, kind) for path, kind, _ in PROVIDER_MISMATCH_CASES],
    ids=[case_id for _, _, case_id in PROVIDER_MISMATCH_CASES],
)
def test_provider_kind_extension_mismatch_fails_before_side_effects(
    path_text: str,
    kind: str,
) -> None:
    environment = _canonical_environment("PATH")
    definition = _expected_allowlist()["runtime.python.presence"]
    provider = _provider(Path(path_text), kind)
    runner, clock, uuid_factory, executor = _make_runner()
    with pytest.raises(_config_error_type()) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == "provider kind does not match executable extension"
    _assert_no_consumption(clock, uuid_factory, executor)


@pytest.mark.parametrize(
    ("path_text", "kind"),
    [(path, kind) for path, kind, _ in PROVIDER_MATCH_CASES],
    ids=[case_id for _, _, case_id in PROVIDER_MATCH_CASES],
)
def test_coherent_provider_presence_passes_without_subprocess(
    path_text: str,
    kind: str,
) -> None:
    environment = _canonical_environment("PATH")
    definition = _expected_allowlist()["runtime.python.presence"]
    provider = _provider(Path(path_text), kind)
    runner, clock, uuid_factory, executor = _make_runner()
    result = runner.run(definition, provider, environment)
    assert result.outcome is _qualification_module().ProbeOutcome.PASS
    assert result.failure_code is None
    assert executor.calls == []



# ---------------------------------------------------------------------------
# Presence and CMD-wrapper behavior
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("probe_id", PRESENCE_PROBE_IDS)
def test_presence_returns_pass_without_subprocess(probe_id: str) -> None:
    definition = _expected_allowlist()[probe_id]
    # Structural validation only: a non-allowlisted variable name proves the
    # runner never consumes subprocess environment values for presence.
    environment = (_entry("SENTINEL_VARIABLE", "sentinel-value"),)
    for path, kind in (
        (Path("C:\\Orchestrator\\bin\\probe.exe"), "executable"),
        (Path("C:\\Orchestrator\\bin\\probe.cmd"), "cmd"),
    ):
        runner, clock, uuid_factory, executor = _make_runner()
        provider = _provider(path, kind)
        result = runner.run(definition, provider, environment)
        assert type(result) is _qualification_module().ProbeResult
        assert result.outcome is _qualification_module().ProbeOutcome.PASS
        assert result.failure_code is None
        assert result.normalized_value == _PROVIDER_REFERENCE
        assert executor.calls == []
        digests = [evidence.output_digest for evidence in result.evidence]
        assert digests, "presence result must carry evidence without a digest"
        assert all(digest is None for digest in digests)


@pytest.mark.parametrize("probe_id", VERSION_PROBE_IDS)
def test_cmd_wrapper_version_is_unsupported_without_subprocess(
    probe_id: str,
) -> None:
    definition = _expected_allowlist()[probe_id]
    # Structural validation only: no subprocess environment is consumed.
    environment = (_entry("SENTINEL_VARIABLE", "sentinel-value"),)
    runner, clock, uuid_factory, executor = _make_runner()
    provider = _provider(CMD_PROVIDER_PATH, "cmd")
    result = runner.run(definition, provider, environment)
    qualification = _qualification_module()
    assert result.outcome is qualification.ProbeOutcome.UNSUPPORTED
    assert result.failure_code is qualification.ProbeFailureCode.VERSION_UNAVAILABLE
    assert executor.calls == [], "CMD version must never launch a subprocess"
    diagnostics = tuple(
        evidence.diagnostic_excerpt for evidence in result.evidence
    )
    assert diagnostics == ("provider wrapper version cannot be queried safely",)



# ---------------------------------------------------------------------------
# Exact subprocess argv for executable-backed probes
# ---------------------------------------------------------------------------

_ARGV_CASES = (
    (
        "runtime.python.version",
        "C:\\Orchestrator\\py\\python.exe",
        ("--version",),
    ),
    (
        "runtime.python.runtime_smoke",
        "C:\\Orchestrator\\py\\python.exe",
        (
            "-I",
            "-c",
            "import sys; print(sys.version_info.major); "
            "print('ORCHESTRATOR_PROBE_OK')",
        ),
    ),
    ("vcs.git.version", "C:\\Orchestrator\\git\\cmd\\git.exe", ("--version",)),
    (
        "shell.powershell.version",
        "C:\\Orchestrator\\pwsh\\pwsh.exe",
        (
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$PSVersionTable.PSVersion.ToString()",
        ),
    ),
    ("runtime.node.version", "C:\\Orchestrator\\node\\node.exe", ("--version",)),
    ("runtime.npm.version", "C:\\Orchestrator\\npm\\npm.exe", ("--version",)),
    ("editor.vscode.version", "C:\\Orchestrator\\vscode\\code.exe", ("--version",)),
    (
        "container.docker.cli_version",
        "C:\\Orchestrator\\docker\\docker.exe",
        ("--version",),
    ),
)


@pytest.mark.parametrize(
    ("probe_id", "path_text", "argv_tail"),
    _ARGV_CASES,
    ids=[case[0] for case in _ARGV_CASES],
)
def test_executable_backed_probes_receive_exact_argv(
    probe_id: str,
    path_text: str,
    argv_tail: tuple[str, ...],
) -> None:
    definition = _expected_allowlist()[probe_id]
    path = Path(path_text)
    assert str(path) == path_text, "Path must preserve the supplied text verbatim"
    environment = _canonical_environment("PATH", "SYSTEMROOT")
    runner, clock, uuid_factory, executor = _make_runner()
    provider = _provider(path, "executable")
    runner.run(definition, provider, environment)
    assert executor.calls == [
        {
            "argv": (path_text, *argv_tail),
            "cwd": None,
            "env": {"PATH": "C:\\probe\\bin", "SYSTEMROOT": "C:\\Windows"},
            "timeout_seconds": 5,
            "max_output_bytes": 4096,
        },
    ]



# ---------------------------------------------------------------------------
# Fresh subprocess environment and filesystem-free path handling
# ---------------------------------------------------------------------------


def _forbidden_path_method(name: str) -> Any:
    def _raise(*args: object, **kwargs: object) -> object:
        raise AssertionError(f"SafeProbeRunner must not call Path.{name}")

    return _raise


def test_subprocess_environment_dict_is_fresh_for_each_executor_call() -> None:
    definition = _expected_allowlist()["runtime.python.version"]
    environment = _canonical_environment("PATH", "SYSTEMROOT")
    runner, clock, uuid_factory, executor = _make_runner()
    provider = _provider(Path("C:\\Orchestrator\\py\\python.exe"), "executable")
    runner.run(definition, provider, environment)
    assert len(executor.calls) == 1
    first = executor.calls[0]["env"]
    assert type(first) is dict
    assert first == {"PATH": "C:\\probe\\bin", "SYSTEMROOT": "C:\\Windows"}
    assert all(type(name) is str and type(value) is str for name, value in first.items())
    # Caller-side mutation of the first mapping must never reach the second
    # invocation: each executor call constructs a brand-new dict.
    first["PATH"] = "MUTATED-BY-CALLER"
    runner.run(definition, provider, environment)
    assert len(executor.calls) == 2
    second = executor.calls[1]["env"]
    assert second is not first
    assert type(second) is dict
    assert second == {"PATH": "C:\\probe\\bin", "SYSTEMROOT": "C:\\Windows"}
    # Exact key-set equality with sentinel values (both here and in the argv
    # tests) proves the runner never merges, reads or caches os.environ.
    assert set(second) == {"PATH", "SYSTEMROOT"}


def test_version_argv_preserves_provider_path_without_filesystem_access() -> None:
    path = Path("C:\\Orchestrator\\py\\python.exe.")
    assert str(path).endswith("python.exe."), "Path must keep the trailing dot"
    definition = _expected_allowlist()["runtime.python.version"]
    environment = _canonical_environment("PATH", "SYSTEMROOT")
    runner, clock, uuid_factory, executor = _make_runner()
    provider = _provider(path, "executable")
    with contextlib.ExitStack() as stack:
        for method in _FORBIDDEN_PATH_METHODS:
            stack.enter_context(
                mock.patch.object(
                    pathlib.Path,
                    method,
                    _forbidden_path_method(method),
                ),
            )
        runner.run(definition, provider, environment)
    assert len(executor.calls) == 1
    argv = executor.calls[0]["argv"]
    assert argv[0] == str(path), "argv must not normalize or resolve the path"
    assert argv[0].endswith("python.exe.")


# ===========================================================================
# Phase C, Part B: runner behavior contract — parsers, classification,
# digest/diagnostic, evidence, clock/UUID lifecycle, serialization and
# output lifetime. Every item fails with AttributeError until Phase C
# Step 2 implements SafeProbeRunner.
# ===========================================================================

_STARTED_INSTANT = datetime(2026, 9, 24, 12, 0, 0, tzinfo=timezone.utc)
_COMPLETED_INSTANT = datetime(2026, 9, 24, 12, 0, 1, tzinfo=timezone.utc)

PROVENANCE_MODULE = "orchestrator.contracts.security"

RAW_OUTPUT_MARKER = b"RAW_OUTPUT_SECRET_MARKER_9f3c21"
RAW_STDERR_MARKER = b"STDERR_RAW_MARKER_77aa09"


def _proc_result(
    returncode: int = 0,
    stdout: bytes = b"",
    stderr: bytes = b"",
) -> Any:
    return probes_module().SubprocessResult(returncode, stdout, stderr)


def _framed_digest(stdout: bytes, stderr: bytes) -> str:
    """The exact digest framing mandated by the design spec."""
    framed = b"stdout\0" + stdout + b"\0stderr\0" + stderr
    return "sha256:" + hashlib.sha256(framed).hexdigest()


def _executable_setup(
    probe_id: str,
    *,
    result: Any = None,
    error: BaseException | None = None,
    clock: Any = None,
) -> tuple[Any, Any, Any, Any, Any, Any, Any]:
    """Runner plus args for an EXECUTABLE-provider run of an owned probe."""
    definition = _expected_allowlist()[probe_id]
    provider = _provider(Path("C:\\Orchestrator\\bin\\probe.exe"), "executable")
    environment = _canonical_environment("PATH", "SYSTEMROOT")
    executor = _RecordingExecutor(result=result, error=error)
    runner, active_clock, uuid_factory, executor = _make_runner(
        executor=executor,
        clock=clock,
    )
    return runner, active_clock, uuid_factory, executor, definition, provider, environment



# ---------------------------------------------------------------------------
# Fixed parsers: valid output, sources, line counts, normalized values
# ---------------------------------------------------------------------------

_VERSION_PARSE_CASES = (
    ("runtime.python.version", b"Python 3.12.1\n", b"", "3.12.1"),
    ("vcs.git.version", b"git version 2.45.1\n", b"", "2.45.1"),
    ("shell.powershell.version", b"7.4.2\r\n", b"", "7.4.2"),
    ("runtime.node.version", b"v20.11.1\n", b"", "20.11.1"),
    ("runtime.npm.version", b"10.2.4\n", b"", "10.2.4"),
    ("editor.vscode.version", b"1.90.0\n", b"", "1.90.0"),
    (
        "container.docker.cli_version",
        b"Docker version 27.0.3, build 5abc123\n",
        b"",
        "27.0.3",
    ),
)


@pytest.mark.parametrize(
    ("probe_id", "stdout", "stderr", "expected_value"),
    _VERSION_PARSE_CASES,
    ids=[case[0] for case in _VERSION_PARSE_CASES],
)
def test_version_parser_accepts_valid_output_with_exact_normalized_value(
    probe_id: str,
    stdout: bytes,
    stderr: bytes,
    expected_value: str,
) -> None:
    runner, _, _, _, definition, provider, environment = _executable_setup(
        probe_id,
        result=_proc_result(0, stdout, stderr),
    )
    result = runner.run(definition, provider, environment)
    assert result.outcome is _qualification_module().ProbeOutcome.PASS
    assert result.failure_code is None
    assert result.normalized_value == expected_value
    assert result.evidence[0].output_digest == _framed_digest(stdout, stderr)
    assert result.evidence[0].diagnostic_excerpt is None


def test_python_version_parser_accepts_stderr_as_source() -> None:
    stdout = b""
    stderr = b"Python 3.12.1\n"
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(0, stdout, stderr),
    )
    result = runner.run(definition, provider, environment)
    assert result.outcome is _qualification_module().ProbeOutcome.PASS
    assert result.failure_code is None
    assert result.normalized_value == "3.12.1"


def test_python_version_parser_rejects_output_from_both_sources() -> None:
    stdout = b"Python 3.12.1\n"
    stderr = b"Python 3.12.1\n"
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(0, stdout, stderr),
    )
    result = runner.run(definition, provider, environment)
    assert result.outcome is _qualification_module().ProbeOutcome.FAIL
    assert (
        result.failure_code
        is _qualification_module().ProbeFailureCode.INVALID_OUTPUT
    )


def test_python_smoke_parser_requires_exact_two_lines() -> None:
    stdout = b"3\nORCHESTRATOR_PROBE_OK\n"
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.runtime_smoke",
        result=_proc_result(0, stdout, b""),
    )
    result = runner.run(definition, provider, environment)
    assert result.outcome is _qualification_module().ProbeOutcome.PASS
    assert result.failure_code is None
    assert result.evidence[0].output_digest == _framed_digest(stdout, b"")
    assert result.evidence[0].diagnostic_excerpt is None


def test_vscode_parser_ignores_lines_after_the_first() -> None:
    stdout = b"1.90.0\ninstalling extension channel line\n"
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "editor.vscode.version",
        result=_proc_result(0, stdout, b""),
    )
    result = runner.run(definition, provider, environment)
    assert result.outcome is _qualification_module().ProbeOutcome.PASS
    assert result.normalized_value == "1.90.0"



_INVALID_OUTPUT_CASES = (
    ("runtime.python.version", b"Python 3\n", b"", "python-requires-dot"),
    (
        "runtime.python.version",
        b"Python 3.12.1 extra\n",
        b"",
        "python-trailing-text",
    ),
    (
        "runtime.python.version",
        b"Python 3.12.1\nPython 3.13.0\n",
        b"",
        "python-two-lines",
    ),
    ("vcs.git.version", b"git version 2\n", b"", "git-requires-dot"),
    ("vcs.git.version", b"git version 2.45.1\n", b"warning: config\n", "git-stderr"),
    ("shell.powershell.version", b"7.4.2.1.2\n", b"", "powershell-five-parts"),
    ("runtime.node.version", b"20.11.1\n", b"", "node-missing-v"),
    ("runtime.npm.version", b"v10.2.4\n", b"", "npm-extra-v"),
    ("editor.vscode.version", b"not-a-version\n", b"", "vscode-bad-first-line"),
    ("editor.vscode.version", b"", b"", "vscode-no-lines"),
    (
        "container.docker.cli_version",
        b"Docker version 27.0.3\n",
        b"",
        "docker-missing-comma",
    ),
    ("runtime.python.runtime_smoke", b"3\nWRONG\n", b"", "smoke-bad-second-line"),
    (
        "runtime.python.runtime_smoke",
        b"3\nORCHESTRATOR_PROBE_OK\nEXTRA\n",
        b"",
        "smoke-extra-line",
    ),
    ("runtime.python.version", b"", b"", "empty-output"),
)


@pytest.mark.parametrize(
    ("probe_id", "stdout", "stderr"),
    [case[:3] for case in _INVALID_OUTPUT_CASES],
    ids=[case[3] for case in _INVALID_OUTPUT_CASES],
)
def test_malformed_output_is_invalid_output_with_digest(
    probe_id: str,
    stdout: bytes,
    stderr: bytes,
) -> None:
    runner, _, _, _, definition, provider, environment = _executable_setup(
        probe_id,
        result=_proc_result(0, stdout, stderr),
    )
    result = runner.run(definition, provider, environment)
    assert result.outcome is _qualification_module().ProbeOutcome.FAIL
    assert (
        result.failure_code
        is _qualification_module().ProbeFailureCode.INVALID_OUTPUT
    )
    evidence = result.evidence[0]
    assert evidence.output_digest == _framed_digest(stdout, stderr)
    assert evidence.diagnostic_excerpt is not None



# ---------------------------------------------------------------------------
# Return-code classification before parsing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("returncode", (1, 7))
def test_nonzero_returncode_fails_before_parser_with_digest(
    returncode: int,
) -> None:
    stdout = b"Python 3.12.1\n"
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(returncode, stdout, b""),
    )
    result = runner.run(definition, provider, environment)
    # Valid parseable output must not become PASS: the parser is never
    # reached for a nonzero return code.
    assert result.outcome is _qualification_module().ProbeOutcome.FAIL
    assert (
        result.failure_code
        is _qualification_module().ProbeFailureCode.PROBE_EXECUTION_FAILED
    )
    evidence = result.evidence[0]
    assert evidence.output_digest == _framed_digest(stdout, b"")
    assert evidence.diagnostic_excerpt == "Python 3.12.1"


def test_negative_returncode_fails_with_preserved_digest() -> None:
    stdout = b"Python 3.12.1\n"
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(-11, stdout, b""),
    )
    result = runner.run(definition, provider, environment)
    assert result.outcome is _qualification_module().ProbeOutcome.FAIL
    assert (
        result.failure_code
        is _qualification_module().ProbeFailureCode.PROBE_EXECUTION_FAILED
    )
    assert result.evidence[0].output_digest == _framed_digest(stdout, b"")


# ---------------------------------------------------------------------------
# Exception mapping by type
# ---------------------------------------------------------------------------

EXCEPTION_CASE_KEYS = (
    "file-not-found",
    "permission",
    "timeout",
    "output-limit",
    "ordinary-exception",
)


def _exception_case(key: str) -> tuple[BaseException, Any, Any]:
    qualification = _qualification_module()
    if key == "file-not-found":
        error: BaseException = FileNotFoundError(
            2,
            "No such file or directory",
            "C:\\SecretDir\\python.exe",
        )
        return (
            error,
            qualification.ProbeOutcome.ERROR,
            qualification.ProbeFailureCode.EXECUTABLE_NOT_FOUND,
        )
    if key == "permission":
        error = PermissionError(
            13,
            "Permission denied",
            "C:\\SecretDir\\python.exe",
        )
        return (
            error,
            qualification.ProbeOutcome.ERROR,
            qualification.ProbeFailureCode.PERMISSION_DENIED,
        )
    if key == "timeout":
        error = subprocess.TimeoutExpired(
            cmd="C:\\SecretDir\\python.exe",
            timeout=5.0,
        )
        return (
            error,
            qualification.ProbeOutcome.TIMEOUT,
            qualification.ProbeFailureCode.TIMEOUT,
        )
    if key == "output-limit":
        error = probes_module().ProbeOutputLimitExceeded(
            "probe output limit exceeded",
        )
        return (
            error,
            qualification.ProbeOutcome.ERROR,
            qualification.ProbeFailureCode.OUTPUT_LIMIT_EXCEEDED,
        )
    if key == "ordinary-exception":
        error = RuntimeError("PRIVATE_UNEXPECTED_DETAIL_5e77")
        return (
            error,
            qualification.ProbeOutcome.ERROR,
            qualification.ProbeFailureCode.PROBE_EXECUTION_FAILED,
        )
    raise AssertionError(f"unknown exception case: {key}")


@pytest.mark.parametrize("case_key", EXCEPTION_CASE_KEYS)
def test_executor_exceptions_map_by_type(case_key: str) -> None:
    error, expected_outcome, expected_code = _exception_case(case_key)
    runner, _, _, executor, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        error=error,
    )
    result = runner.run(definition, provider, environment)
    assert result.outcome is expected_outcome
    assert result.failure_code is expected_code
    evidence = result.evidence[0]
    assert evidence.output_digest is None, "execution exceptions carry no digest"
    assert evidence.diagnostic_excerpt is not None, "fixed diagnostic required"
    assert len(executor.calls) == 1


def test_probe_execution_error_propagates_without_second_clock() -> None:
    message = "subprocess output capture failed"
    runner, clock, uuid_factory, _, definition, provider, environment = (
        _executable_setup(
            "runtime.python.version",
            error=probes_module().ProbeExecutionError(message),
        )
    )
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        runner.run(definition, provider, environment)
    assert type(excinfo.value) is probes_module().ProbeExecutionError
    assert str(excinfo.value) == message
    assert clock.calls == 1, "propagation must not consume completed_at"
    assert uuid_factory.calls == 1


@pytest.mark.parametrize("error_type", (KeyboardInterrupt, SystemExit))
def test_base_exception_from_executor_propagates_unchanged(
    error_type: type[BaseException],
) -> None:
    runner, clock, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        error=error_type(),
    )
    with pytest.raises(error_type) as excinfo:
        runner.run(definition, provider, environment)
    assert type(excinfo.value) is error_type
    assert clock.calls == 1, "BaseException must not produce a completed result"



# ---------------------------------------------------------------------------
# Defensive executor-result validation (no second clock, no evidence)
# ---------------------------------------------------------------------------


def test_executor_result_must_be_exact_subprocess_result() -> None:
    runner, clock, uuid_factory, _, definition, provider, environment = (
        _executable_setup("runtime.python.version")
    )
    subclass = type(
        "SubprocessResultSubclass",
        (probes_module().SubprocessResult,),
        {},
    )
    malformed_results: tuple[Any, ...] = (
        subclass(0, b"", b""),
        mock.Mock(),
        SimpleNamespace(returncode=0, stdout=b"", stderr=b""),
        object(),
    )
    for malformed in malformed_results:
        executor = _RecordingExecutor(result=malformed)
        runner, clock, uuid_factory, executor = _make_runner(executor=executor)
        with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
            runner.run(definition, provider, environment)
        assert str(excinfo.value) == "subprocess executor returned invalid result"
        assert clock.calls == 1, "malformed result must not consume completed_at"
        assert uuid_factory.calls == 1
        assert len(executor.result_objects) <= 1


def test_defensive_output_limit_recheck_rejects_excess() -> None:
    stdout = b"x" * 4096
    result_object = _proc_result(0, stdout, b"y")  # 4097 combined bytes
    runner, clock, uuid_factory, _, definition, provider, environment = (
        _executable_setup(
            "runtime.python.version",
            result=result_object,
        )
    )
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == "subprocess executor violated output limit contract"
    assert clock.calls == 1, "limit breach must not consume completed_at"
    assert uuid_factory.calls == 1


def test_defensive_output_limit_allows_exact_boundary() -> None:
    stdout = b"x" * 4096
    runner, clock, uuid_factory, _, definition, provider, environment = (
        _executable_setup(
            "runtime.python.version",
            result=_proc_result(0, stdout, b""),
        )
    )
    result = runner.run(definition, provider, environment)
    assert type(result) is _qualification_module().ProbeResult
    assert (
        result.failure_code
        is _qualification_module().ProbeFailureCode.INVALID_OUTPUT
    )
    assert clock.calls == 2
    assert uuid_factory.calls == 1


# ---------------------------------------------------------------------------
# Exact digest framing and UTF-8 replacement decoding
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    (
        (b"Python 3.12.1\n", b""),
        (b"", b"Python 3.12.1\n"),
    ),
    ids=("stdout-source", "stderr-source"),
)
def test_digest_is_exact_sha256_of_framed_output(stdout: bytes, stderr: bytes) -> None:
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(0, stdout, stderr),
    )
    result = runner.run(definition, provider, environment)
    digest = result.evidence[0].output_digest
    assert digest == _framed_digest(stdout, stderr)
    assert digest.startswith("sha256:")
    assert len(digest) == len("sha256:") + 64
    assert all(character in "0123456789abcdef" for character in digest[7:])


def test_digest_hashes_bounded_bytes_before_utf8_decoding() -> None:
    stdout = b"\xff\xfePython 3.12.1\n"  # invalid UTF-8 on the first bytes
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(0, stdout, b""),
    )
    # Decoding must never crash: invalid bytes become replacement characters
    # and the parse fails, while the digest covers the raw bytes unchanged.
    result = runner.run(definition, provider, environment)
    assert result.outcome is _qualification_module().ProbeOutcome.FAIL
    assert (
        result.failure_code
        is _qualification_module().ProbeFailureCode.INVALID_OUTPUT
    )
    assert result.evidence[0].output_digest == _framed_digest(stdout, b"")
    assert result.evidence[0].diagnostic_excerpt is not None



# ---------------------------------------------------------------------------
# Failure diagnostics: source order, sanitization, bounds, fixed messages
# ---------------------------------------------------------------------------


def test_failure_diagnostic_prefers_stderr() -> None:
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(1, b"OUTDATA", b"ERRDATA"),
    )
    result = runner.run(definition, provider, environment)
    assert result.outcome is _qualification_module().ProbeOutcome.FAIL
    assert result.evidence[0].diagnostic_excerpt == "ERRDATA"


def test_failure_diagnostic_falls_back_to_stdout() -> None:
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(1, b"OUTDATA", b""),
    )
    result = runner.run(definition, provider, environment)
    assert result.evidence[0].diagnostic_excerpt == "OUTDATA"


def test_failure_diagnostic_replaces_controls_and_collapses_whitespace() -> None:
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(1, b"a\r\nb\tc", b""),
    )
    result = runner.run(definition, provider, environment)
    diagnostic = result.evidence[0].diagnostic_excerpt
    assert diagnostic == "a b c"
    assert not any(control in diagnostic for control in ("\r", "\n", "\t"))


def test_failure_diagnostic_is_truncated_to_512_characters() -> None:
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(1, b"z" * 600, b""),
    )
    result = runner.run(definition, provider, environment)
    diagnostic = result.evidence[0].diagnostic_excerpt
    assert diagnostic == "z" * 512
    assert len(diagnostic) == 512


def test_execution_exception_diagnostic_is_fixed_and_leak_free() -> None:
    secret_path = "C:\\SecretDir\\python.exe"
    error = FileNotFoundError(2, "No such file or directory", secret_path)

    def _run_once() -> str | None:
        environment = (
            _entry("PATH", "C:\\SecretValue\\bin"),
            _entry("SYSTEMROOT", "C:\\Windows"),
        )
        definition = _expected_allowlist()["runtime.python.version"]
        provider = _provider(Path(secret_path), "executable")
        executor = _RecordingExecutor(error=error)
        runner, _, _, executor = _make_runner(executor=executor)
        result = runner.run(definition, provider, environment)
        assert result.outcome is _qualification_module().ProbeOutcome.ERROR
        return result.evidence[0].diagnostic_excerpt

    first = _run_once()
    second = _run_once()
    assert first is not None
    assert first == second, "execution diagnostics must be fixed messages"
    assert len(first) <= 512
    lowered = first.lower()
    for leaked in (
        str(error),
        "No such file",
        "SecretDir",
        "SecretValue",
        "python.exe",
        "Traceback",
        "credential",
        "dsn",
    ):
        assert leaked.lower() not in lowered, f"diagnostic leaked {leaked!r}"



# ---------------------------------------------------------------------------
# Clock and UUID lifecycle
# ---------------------------------------------------------------------------

COMPLETED_SCENARIOS = (
    "pass-subprocess",
    "invalid-output",
    "nonzero-returncode",
    "exception-error",
    "presence",
    "cmd-unsupported",
)


def _completed_scenario(name: str) -> tuple[Any, Any, Any, Any, Any, Any, Any]:
    """Build one scenario that produces a completed ProbeResult."""
    clock = _CountingClock([_STARTED_INSTANT, _COMPLETED_INSTANT])
    if name == "pass-subprocess":
        return _executable_setup(
            "runtime.python.version",
            result=_proc_result(0, b"Python 3.12.1\n", b""),
            clock=clock,
        )
    if name == "invalid-output":
        return _executable_setup(
            "runtime.python.version",
            result=_proc_result(0, b"", b""),
            clock=clock,
        )
    if name == "nonzero-returncode":
        return _executable_setup(
            "runtime.python.version",
            result=_proc_result(3, b"Python 3.12.1\n", b""),
            clock=clock,
        )
    if name == "exception-error":
        return _executable_setup(
            "runtime.python.version",
            error=RuntimeError("PRIVATE_SCENARIO_DETAIL"),
            clock=clock,
        )
    if name == "presence":
        definition = _expected_allowlist()["runtime.python.presence"]
        provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
        environment = (_entry("SENTINEL_VARIABLE", "sentinel-value"),)
        executor = _RecordingExecutor()
        runner, _, uuid_factory, executor = _make_runner(
            executor=executor,
            clock=clock,
        )
        return runner, clock, uuid_factory, executor, definition, provider, environment
    if name == "cmd-unsupported":
        definition = _expected_allowlist()["runtime.python.version"]
        provider = _provider(CMD_PROVIDER_PATH, "cmd")
        environment = (_entry("SENTINEL_VARIABLE", "sentinel-value"),)
        executor = _RecordingExecutor()
        runner, _, uuid_factory, executor = _make_runner(
            executor=executor,
            clock=clock,
        )
        return runner, clock, uuid_factory, executor, definition, provider, environment
    raise AssertionError(f"unknown completed scenario: {name}")


@pytest.mark.parametrize("scenario", COMPLETED_SCENARIOS)
def test_completed_result_consumes_two_clocks_and_one_uuid(scenario: str) -> None:
    runner, clock, uuid_factory, _, definition, provider, environment = (
        _completed_scenario(scenario)
    )
    result = runner.run(definition, provider, environment)
    assert clock.calls == 2, "completed results use exactly two clock calls"
    assert uuid_factory.calls == 1, "completed results use exactly one UUID"
    assert result.started_at == _STARTED_INSTANT
    assert result.completed_at == _COMPLETED_INSTANT
    assert result.completed_at >= result.started_at
    assert result.probe_result_id == UUID(int=1)


def test_backward_clock_raises_exact_error_after_consumption() -> None:
    clock = _CountingClock([_COMPLETED_INSTANT, _STARTED_INSTANT])
    definition = _expected_allowlist()["runtime.python.presence"]
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    environment = (_entry("SENTINEL_VARIABLE", "sentinel-value"),)
    runner, clock, uuid_factory, _ = _make_runner(clock=clock)
    with pytest.raises(probes_module().ProbeExecutionError) as excinfo:
        runner.run(definition, provider, environment)
    assert str(excinfo.value) == "probe clock moved backwards"
    assert clock.calls == 2, "the backward value comes from the second call"
    assert uuid_factory.calls == 1


# ---------------------------------------------------------------------------
# Exact evidence, provenance and normalized-value consistency
#
# One row per returned ProbeResult category of the fixed contract, including
# the two structural-only outcomes that never reach the executor.
# ---------------------------------------------------------------------------

COMMON_MODULE = "orchestrator.operational.contracts.common"

# (scenario, outcome, failure_code, has_digest, diagnostic)
#   failure_code None -> exactly None
#   diagnostic None -> exactly None
#   diagnostic "exact:<text>" -> exactly that fixed/sanitized text
#   diagnostic "any" -> non-empty, at most 512 characters, never raw output
RESULT_CATEGORY_MATRIX = (
    ("presence-executable", "PASS", None, False, None),
    ("presence-cmd-wrapper", "PASS", None, False, None),
    (
        "cmd-wrapper-version",
        "UNSUPPORTED",
        "VERSION_UNAVAILABLE",
        False,
        "exact:provider wrapper version cannot be queried safely",
    ),
    ("subprocess-pass", "PASS", None, True, None),
    ("python-smoke-pass", "PASS", None, True, None),
    ("invalid-output", "FAIL", "INVALID_OUTPUT", True, "any"),
    (
        "nonzero-returncode",
        "FAIL",
        "PROBE_EXECUTION_FAILED",
        True,
        "exact:Python 3.12.1",
    ),
    (
        "negative-returncode",
        "FAIL",
        "PROBE_EXECUTION_FAILED",
        True,
        "exact:Python 3.12.1",
    ),
    ("missing-executable", "ERROR", "EXECUTABLE_NOT_FOUND", False, "any"),
    ("permission-denied", "ERROR", "PERMISSION_DENIED", False, "any"),
    ("timeout", "TIMEOUT", "TIMEOUT", False, "any"),
    ("output-limit-exceeded", "ERROR", "OUTPUT_LIMIT_EXCEEDED", False, "any"),
    ("unexpected-exception", "ERROR", "PROBE_EXECUTION_FAILED", False, "any"),
)

RESULT_CATEGORY_IDS = [row[0] for row in RESULT_CATEGORY_MATRIX]

# Categories whose evidence must carry the digest of the complete, bounded
# output, framed exactly as ``_framed_digest`` computes it.
CATEGORY_FRAMED_OUTPUT = {
    "subprocess-pass": (b"Python 3.12.1\n", b""),
    "python-smoke-pass": (b"3\nORCHESTRATOR_PROBE_OK\n", b""),
    "invalid-output": (b"", b""),
    "nonzero-returncode": (b"Python 3.12.1\n", b""),
    "negative-returncode": (b"Python 3.12.1\n", b""),
}

# Exception-mapping category -> the shared exception case table above.
_EXCEPTION_CASE_BY_CATEGORY = {
    "missing-executable": "file-not-found",
    "permission-denied": "permission",
    "timeout": "timeout",
    "output-limit-exceeded": "output-limit",
    "unexpected-exception": "ordinary-exception",
}


def _evidence_type() -> type:
    return importlib.import_module(COMMON_MODULE).EvidenceEntry


def _provenance_entry_type() -> type:
    return getattr(importlib.import_module(PROVENANCE_MODULE), "ProvenanceEntry")


def _category_setup(
    name: str,
) -> tuple[Any, _CountingClock, _CountingUUIDFactory, Any, Any]:
    """Run one returned-result category and return its public outcome.

    Returns ``(result, clock, uuid_factory, executor, definition)`` built from
    the counting clock and UUID spies that produced ``result``.
    """
    clock = _CountingClock([_STARTED_INSTANT, _COMPLETED_INSTANT])
    expected = _expected_allowlist()
    probe_path = Path("C:\\Orchestrator\\py\\python.exe")
    canonical = _canonical_environment("PATH", "SYSTEMROOT")
    # Structural-only: presence and CMD-wrapper version never consume a
    # subprocess environment, so a non-allowlisted sentinel name is valid.
    structural = (_entry("SENTINEL_VARIABLE", "sentinel-value"),)

    if name == "presence-executable":
        definition = expected["runtime.python.presence"]
        provider = _provider(probe_path, "executable")
        executor = _RecordingExecutor()
        environment: Any = canonical
    elif name == "presence-cmd-wrapper":
        definition = expected["runtime.python.presence"]
        provider = _provider(CMD_PROVIDER_PATH, "cmd")
        executor = _RecordingExecutor()
        environment = structural
    elif name == "cmd-wrapper-version":
        definition = expected["runtime.python.version"]
        provider = _provider(CMD_PROVIDER_PATH, "cmd")
        executor = _RecordingExecutor()
        environment = structural
    elif name in ("subprocess-pass", "invalid-output"):
        definition = expected["runtime.python.version"]
        provider = _provider(probe_path, "executable")
        executor = _RecordingExecutor(
            result=_proc_result(0, *CATEGORY_FRAMED_OUTPUT[name]),
        )
        environment = canonical
    elif name == "python-smoke-pass":
        definition = expected["runtime.python.runtime_smoke"]
        provider = _provider(probe_path, "executable")
        executor = _RecordingExecutor(
            result=_proc_result(0, *CATEGORY_FRAMED_OUTPUT[name]),
        )
        environment = canonical
    elif name in ("nonzero-returncode", "negative-returncode"):
        definition = expected["runtime.python.version"]
        provider = _provider(probe_path, "executable")
        returncode = 3 if name == "nonzero-returncode" else -11
        stdout, stderr = CATEGORY_FRAMED_OUTPUT[name]
        executor = _RecordingExecutor(
            result=_proc_result(returncode, stdout, stderr),
        )
        environment = canonical
    elif name in _EXCEPTION_CASE_BY_CATEGORY:
        error = _exception_case(_EXCEPTION_CASE_BY_CATEGORY[name])[0]
        definition = expected["runtime.python.version"]
        provider = _provider(probe_path, "executable")
        executor = _RecordingExecutor(error=error)
        environment = canonical
    else:
        raise AssertionError(f"unknown result category: {name}")

    runner, clock, uuid_factory, executor = _make_runner(
        executor=executor,
        clock=clock,
    )
    result = runner.run(definition, provider, environment)
    return result, clock, uuid_factory, executor, definition


@pytest.mark.parametrize("name", RESULT_CATEGORY_IDS)
def test_every_returned_result_has_exactly_one_evidence_item(name: str) -> None:
    result, _, _, _, _ = _category_setup(name)
    assert len(result.evidence) == 1, "exactly one evidence item per returned result"


@pytest.mark.parametrize("name", RESULT_CATEGORY_IDS)
def test_evidence_entry_is_constructed_exactly(name: str) -> None:
    result, _, _, _, definition = _category_setup(name)
    evidence = result.evidence[0]
    assert type(evidence) is _evidence_type()
    assert evidence.source == "safe_probe_runner"
    assert evidence.key == definition.probe_id
    assert evidence.key == result.probe_id
    assert evidence.observed_at == result.completed_at
    assert evidence.observed_at == _COMPLETED_INSTANT
    assert evidence.provenance == (
        _provenance_entry_type()(
            key="source",
            value="orchestrator.safe_probe_runner",
        ),
    )


@pytest.mark.parametrize("name", RESULT_CATEGORY_IDS)
def test_evidence_normalized_value_is_consistent_with_the_result(name: str) -> None:
    result, _, _, _, _ = _category_setup(name)
    evidence = result.evidence[0]
    assert evidence.normalized_value == result.normalized_value
    assert type(evidence.normalized_value) is type(result.normalized_value)


@pytest.mark.parametrize(
    ("name", "outcome", "failure_code", "has_digest", "diagnostic"),
    RESULT_CATEGORY_MATRIX,
    ids=RESULT_CATEGORY_IDS,
)
def test_digest_diagnostic_and_clock_matrix(
    name: str,
    outcome: str,
    failure_code: str | None,
    has_digest: bool,
    diagnostic: str | None,
) -> None:
    qualification = _qualification_module()
    result, clock, uuid_factory, executor, definition = _category_setup(name)
    assert type(result) is qualification.ProbeResult
    assert result.probe_id == definition.probe_id
    assert result.capability_id == definition.capability_id
    assert result.worker_id == _WORKER_ID
    assert result.provider_reference == _PROVIDER_REFERENCE
    assert result.outcome is getattr(qualification.ProbeOutcome, outcome)
    expected_code = (
        None
        if failure_code is None
        else getattr(qualification.ProbeFailureCode, failure_code)
    )
    assert result.failure_code is expected_code

    evidence = result.evidence[0]
    if has_digest:
        stdout, stderr = CATEGORY_FRAMED_OUTPUT[name]
        assert evidence.output_digest == _framed_digest(stdout, stderr)
        assert evidence.output_digest.startswith("sha256:")
        assert len(evidence.output_digest) == len("sha256:") + 64
    else:
        assert evidence.output_digest is None

    if diagnostic is None:
        assert evidence.diagnostic_excerpt is None
    elif diagnostic.startswith("exact:"):
        assert evidence.diagnostic_excerpt == diagnostic[len("exact:") :]
    else:
        assert evidence.diagnostic_excerpt is not None
        assert 0 < len(evidence.diagnostic_excerpt) <= 512

    assert clock.calls == 2, "every returned result consumes exactly two clocks"
    assert uuid_factory.calls == 1, "every returned result consumes one UUID"
    assert result.started_at == _STARTED_INSTANT
    assert result.completed_at == _COMPLETED_INSTANT
    assert result.probe_result_id == UUID(int=1)


# ---------------------------------------------------------------------------
# Clock/UUID ordering, per-runner serialization, distinct-runner concurrency
# ---------------------------------------------------------------------------


class _ObservingExecutor:
    """Executor double recording clock/UUID consumption at invocation time."""

    def __init__(self, clock: Any, uuid_factory: Any) -> None:
        self._clock = clock
        self._uuid_factory = uuid_factory
        self.calls = 0
        self.observed: list[tuple[int, int]] = []

    def run(
        self,
        *,
        argv: tuple[str, ...],
        cwd: Path | None,
        env: dict[str, str],
        timeout_seconds: float,
        max_output_bytes: int,
    ) -> Any:
        self.calls += 1
        self.observed.append((self._clock.calls, self._uuid_factory.calls))
        return probes_module().SubprocessResult(0, b"Python 3.12.1\n", b"")


def test_started_at_and_probe_result_id_precede_execution() -> None:
    clock = _CountingClock([_STARTED_INSTANT, _COMPLETED_INSTANT])
    uuid_factory = _CountingUUIDFactory()
    executor = _ObservingExecutor(clock, uuid_factory)
    runner, clock, uuid_factory, _ = _make_runner(
        executor=executor,
        clock=clock,
        uuid_factory=uuid_factory,
    )
    definition = _expected_allowlist()["runtime.python.version"]
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    environment = _canonical_environment("PATH", "SYSTEMROOT")
    result = runner.run(definition, provider, environment)
    assert executor.observed == [(1, 1)], (
        "started_at and probe_result_id must be consumed before execution"
    )
    assert result.started_at == _STARTED_INSTANT
    assert result.probe_result_id == UUID(int=1)
    assert result.completed_at == _COMPLETED_INSTANT
    assert clock.calls == 2
    assert uuid_factory.calls == 1


class _BlockingExecutor:
    """Executor double that blocks inside ``run`` until the test releases it."""

    def __init__(self, result: Any = None) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls: list[dict[str, Any]] = []
        self._result = result

    def run(
        self,
        *,
        argv: tuple[str, ...],
        cwd: Path | None,
        env: dict[str, str],
        timeout_seconds: float,
        max_output_bytes: int,
    ) -> Any:
        self.calls.append(
            {
                "argv": argv,
                "cwd": cwd,
                "env": env,
                "timeout_seconds": timeout_seconds,
                "max_output_bytes": max_output_bytes,
            },
        )
        self.entered.set()
        if not self.release.wait(GATE_TIMEOUT_SECONDS * 4):
            raise AssertionError("the test never released the blocking executor")
        if self._result is not None:
            return self._result
        return probes_module().SubprocessResult(0, b"Python 3.12.1\n", b"")


def _start_run(
    runner: Any,
    definition: Any,
    provider: Any,
    environment: Any,
) -> tuple[threading.Thread, list[BaseException]]:
    """Start ``runner.run`` on a daemon thread, recording any propagation."""
    errors: list[BaseException] = []

    def _target() -> None:
        try:
            runner.run(definition, provider, environment)
        except BaseException as error:  # recorded, never swallowed silently
            errors.append(error)

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    return thread, errors


def test_single_run_holds_its_lock_from_validation_through_the_result() -> None:
    blocking = _BlockingExecutor()
    runner, clock, uuid_factory, _ = _make_runner(executor=blocking)
    lock = _runner_locks(runner)[0][1]
    definition = _expected_allowlist()["runtime.python.version"]
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    environment = _canonical_environment("PATH", "SYSTEMROOT")

    first, first_errors = _start_run(runner, definition, provider, environment)
    assert blocking.entered.wait(GATE_TIMEOUT_SECONDS), "run never reached the executor"
    observed_held = lock.acquire(blocking=False)
    if observed_held:  # never leave the lock acquired on a broken contract
        lock.release()

    second, second_errors = _start_run(
        runner,
        definition,
        provider,
        [_entry("PATH", "v")],
    )
    time.sleep(0.2)
    blocked = second.is_alive() and second_errors == []
    calls_while_blocked = len(blocking.calls)

    blocking.release.set()
    first.join(GATE_TIMEOUT_SECONDS)
    second.join(GATE_TIMEOUT_SECONDS)

    assert observed_held is False, "the lock must be held during execution"
    assert blocked, "a concurrent call must wait instead of validating"
    assert calls_while_blocked == 1, "the blocked call must not reach the executor"
    assert first_errors == []
    assert len(second_errors) == 1
    assert type(second_errors[0]) is _config_error_type()
    assert str(second_errors[0]) == "probe environment must be tuple"
    assert clock.calls == 2
    assert uuid_factory.calls == 1
    assert lock.acquire(blocking=False) is True, "the lock is released after the call"
    lock.release()


LOCK_RELEASE_SCENARIOS = ("configuration", "probe-execution-error", "base-exception")


@pytest.mark.parametrize("scenario", LOCK_RELEASE_SCENARIOS)
def test_lock_is_released_after_exception_paths(scenario: str) -> None:
    definition = _expected_allowlist()["runtime.python.version"]
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    if scenario == "configuration":
        environment: Any = [_entry("PATH", "v")]
        executor = _RecordingExecutor()
        expected: type[BaseException] = _config_error_type()
    elif scenario == "probe-execution-error":
        environment = _canonical_environment("PATH", "SYSTEMROOT")
        executor = _RecordingExecutor(
            error=probes_module().ProbeExecutionError("probe execution failed"),
        )
        expected = probes_module().ProbeExecutionError
    else:
        environment = _canonical_environment("PATH", "SYSTEMROOT")
        executor = _RecordingExecutor(error=SystemExit())
        expected = SystemExit

    runner, _, _, _ = _make_runner(executor=executor)
    lock = _runner_locks(runner)[0][1]
    with pytest.raises(expected):
        runner.run(definition, provider, environment)
    assert lock.acquire(blocking=False) is True, "the lock must be released"
    lock.release()


def test_distinct_runner_instances_execute_concurrently() -> None:
    blocking_a = _BlockingExecutor()
    blocking_b = _BlockingExecutor()
    runner_a, clock_a, uuid_a, _ = _make_runner(executor=blocking_a)
    runner_b, clock_b, uuid_b, _ = _make_runner(executor=blocking_b)
    lock_a = _runner_locks(runner_a)[0][1]
    lock_b = _runner_locks(runner_b)[0][1]
    assert lock_a is not lock_b, "each runner owns its own lock"

    definition = _expected_allowlist()["runtime.python.version"]
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    environment = _canonical_environment("PATH", "SYSTEMROOT")

    thread_a, errors_a = _start_run(runner_a, definition, provider, environment)
    assert blocking_a.entered.wait(GATE_TIMEOUT_SECONDS)
    thread_b, errors_b = _start_run(runner_b, definition, provider, environment)
    concurrent = blocking_b.entered.wait(GATE_TIMEOUT_SECONDS)

    blocking_a.release.set()
    blocking_b.release.set()
    thread_a.join(GATE_TIMEOUT_SECONDS)
    thread_b.join(GATE_TIMEOUT_SECONDS)

    assert concurrent, "distinct runners must not share a lock"
    assert errors_a == []
    assert errors_b == []
    assert len(blocking_a.calls) == 1
    assert len(blocking_b.calls) == 1
    assert (clock_a.calls, clock_b.calls) == (2, 2)
    assert (uuid_a.calls, uuid_b.calls) == (1, 1)


# ---------------------------------------------------------------------------
# Raw output, SubprocessResult, mutable environment and history lifetime
# ---------------------------------------------------------------------------


def _runner_owned_values(
    runner: Any,
    dependencies: tuple[Any, ...],
) -> dict[str, Any]:
    """Attributes the runner itself owns, excluding the injected dependencies.

    Covers instance ``__dict__`` and ``__slots__`` storage. Anything the
    caller injected is not runner-owned state and is excluded by identity.
    """
    owned: dict[str, Any] = {}
    instance_dict = getattr(runner, "__dict__", None)
    if isinstance(instance_dict, dict):
        for name, value in instance_dict.items():
            owned[f"instance.{name}"] = value
    slots = getattr(type(runner), "__slots__", ())
    if isinstance(slots, str):
        slots = (slots,)
    for name in slots:
        if hasattr(runner, name):
            owned[f"slots.{name}"] = getattr(runner, name)
    return {
        name: value
        for name, value in owned.items()
        if not any(value is dependency for dependency in dependencies)
    }


def test_runner_retains_no_raw_output_result_or_environment() -> None:
    stdout = b"Python 3.12.1\n" + RAW_OUTPUT_MARKER
    stderr = b"prefix-" + RAW_STDERR_MARKER
    executor = _RecordingExecutor(result=_proc_result(3, stdout, stderr))
    runner, clock, uuid_factory, executor = _make_runner(executor=executor)
    definition = _expected_allowlist()["runtime.python.version"]
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    environment = _canonical_environment("PATH", "SYSTEMROOT")

    result = runner.run(definition, provider, environment)
    assert type(result) is _qualification_module().ProbeResult
    assert result.evidence[0].output_digest == _framed_digest(stdout, stderr)

    owned = _runner_owned_values(runner, (executor, clock, uuid_factory))
    for name, value in owned.items():
        assert type(value) is not bytes, name
        assert not isinstance(value, probes_module().SubprocessResult), name
        rendered = repr(value)
        assert "RAW_OUTPUT_SECRET_MARKER_9f3c21" not in rendered, name
        assert "STDERR_RAW_MARKER_77aa09" not in rendered, name
    for name, value in owned.items():
        assert not (
            isinstance(value, dict) and value == CANONICAL_ENV_VALUES
        ), name


def test_runner_owned_state_does_not_grow_across_repeated_runs() -> None:
    executor = _RecordingExecutor(result=_proc_result(0, b"Python 3.12.1\n", b""))
    runner, clock, uuid_factory, executor = _make_runner(executor=executor)
    definition = _expected_allowlist()["runtime.python.version"]
    provider = _provider(EXECUTABLE_PROVIDER_PATH, "executable")
    environment = _canonical_environment("PATH", "SYSTEMROOT")
    dependencies = (executor, clock, uuid_factory)

    def snapshot() -> tuple[tuple[str, int], ...]:
        owned = _runner_owned_values(runner, dependencies)
        return tuple(sorted((name, id(value)) for name, value in owned.items()))

    before = snapshot()
    for _ in range(SAFETY_ITERATIONS):
        result = runner.run(definition, provider, environment)
        assert type(result) is _qualification_module().ProbeResult
    assert snapshot() == before, "the runner must not keep execution history"
    assert clock.calls == 2 * SAFETY_ITERATIONS
    assert uuid_factory.calls == SAFETY_ITERATIONS
    assert len(executor.calls) == SAFETY_ITERATIONS


def test_no_mutable_result_container_exists_on_class_or_module() -> None:
    runner_type = _runner_type()
    module = probes_module()
    for label, owner in (("class", runner_type), ("module", module)):
        for name, value in vars(owner).items():
            if name.startswith("__") and name.endswith("__"):
                continue
            assert type(value) is not dict, f"{label}.{name} must not be a mapping"
            assert not isinstance(value, (list, set, bytearray)), f"{label}.{name}"


# ---------------------------------------------------------------------------
# Source-level security guards: no shell, no host environment, no dynamic
# code, no direct process launch and no self-generated identifiers
# ---------------------------------------------------------------------------

_FORBIDDEN_SHELL_TOKENS = (
    "cmd.exe",
    "comspec",
    "cmd /c",
    "/c ",
    "powershell -c",
)

_FORBIDDEN_DYNAMIC_NAMES = (
    "eval",
    "exec",
    "compile",
    "__import__",
    "getattr",
    "setattr",
    "delattr",
    "vars",
    "locals",
    "globals",
)

# Attribute calls that execute code dynamically. ``re.compile`` compiles a
# fixed module-owned pattern, so only these qualified forms are forbidden.
_FORBIDDEN_DYNAMIC_ATTRIBUTES = (
    "eval",
    "exec",
    "__import__",
)

_FORBIDDEN_IDENTIFIER_SOURCES = (
    "uuid1",
    "uuid3",
    "uuid4",
    "uuid5",
    "now",
    "utcnow",
    "today",
)

_FORBIDDEN_LAUNCH_ATTRIBUTES = (
    "Popen",
    "call",
    "check_call",
    "check_output",
    "system",
    "spawnv",
    "execv",
    "execvp",
)


def test_source_contains_no_shell_wrapping_token() -> None:
    _runner_type()  # the guard covers the complete Task 17 module
    tree = _production_source_tree()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            lowered = node.value.lower()
            for token in _FORBIDDEN_SHELL_TOKENS:
                assert token not in lowered, node.value


def test_source_selects_shell_false_exactly_once() -> None:
    _runner_type()  # the guard covers the complete Task 17 module
    tree = _production_source_tree()
    shell_keywords = [
        keyword
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == "shell"
    ]
    assert len(shell_keywords) == 1, "only the bounded executor selects shell=False"
    value = shell_keywords[0].value
    assert isinstance(value, ast.Constant)
    assert value.value is False


def test_source_never_imports_or_reads_the_host_environment() -> None:
    _runner_type()  # the guard covers the complete Task 17 module
    tree = _production_source_tree()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "os", "host environment inheritance is forbidden"
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "") != "os"
        elif isinstance(node, ast.Attribute):
            target = node.value
            assert not (
                isinstance(target, ast.Name) and target.id == "os"
            ), ast.unparse(node)


def test_source_never_uses_dynamic_code_or_dynamic_attribute_lookup() -> None:
    _runner_type()  # the guard covers the complete Task 17 module
    tree = _production_source_tree()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in _FORBIDDEN_DYNAMIC_NAMES, ast.unparse(node)
        if isinstance(node, ast.Attribute):
            assert (
                node.attr not in _FORBIDDEN_DYNAMIC_ATTRIBUTES
            ), ast.unparse(node)


def test_source_never_generates_its_own_identifiers_or_timestamps() -> None:
    _runner_type()  # the guard covers the complete Task 17 module
    tree = _production_source_tree()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in _FORBIDDEN_IDENTIFIER_SOURCES, ast.unparse(node)


def test_only_the_bounded_executor_launches_processes() -> None:
    runner_type = _runner_type()
    tree = _production_source_tree()
    launches = {
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr in _FORBIDDEN_LAUNCH_ATTRIBUTES
    }
    assert launches == {"subprocess.Popen"}, launches
    for node in ast.walk(ast.parse(inspect.getsource(runner_type))):
        if isinstance(node, ast.Attribute):
            assert node.attr not in _FORBIDDEN_LAUNCH_ATTRIBUTES, ast.unparse(node)


def test_fixed_argv_tails_are_single_literal_constants() -> None:
    _runner_type()  # the guard covers the complete Task 17 module
    tree = _production_source_tree()
    constants = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    for literal in (
        "--version",
        "-I",
        "-c",
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "$PSVersionTable.PSVersion.ToString()",
        "import sys; print(sys.version_info.major); print('ORCHESTRATOR_PROBE_OK')",
    ):
        assert constants.count(literal) == 1, literal


# ---------------------------------------------------------------------------
# Remaining parser, exception and sanitization boundaries
# ---------------------------------------------------------------------------

# (case_id, probe_id, stdout, stderr, expected normalized value or None)
PARSER_BOUNDARY_CASES = (
    (
        "python-prerelease",
        "runtime.python.version",
        b"Python 3.13.0rc1\n",
        b"",
        "3.13.0rc1",
    ),
    (
        "python-four-parts",
        "runtime.python.version",
        b"Python 3.12.1.4\n",
        b"",
        "3.12.1.4",
    ),
    (
        "python-trailing-spaces-trimmed",
        "runtime.python.version",
        b"Python 3.12.1   \n",
        b"",
        "3.12.1",
    ),
    (
        "python-lowercase-prefix",
        "runtime.python.version",
        b"python 3.12.1\n",
        b"",
        None,
    ),
    (
        "python-nonempty-stderr",
        "runtime.python.version",
        b"Python 3.12.1\n",
        b"notice\n",
        None,
    ),
    (
        "git-windows-suffix",
        "vcs.git.version",
        b"git version 2.45.1.windows.1\n",
        b"",
        "2.45.1.windows.1",
    ),
    ("git-uppercase-prefix", "vcs.git.version", b"Git version 2.45.1\n", b"", None),
    (
        "node-prerelease",
        "runtime.node.version",
        b"v20.11.1-rc.1\n",
        b"",
        "20.11.1-rc.1",
    ),
    (
        "node-build-metadata",
        "runtime.node.version",
        b"v20.11.1+build.5\n",
        b"",
        "20.11.1+build.5",
    ),
    ("node-nonempty-stderr", "runtime.node.version", b"v20.11.1\n", b"warning\n", None),
    (
        "npm-prerelease",
        "runtime.npm.version",
        b"10.2.4-beta.1\n",
        b"",
        "10.2.4-beta.1",
    ),
    (
        "powershell-four-parts",
        "shell.powershell.version",
        b"7.4.2.1\n",
        b"",
        "7.4.2.1",
    ),
    (
        "powershell-prerelease-suffix",
        "shell.powershell.version",
        b"7.4.2-preview\n",
        b"",
        None,
    ),
    (
        "docker-build-suffix",
        "container.docker.cli_version",
        b"Docker version 27.0.3, build abc\n",
        b"",
        "27.0.3",
    ),
    (
        "docker-lowercase-prefix",
        "container.docker.cli_version",
        b"docker version 27.0.3, build x\n",
        b"",
        None,
    ),
    (
        "smoke-non-integer-first-line",
        "runtime.python.runtime_smoke",
        b"3.12\nORCHESTRATOR_PROBE_OK\n",
        b"",
        None,
    ),
    (
        "smoke-blank-second-line",
        "runtime.python.runtime_smoke",
        b"3\n\nORCHESTRATOR_PROBE_OK\n",
        b"",
        None,
    ),
    (
        "smoke-nonempty-stderr",
        "runtime.python.runtime_smoke",
        b"3\nORCHESTRATOR_PROBE_OK\n",
        b"noise\n",
        None,
    ),
)


@pytest.mark.parametrize(
    ("case_id", "probe_id", "stdout", "stderr", "expected_value"),
    PARSER_BOUNDARY_CASES,
    ids=[case[0] for case in PARSER_BOUNDARY_CASES],
)
def test_parser_boundaries(
    case_id: str,
    probe_id: str,
    stdout: bytes,
    stderr: bytes,
    expected_value: str | None,
) -> None:
    runner, _, _, _, definition, provider, environment = _executable_setup(
        probe_id,
        result=_proc_result(0, stdout, stderr),
    )
    result = runner.run(definition, provider, environment)
    qualification = _qualification_module()
    if expected_value is None:
        assert result.outcome is qualification.ProbeOutcome.FAIL, case_id
        assert (
            result.failure_code is qualification.ProbeFailureCode.INVALID_OUTPUT
        ), case_id
        assert result.evidence[0].output_digest == _framed_digest(stdout, stderr)
        assert result.evidence[0].diagnostic_excerpt is not None
    else:
        assert result.outcome is qualification.ProbeOutcome.PASS, case_id
        assert result.failure_code is None, case_id
        assert result.normalized_value == expected_value, case_id
        assert result.evidence[0].diagnostic_excerpt is None, case_id


def test_diagnostic_decodes_invalid_utf8_with_replacement() -> None:
    stdout = b"\xff\xfe bad prefix " + b"x" * 24
    runner, _, _, _, definition, provider, environment = _executable_setup(
        "runtime.python.version",
        result=_proc_result(3, stdout, b""),
    )
    result = runner.run(definition, provider, environment)
    diagnostic = result.evidence[0].diagnostic_excerpt
    assert diagnostic is not None
    assert "\ufffd" in diagnostic, "invalid UTF-8 must decode with replacement"
    assert "\xff" not in diagnostic
    assert len(diagnostic) <= 512
