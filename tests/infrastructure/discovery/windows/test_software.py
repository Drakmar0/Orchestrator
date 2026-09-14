import json
from datetime import datetime, timezone

import pytest

from orchestrator.contracts.discovery import RuntimeSnapshot, SoftwareSnapshot
from orchestrator.discovery.ports import CollectorFailure
from orchestrator.infrastructure.discovery.runner import CommandResult
from orchestrator.infrastructure.discovery.windows.software import (
    WindowsRuntimeCollector,
    WindowsSoftwareCollector,
)


class FakeRunner:
    def __init__(self, results: dict[str, CommandResult]) -> None:
        self.results = results
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def run(
        self,
        command_id: str,
        arguments: tuple[str, ...] = (),
    ) -> CommandResult:
        self.calls.append((command_id, arguments))
        return self.results[command_id]


def fixed_clock() -> datetime:
    return datetime(2026, 9, 11, 12, 30, tzinfo=timezone.utc)


def runtime_results() -> dict[str, CommandResult]:
    return {
        "runtime-python-version": CommandResult(0, "Python 3.14.6\nignored", ""),
        "runtime-git-version": CommandResult(0, "git version 2.51.0", ""),
        "runtime-node-version": CommandResult(0, "v24.0.0", ""),
        "runtime-npm-version": CommandResult(0, "11.0.0", ""),
        "runtime-powershell-version": CommandResult(0, "5.1.26100.1", ""),
        "runtime-vscode-version": CommandResult(0, "1.104.0\ncommit\nx64", ""),
        "runtime-docker-version": CommandResult(0, "Docker version 28.0.0", ""),
    }


def test_absent_docker_is_unavailable_without_failing() -> None:
    fake_which = lambda name: None if name == "docker" else f"C:/{name}.exe"
    runner = FakeRunner(runtime_results())

    runtimes = WindowsRuntimeCollector(
        fake_which,
        runner,
        clock=fixed_clock,
    ).collect()

    docker = next(item for item in runtimes.runtimes if item.name == "Docker")
    assert docker.available is False
    assert docker.path is None
    assert docker.version is None
    assert all(command_id != "runtime-docker-version" for command_id, _ in runner.calls)
    assert docker.evidence[0].normalized_value is False


def test_installed_software_is_separate_from_invocable_runtime() -> None:
    inventory = json.dumps(
        [
            {
                "Name": "Git",
                "Version": "2.51.0",
                "Publisher": "Git Project",
                "InstallLocation": "C:/Program Files/Git",
            }
        ]
    )
    software_runner = FakeRunner(
        {"windows-software": CommandResult(0, inventory, "")}
    )
    runtime_runner = FakeRunner(runtime_results())
    fake_which = lambda name: f"C:/{name}.exe"

    software = WindowsSoftwareCollector(
        software_runner,
        clock=fixed_clock,
    ).collect()
    runtime = WindowsRuntimeCollector(
        fake_which,
        runtime_runner,
        clock=fixed_clock,
    ).collect()

    assert software.products
    assert runtime.runtimes
    assert type(software) is SoftwareSnapshot
    assert type(runtime) is RuntimeSnapshot
    assert software.products[0].name == "Git"
    assert runtime.runtimes[0].evidence


def test_software_inventory_is_normalized_and_bounded() -> None:
    products = [
        {"Name": "x" * 700, "Version": "1.0\n", "Ignored": "secret"}
        for _ in range(520)
    ]
    runner = FakeRunner(
        {"windows-software": CommandResult(0, json.dumps(products), "")}
    )

    snapshot = WindowsSoftwareCollector(runner, clock=fixed_clock).collect()

    assert len(snapshot.products) == 512
    assert len(snapshot.products[0].name) == 512
    assert snapshot.products[0].version == "1.0"
    assert "Ignored" not in snapshot.model_dump_json()
    assert "secret" not in snapshot.model_dump_json()
    assert runner.calls[0][0] == "windows-software"


@pytest.mark.parametrize(
    "result",
    [
        CommandResult(1, "", "failed"),
        CommandResult(0, "not-json", ""),
        CommandResult(0, "42", ""),
    ],
)
def test_invalid_software_inventory_fails_closed(result: CommandResult) -> None:
    runner = FakeRunner({"windows-software": result})

    with pytest.raises(CollectorFailure) as captured:
        WindowsSoftwareCollector(runner, clock=fixed_clock).collect()

    assert captured.value.collector == "software"
    assert captured.value.code == "INVALID_OUTPUT"


def test_runtime_stores_only_normalized_first_version_line() -> None:
    results = runtime_results()
    results["runtime-python-version"] = CommandResult(
        0,
        "Python 3.14.6\nTOP_SECRET",
        "diagnostic secret",
    )
    collector = WindowsRuntimeCollector(
        lambda name: f"C:/{name}.exe",
        FakeRunner(results),
        clock=fixed_clock,
    )

    snapshot = collector.collect()

    python = next(item for item in snapshot.runtimes if item.name == "Python")
    assert python.version == "Python 3.14.6"
    assert "TOP_SECRET" not in snapshot.model_dump_json()
    assert "diagnostic secret" not in snapshot.model_dump_json()


def test_runtime_command_shim_failure_keeps_observation_without_version() -> None:
    class MissingShimRunner:
        def run(
            self,
            command_id: str,
            arguments: tuple[str, ...] = (),
        ) -> CommandResult:
            raise FileNotFoundError(command_id)

    collector = WindowsRuntimeCollector(
        lambda name: "C:/Program Files/nodejs/npm.CMD" if name == "npm" else None,
        MissingShimRunner(),
        clock=fixed_clock,
    )

    snapshot = collector.collect()

    npm = next(item for item in snapshot.runtimes if item.name == "npm")
    assert npm.available is True
    assert npm.path == "C:/Program Files/nodejs/npm.CMD"
    assert npm.version is None
    assert npm.evidence[0].normalized_value is True
    assert npm.evidence[1].normalized_value is None
    assert npm.evidence[1].confidence == 0.25
