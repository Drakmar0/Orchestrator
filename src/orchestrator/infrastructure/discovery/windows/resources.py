"""Bounded Windows resource observation through a fixed CIM query."""

import json
from collections.abc import Callable
from datetime import datetime, timezone

from orchestrator.contracts.discovery import (
    DiscoveryEvidence,
    ResourceMetric,
    ResourceSnapshot,
)
from orchestrator.discovery.ports import CollectorFailure
from orchestrator.infrastructure.discovery.runner import (
    CommandOutputLimitError,
    CommandSpec,
    CommandTimeoutError,
    DiscoveryCommandRunner,
)


_RESOURCE_SCRIPT = """
$ErrorActionPreference = 'Stop'
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$os = Get-CimInstance Win32_OperatingSystem | Select-Object -First 1
$diskFree = @(
    Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' |
        ForEach-Object { $_.FreeSpace }
)
$battery = Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue |
    Select-Object -First 1
$gpu = @(
    Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine `
        -ErrorAction SilentlyContinue |
        ForEach-Object { $_.UtilizationPercentage }
)
[ordered]@{
    CpuLoadPercent = $cpu.LoadPercentage
    MemoryAvailableBytes = [long]$os.FreePhysicalMemory * 1024
    DiskFreeBytes = [long](($diskFree | Measure-Object -Sum).Sum)
    BatteryPercent = $battery.EstimatedChargeRemaining
    GpuLoadPercent = if ($gpu.Count -gt 0) {
        ($gpu | Measure-Object -Maximum).Maximum
    } else {
        $null
    }
} | ConvertTo-Json -Compress
""".strip()

WINDOWS_RESOURCE_ARGUMENTS = (
    "-NoLogo",
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    _RESOURCE_SCRIPT,
)
WINDOWS_RESOURCE_COMMAND = CommandSpec(
    "powershell.exe",
    WINDOWS_RESOURCE_ARGUMENTS,
    10.0,
)

Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class WindowsResourceCollector:
    name = "resources"

    def __init__(
        self,
        runner: DiscoveryCommandRunner,
        *,
        clock: Clock = _utc_now,
    ) -> None:
        self._runner = runner
        self._clock = clock

    def collect(self) -> ResourceSnapshot:
        try:
            result = self._runner.run(
                "windows-resources",
                WINDOWS_RESOURCE_ARGUMENTS,
            )
        except FileNotFoundError:
            raise CollectorFailure(self.name, "COMMAND_UNAVAILABLE") from None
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

        definitions = (
            ("cpu.load_percent", "CpuLoadPercent", "%", True),
            ("memory.available_bytes", "MemoryAvailableBytes", "bytes", False),
            ("disk.free_bytes", "DiskFreeBytes", "bytes", False),
            ("battery.percent", "BatteryPercent", "%", True),
            ("gpu.load_percent", "GpuLoadPercent", "%", True),
        )
        collected_at = self._clock().astimezone(timezone.utc)
        metrics: list[ResourceMetric] = []
        all_evidence: list[DiscoveryEvidence] = []
        for name, source, unit, percentage in definitions:
            value = self._value(document.get(source), percentage=percentage)
            available = value is not None
            evidence = (
                DiscoveryEvidence(
                    source=source,
                    collector=self.name,
                    timestamp=collected_at,
                    method="powershell-cim",
                    confidence=1.0 if available else 0.25,
                    normalized_value=value,
                ),
            )
            metrics.append(
                ResourceMetric(
                    name=name,
                    value=value,
                    unit=unit,
                    available=available,
                    evidence=evidence,
                )
            )
            all_evidence.extend(evidence)

        return ResourceSnapshot(
            collected_at=collected_at,
            metrics=tuple(metrics),
            evidence=tuple(all_evidence),
        )

    def _value(
        self,
        value: object,
        *,
        percentage: bool,
    ) -> int | float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise CollectorFailure(self.name, "INVALID_OUTPUT")
        if value < 0 or (percentage and value > 100):
            raise CollectorFailure(self.name, "INVALID_OUTPUT")
        return value
