import subprocess
from unittest.mock import Mock

import pytest

from orchestrator.infrastructure.discovery.runner import (
    CommandOutputLimitError,
    CommandSpec,
    CommandTimeoutError,
    DiscoveryCommandRunner,
    UnknownCommandError,
)


def test_runner_rejects_unknown_command_without_execution() -> None:
    executor = Mock()
    runner = DiscoveryCommandRunner({}, executor=executor, max_output_chars=32)

    with pytest.raises(UnknownCommandError):
        runner.run("arbitrary", ())

    executor.assert_not_called()


def test_runner_rejects_arguments_not_declared_by_spec() -> None:
    executor = Mock()
    runner = DiscoveryCommandRunner(
        {"git-version": CommandSpec("git", ("--version",), 2.0)},
        executor=executor,
        max_output_chars=32,
    )

    with pytest.raises(UnknownCommandError):
        runner.run("git-version", ("status",))

    executor.assert_not_called()


def test_runner_executes_fixed_spec_without_a_shell() -> None:
    executor = Mock(
        return_value=subprocess.CompletedProcess(
            args=("git", "--version"),
            returncode=0,
            stdout="git version 2.51.0",
            stderr="",
        )
    )
    runner = DiscoveryCommandRunner(
        {"git-version": CommandSpec("git", ("--version",), 2.0)},
        executor=executor,
        max_output_chars=64,
    )

    result = runner.run("git-version", ("--version",))

    executor.assert_called_once_with(
        ("git", "--version"),
        shell=False,
        capture_output=True,
        text=True,
        timeout=2.0,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == "git version 2.51.0"
    assert result.stderr == ""


def test_runner_translates_timeout_without_exposing_captured_output() -> None:
    timeout = subprocess.TimeoutExpired(
        cmd=("collector",),
        timeout=1.0,
        output="private stdout",
        stderr="private stderr",
    )
    executor = Mock(side_effect=timeout)
    runner = DiscoveryCommandRunner(
        {"collector": CommandSpec("collector", (), 1.0)},
        executor=executor,
        max_output_chars=64,
    )

    with pytest.raises(CommandTimeoutError) as captured:
        runner.run("collector")

    assert "private stdout" not in str(captured.value)
    assert "private stderr" not in str(captured.value)


def test_runner_rejects_combined_output_over_limit() -> None:
    executor = Mock(
        return_value=subprocess.CompletedProcess(
            args=("collector",),
            returncode=0,
            stdout="1234",
            stderr="56789",
        )
    )
    runner = DiscoveryCommandRunner(
        {"collector": CommandSpec("collector", (), 1.0)},
        executor=executor,
        max_output_chars=8,
    )

    with pytest.raises(CommandOutputLimitError) as captured:
        runner.run("collector")

    assert "1234" not in str(captured.value)
    assert "56789" not in str(captured.value)


def test_runner_accepts_output_exactly_at_limit() -> None:
    executor = Mock(
        return_value=subprocess.CompletedProcess(
            args=("collector",),
            returncode=0,
            stdout="1234",
            stderr="5678",
        )
    )
    runner = DiscoveryCommandRunner(
        {"collector": CommandSpec("collector", (), 1.0)},
        executor=executor,
        max_output_chars=8,
    )

    result = runner.run("collector")

    assert result.stdout == "1234"
    assert result.stderr == "5678"
