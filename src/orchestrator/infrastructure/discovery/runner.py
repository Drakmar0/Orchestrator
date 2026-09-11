"""Restricted subprocess runner for local discovery collectors."""

import subprocess
from collections.abc import Callable, Mapping
from typing import NamedTuple


class CommandSpec(NamedTuple):
    executable: str
    arguments: tuple[str, ...]
    timeout_seconds: float


class CommandResult(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


class UnknownCommandError(RuntimeError):
    """Raised when a command or its arguments are not allowlisted."""


class CommandTimeoutError(RuntimeError):
    """Raised when an allowlisted discovery command exceeds its timeout."""


class CommandOutputLimitError(RuntimeError):
    """Raised when captured command output exceeds the configured limit."""


Executor = Callable[..., subprocess.CompletedProcess[str]]


class DiscoveryCommandRunner:
    def __init__(
        self,
        specs: Mapping[str, CommandSpec],
        *,
        executor: Executor = subprocess.run,
        max_output_chars: int,
    ) -> None:
        self._specs = dict(specs)
        self._executor = executor
        self._max_output_chars = max_output_chars

    def run(
        self,
        command_id: str,
        arguments: tuple[str, ...] = (),
    ) -> CommandResult:
        spec = self._specs.get(command_id)
        if spec is None or arguments != spec.arguments:
            raise UnknownCommandError(command_id)

        try:
            completed = self._executor(
                (spec.executable, *spec.arguments),
                shell=False,
                capture_output=True,
                text=True,
                timeout=spec.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise CommandTimeoutError(command_id) from None

        if len(completed.stdout) + len(completed.stderr) > self._max_output_chars:
            raise CommandOutputLimitError(command_id)
        return CommandResult(
            completed.returncode,
            completed.stdout,
            completed.stderr,
        )
