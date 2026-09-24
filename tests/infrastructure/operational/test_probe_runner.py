"""RED tests for Task 17, Phase B: bounded subprocess executor.

The production module ``orchestrator.infrastructure.operational.probes`` does
not exist during the RED phase, so it is resolved lazily inside test
execution via ``importlib.import_module``. Every collected Phase-B item must
fail with ``ModuleNotFoundError`` until Phase B Step 2 implements it.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, get_type_hints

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
    assert tuple(module.__all__) == EXPECTED_ALL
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
