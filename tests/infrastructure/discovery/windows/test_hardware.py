import json

import pytest

from orchestrator.discovery.fingerprint import build_device_fingerprint
from orchestrator.discovery.ports import CollectorFailure
from orchestrator.infrastructure.discovery.runner import CommandResult
from orchestrator.infrastructure.discovery.windows.hardware import (
    WINDOWS_HARDWARE_COMMAND,
    WindowsHardwareCollector,
)


class FakeRunner:
    def __init__(self, stdout: str = "{}", failure: Exception | None = None) -> None:
        self.stdout = stdout
        self.failure = failure
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def run(
        self,
        command_id: str,
        arguments: tuple[str, ...] = (),
    ) -> CommandResult:
        self.calls.append((command_id, arguments))
        if self.failure is not None:
            raise self.failure
        return CommandResult(0, self.stdout, "")


def hardware_document() -> dict[str, object]:
    return {
        "Computer": {"Manufacturer": " ASUS\n", "Model": "GV302XA"},
        "Cpu": {
            "Name": "AMD Ryzen",
            "Cores": 8,
            "LogicalProcessors": 16,
        },
        "MemoryBytes": 17179869184,
        "Gpus": [
            {
                "Name": "AMD Radeon 780M",
                "AdapterRam": None,
                "DriverVersion": "32.0.1",
            }
        ],
        "Disks": [
            {
                "DeviceId": "C:",
                "Name": "System",
                "MountPoint": "C:\\",
                "MediaType": "Fixed",
                "Size": 1000000,
            }
        ],
        "Network": [{"Name": "Wi-Fi"}],
        "Firmware": "GA402XA.318",
        "PowerSource": "AC",
    }


def test_partial_gpu_information_is_preserved_as_evidence() -> None:
    runner = FakeRunner(json.dumps(hardware_document()))

    snapshot = WindowsHardwareCollector(runner).collect()

    assert snapshot.manufacturer == "ASUS"
    assert snapshot.model == "GV302XA"
    assert snapshot.accelerators[0].name == "AMD Radeon 780M"
    assert snapshot.accelerators[0].memory_bytes is None
    assert {item.collector for item in snapshot.evidence} == {"hardware"}
    memory_evidence = next(
        item for item in snapshot.evidence if item.source == "gpu.0.memory_bytes"
    )
    assert memory_evidence.normalized_value is None
    assert memory_evidence.confidence < 1.0


def test_collector_uses_one_fixed_allowlisted_query() -> None:
    runner = FakeRunner(json.dumps(hardware_document()))

    WindowsHardwareCollector(runner).collect()

    assert len(runner.calls) == 1
    command_id, arguments = runner.calls[0]
    assert command_id == "windows-hardware"
    assert isinstance(arguments, tuple)
    assert "Get-CimInstance" in " ".join(arguments)
    assert "ConvertTo-Json" in " ".join(arguments)
    assert WINDOWS_HARDWARE_COMMAND.executable == "powershell.exe"
    assert WINDOWS_HARDWARE_COMMAND.arguments == arguments


def test_collector_bounds_text_and_collections() -> None:
    document = hardware_document()
    document["Computer"] = {"Manufacturer": "x" * 600, "Model": "model"}
    document["Gpus"] = [
        {"Name": f"gpu-{index}", "AdapterRam": 1024}
        for index in range(140)
    ]
    runner = FakeRunner(json.dumps(document))

    snapshot = WindowsHardwareCollector(runner).collect()

    assert snapshot.manufacturer is not None
    assert len(snapshot.manufacturer) == 512
    assert len(snapshot.accelerators) == 128


def test_missing_optional_values_become_low_confidence_evidence() -> None:
    runner = FakeRunner(json.dumps({}))

    snapshot = WindowsHardwareCollector(runner).collect()

    assert snapshot.manufacturer is None
    assert snapshot.storage == ()
    assert snapshot.accelerators == ()
    assert snapshot.network_interfaces == ()
    manufacturer = next(
        item for item in snapshot.evidence if item.source == "computer.manufacturer"
    )
    storage = next(
        item for item in snapshot.evidence if item.source == "disk.count"
    )
    assert manufacturer.normalized_value is None
    assert manufacturer.confidence < 1.0
    assert storage.normalized_value == 0
    assert storage.confidence < 1.0


def test_missing_powershell_is_reported_as_collector_failure() -> None:
    runner = FakeRunner(failure=FileNotFoundError("powershell.exe"))

    with pytest.raises(CollectorFailure) as captured:
        WindowsHardwareCollector(runner).collect()

    assert captured.value.collector == "hardware"
    assert captured.value.code == "COMMAND_UNAVAILABLE"


@pytest.mark.parametrize(
    "result",
    [
        CommandResult(1, "", "failed"),
        CommandResult(0, "not-json", ""),
        CommandResult(0, "[]", ""),
    ],
)
def test_invalid_hardware_output_fails_closed(result: CommandResult) -> None:
    runner = FakeRunner()
    runner.run = lambda command_id, arguments=(): result

    with pytest.raises(CollectorFailure) as captured:
        WindowsHardwareCollector(runner).collect()

    assert captured.value.collector == "hardware"
    assert captured.value.code == "INVALID_OUTPUT"


def test_hardware_change_does_not_define_identity() -> None:
    first = build_device_fingerprint(
        stable_signals={"manufacturer": "ASUS", "model": "X13"}
    )
    second = build_device_fingerprint(
        stable_signals={"model": "X13", "manufacturer": "ASUS"}
    )

    assert first == second
    assert first.startswith("sha256:")
    assert len(first) == 71


def test_different_stable_signal_changes_fingerprint() -> None:
    first = build_device_fingerprint(
        stable_signals={"manufacturer": "ASUS", "model": "X13"}
    )
    second = build_device_fingerprint(
        stable_signals={"manufacturer": "ASUS", "model": "G14"}
    )

    assert first != second
