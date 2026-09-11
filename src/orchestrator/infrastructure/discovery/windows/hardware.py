"""Read-only Windows hardware discovery through one fixed PowerShell query."""

import json
from collections.abc import Callable, Mapping
from datetime import datetime, timezone

from orchestrator.contracts.discovery import (
    Accelerator,
    DiscoveryEvidence,
    HardwareSnapshot,
    StorageDevice,
)
from orchestrator.contracts.security import ScalarValue
from orchestrator.discovery.ports import CollectorFailure
from orchestrator.infrastructure.discovery.runner import (
    CommandOutputLimitError,
    CommandSpec,
    CommandTimeoutError,
    DiscoveryCommandRunner,
)


_HARDWARE_SCRIPT = """
$ErrorActionPreference = 'Stop'
$computer = Get-CimInstance Win32_ComputerSystem | Select-Object -First 1
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$memoryBytes = (Get-CimInstance Win32_PhysicalMemory |
    Measure-Object -Property Capacity -Sum).Sum
$gpus = @(Get-CimInstance Win32_VideoController | ForEach-Object {
    [ordered]@{
        Name = $_.Name
        AdapterRam = $_.AdapterRAM
        DriverVersion = $_.DriverVersion
    }
})
$disks = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' |
    ForEach-Object {
        [ordered]@{
            DeviceId = $_.DeviceID
            Name = $_.VolumeName
            MountPoint = $_.DeviceID + '\\'
            MediaType = 'Fixed'
            Size = $_.Size
        }
    })
$network = @(Get-CimInstance Win32_NetworkAdapter -Filter 'PhysicalAdapter=True' |
    ForEach-Object { [ordered]@{ Name = $_.Name } })
$bios = Get-CimInstance Win32_BIOS | Select-Object -First 1
$battery = Get-CimInstance Win32_Battery | Select-Object -First 1
[ordered]@{
    Computer = [ordered]@{
        Manufacturer = $computer.Manufacturer
        Model = $computer.Model
    }
    Cpu = [ordered]@{
        Name = $cpu.Name
        Cores = $cpu.NumberOfCores
        LogicalProcessors = $cpu.NumberOfLogicalProcessors
    }
    MemoryBytes = $memoryBytes
    Gpus = $gpus
    Disks = $disks
    Network = $network
    Firmware = $bios.SMBIOSBIOSVersion
    PowerSource = $(if ($null -eq $battery) { 'AC' } else { 'BATTERY' })
} | ConvertTo-Json -Compress -Depth 5
""".strip()

WINDOWS_HARDWARE_ARGUMENTS = (
    "-NoLogo",
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    _HARDWARE_SCRIPT,
)
WINDOWS_HARDWARE_COMMAND = CommandSpec(
    "powershell.exe",
    WINDOWS_HARDWARE_ARGUMENTS,
    5.0,
)

Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    printable = "".join(character for character in value if character.isprintable())
    normalized = printable.strip()[:512]
    return normalized or None


def _integer(value: object) -> int | None:
    if type(value) is not int or value < 0:
        return None
    return value


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, dict) else {}


def _collection(value: object) -> tuple[Mapping[str, object], ...]:
    if not isinstance(value, list):
        return ()
    return tuple(_mapping(item) for item in value[:128] if isinstance(item, dict))


class WindowsHardwareCollector:
    name = "hardware"

    def __init__(
        self,
        runner: DiscoveryCommandRunner,
        *,
        clock: Clock = _utc_now,
    ) -> None:
        self._runner = runner
        self._clock = clock

    def collect(self) -> HardwareSnapshot:
        try:
            result = self._runner.run(
                "windows-hardware",
                WINDOWS_HARDWARE_ARGUMENTS,
            )
        except FileNotFoundError:
            raise CollectorFailure(
                self.name,
                "COMMAND_UNAVAILABLE",
            ) from None
        except CommandTimeoutError:
            raise CollectorFailure(self.name, "TIMEOUT") from None
        except CommandOutputLimitError:
            raise CollectorFailure(self.name, "OUTPUT_LIMIT") from None

        if result.returncode != 0:
            raise CollectorFailure(self.name, "INVALID_OUTPUT")
        try:
            document = json.loads(result.stdout)
        except (json.JSONDecodeError, UnicodeError):
            raise CollectorFailure(self.name, "INVALID_OUTPUT") from None
        if not isinstance(document, dict):
            raise CollectorFailure(self.name, "INVALID_OUTPUT")

        collected_at = self._clock().astimezone(timezone.utc)
        computer = _mapping(document.get("Computer"))
        cpu = _mapping(document.get("Cpu"))
        manufacturer = _text(computer.get("Manufacturer"))
        model = _text(computer.get("Model"))
        cpu_name = _text(cpu.get("Name"))
        physical_cores = _integer(cpu.get("Cores"))
        logical_processors = _integer(cpu.get("LogicalProcessors"))
        memory_bytes = _integer(document.get("MemoryBytes"))
        firmware = _text(document.get("Firmware"))
        power_source = _text(document.get("PowerSource"))

        evidence_values: list[tuple[str, ScalarValue, float]] = [
            ("computer.manufacturer", manufacturer, 1.0 if manufacturer else 0.25),
            ("computer.model", model, 1.0 if model else 0.25),
            ("cpu.name", cpu_name, 1.0 if cpu_name else 0.25),
            ("cpu.physical_cores", physical_cores, 1.0 if physical_cores is not None else 0.25),
            (
                "cpu.logical_processors",
                logical_processors,
                1.0 if logical_processors is not None else 0.25,
            ),
            ("memory.total_bytes", memory_bytes, 1.0 if memory_bytes is not None else 0.25),
            ("firmware.version", firmware, 1.0 if firmware else 0.25),
            ("power.source", power_source, 1.0 if power_source else 0.25),
        ]

        disks_value = document.get("Disks")
        gpus_value = document.get("Gpus")
        network_value = document.get("Network")
        storage = self._parse_storage(disks_value, evidence_values)
        accelerators = self._parse_accelerators(
            gpus_value,
            evidence_values,
        )
        network_interfaces = self._parse_network(
            network_value,
            evidence_values,
        )
        evidence_values.extend(
            (
                ("disk.count", len(storage), 1.0 if isinstance(disks_value, list) else 0.25),
                ("gpu.count", len(accelerators), 1.0 if isinstance(gpus_value, list) else 0.25),
                (
                    "network.count",
                    len(network_interfaces),
                    1.0 if isinstance(network_value, list) else 0.25,
                ),
            )
        )
        evidence = tuple(
            DiscoveryEvidence(
                source=source,
                collector=self.name,
                timestamp=collected_at,
                method="powershell-cim",
                confidence=confidence,
                normalized_value=value,
            )
            for source, value, confidence in sorted(evidence_values)
        )
        return HardwareSnapshot(
            collected_at=collected_at,
            manufacturer=manufacturer,
            model=model,
            cpu_name=cpu_name,
            physical_cores=physical_cores,
            logical_processors=logical_processors,
            memory_bytes=memory_bytes,
            storage=storage,
            accelerators=accelerators,
            firmware_version=firmware,
            network_interfaces=network_interfaces,
            power_source=power_source,
            evidence=evidence,
        )

    @staticmethod
    def _parse_storage(
        value: object,
        evidence: list[tuple[str, ScalarValue, float]],
    ) -> tuple[StorageDevice, ...]:
        devices: list[StorageDevice] = []
        for index, item in enumerate(_collection(value)):
            identifier = _text(item.get("DeviceId"))
            name = _text(item.get("Name")) or identifier
            if identifier is None or name is None:
                continue
            total_bytes = _integer(item.get("Size"))
            devices.append(
                StorageDevice(
                    identifier=identifier,
                    name=name,
                    mount_point=_text(item.get("MountPoint")),
                    media_type=_text(item.get("MediaType")),
                    total_bytes=total_bytes,
                )
            )
            evidence.append((f"disk.{index}.identifier", identifier, 1.0))
            evidence.append(
                (
                    f"disk.{index}.total_bytes",
                    total_bytes,
                    1.0 if total_bytes is not None else 0.25,
                )
            )
        return tuple(devices)

    @staticmethod
    def _parse_accelerators(
        value: object,
        evidence: list[tuple[str, ScalarValue, float]],
    ) -> tuple[Accelerator, ...]:
        accelerators: list[Accelerator] = []
        for index, item in enumerate(_collection(value)):
            name = _text(item.get("Name"))
            if name is None:
                continue
            memory_bytes = _integer(item.get("AdapterRam"))
            accelerators.append(
                Accelerator(
                    name=name,
                    kind="GPU",
                    memory_bytes=memory_bytes,
                    driver_version=_text(item.get("DriverVersion")),
                )
            )
            evidence.append((f"gpu.{index}.name", name, 1.0))
            evidence.append(
                (
                    f"gpu.{index}.memory_bytes",
                    memory_bytes,
                    1.0 if memory_bytes is not None else 0.25,
                )
            )
        return tuple(accelerators)

    @staticmethod
    def _parse_network(
        value: object,
        evidence: list[tuple[str, ScalarValue, float]],
    ) -> tuple[str, ...]:
        names: list[str] = []
        for index, item in enumerate(_collection(value)):
            name = _text(item.get("Name"))
            if name is None:
                continue
            names.append(name)
            evidence.append((f"network.{index}.name", name, 1.0))
        return tuple(names)
