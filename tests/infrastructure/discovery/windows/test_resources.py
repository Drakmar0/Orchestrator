import json
from datetime import datetime, timezone

import pytest

from orchestrator.discovery.ports import CollectorFailure
from orchestrator.infrastructure.discovery.runner import CommandResult
from orchestrator.infrastructure.discovery.windows.resources import (
    WindowsResourceCollector,
)


class FakeRunner:
    def __init__(self, result: CommandResult) -> None:
        self.result = result
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def run(
        self,
        command_id: str,
        arguments: tuple[str, ...] = (),
    ) -> CommandResult:
        self.calls.append((command_id, arguments))
        return self.result


def fixed_clock() -> datetime:
    return datetime(2026, 9, 11, 12, 30, tzinfo=timezone.utc)


def resource_document() -> dict[str, int | None]:
    return {
        "CpuLoadPercent": 42,
        "MemoryAvailableBytes": 8589934592,
        "DiskFreeBytes": 250000000000,
        "BatteryPercent": 83,
        "GpuLoadPercent": None,
    }


def test_resources_are_non_negative_bounded_and_evidenced() -> None:
    runner = FakeRunner(
        CommandResult(0, json.dumps(resource_document()), "")
    )

    snapshot = WindowsResourceCollector(runner, clock=fixed_clock).collect()

    metrics = {metric.name: metric for metric in snapshot.metrics}
    assert metrics["cpu.load_percent"].value == 42
    assert metrics["memory.available_bytes"].value == 8589934592
    assert metrics["disk.free_bytes"].value == 250000000000
    assert metrics["battery.percent"].value == 83
    assert metrics["gpu.load_percent"].value is None
    assert metrics["gpu.load_percent"].available is False
    assert all(metric.evidence for metric in snapshot.metrics)
    assert all(
        metric.value is None or metric.value >= 0
        for metric in snapshot.metrics
    )
    assert runner.calls[0][0] == "windows-resources"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("CpuLoadPercent", -1),
        ("CpuLoadPercent", 101),
        ("BatteryPercent", 101),
        ("GpuLoadPercent", -1),
        ("MemoryAvailableBytes", -1),
        ("DiskFreeBytes", -1),
    ],
)
def test_invalid_resource_value_fails_closed(field: str, value: int) -> None:
    document = resource_document()
    document[field] = value
    runner = FakeRunner(CommandResult(0, json.dumps(document), ""))

    with pytest.raises(CollectorFailure) as captured:
        WindowsResourceCollector(runner, clock=fixed_clock).collect()

    assert captured.value.collector == "resources"
    assert captured.value.code == "INVALID_OUTPUT"


@pytest.mark.parametrize(
    "result",
    [
        CommandResult(1, "", "failed"),
        CommandResult(0, "not-json", ""),
        CommandResult(0, "[]", ""),
    ],
)
def test_malformed_or_failed_resource_output_fails_closed(
    result: CommandResult,
) -> None:
    runner = FakeRunner(result)

    with pytest.raises(CollectorFailure) as captured:
        WindowsResourceCollector(runner, clock=fixed_clock).collect()

    assert captured.value.collector == "resources"
    assert captured.value.code == "INVALID_OUTPUT"
