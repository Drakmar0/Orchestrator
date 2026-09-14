"""Bounded Windows software inventory and executable runtime discovery."""

import json
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import NamedTuple

from orchestrator.contracts.discovery import (
    DiscoveryEvidence,
    RuntimeObservation,
    RuntimeSnapshot,
    SoftwareProduct,
    SoftwareSnapshot,
)
from orchestrator.discovery.ports import CollectorFailure
from orchestrator.infrastructure.discovery.runner import (
    CommandOutputLimitError,
    CommandSpec,
    CommandTimeoutError,
    DiscoveryCommandRunner,
)


_SOFTWARE_SCRIPT = """
$ErrorActionPreference = 'Stop'
$paths = @(
    'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall',
    'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall'
)
$products = @(foreach ($path in $paths) {
    Get-ItemProperty -Path "$path\\*" -ErrorAction SilentlyContinue |
        Where-Object { $null -ne $_.DisplayName } |
        ForEach-Object {
            [ordered]@{
                Name = $_.DisplayName
                Version = $_.DisplayVersion
                Publisher = $_.Publisher
                InstallLocation = $_.InstallLocation
            }
        }
})
ConvertTo-Json -InputObject @($products | Sort-Object Name | Select-Object -First 512) -Compress -Depth 3
""".strip()

WINDOWS_SOFTWARE_ARGUMENTS = (
    "-NoLogo",
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    _SOFTWARE_SCRIPT,
)
WINDOWS_SOFTWARE_COMMAND = CommandSpec(
    "powershell.exe",
    WINDOWS_SOFTWARE_ARGUMENTS,
    10.0,
)


class RuntimeDefinition(NamedTuple):
    display_name: str
    executable: str
    command_id: str
    command: CommandSpec


RUNTIME_DEFINITIONS = (
    RuntimeDefinition(
        "Python",
        "python",
        "runtime-python-version",
        CommandSpec("python", ("--version",), 2.0),
    ),
    RuntimeDefinition(
        "Git",
        "git",
        "runtime-git-version",
        CommandSpec("git", ("--version",), 2.0),
    ),
    RuntimeDefinition(
        "Node.js",
        "node",
        "runtime-node-version",
        CommandSpec("node", ("--version",), 2.0),
    ),
    RuntimeDefinition(
        "npm",
        "npm",
        "runtime-npm-version",
        CommandSpec("npm", ("--version",), 2.0),
    ),
    RuntimeDefinition(
        "PowerShell",
        "powershell",
        "runtime-powershell-version",
        CommandSpec(
            "powershell.exe",
            (
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "$PSVersionTable.PSVersion.ToString()",
            ),
            2.0,
        ),
    ),
    RuntimeDefinition(
        "VS Code",
        "code",
        "runtime-vscode-version",
        CommandSpec("code", ("--version",), 2.0),
    ),
    RuntimeDefinition(
        "Docker",
        "docker",
        "runtime-docker-version",
        CommandSpec("docker", ("--version",), 2.0),
    ),
)

Clock = Callable[[], datetime]
Which = Callable[[str], str | None]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    printable = "".join(character for character in value if character.isprintable())
    normalized = printable.strip()[:512]
    return normalized or None


class WindowsSoftwareCollector:
    name = "software"

    def __init__(
        self,
        runner: DiscoveryCommandRunner,
        *,
        clock: Clock = _utc_now,
    ) -> None:
        self._runner = runner
        self._clock = clock

    def collect(self) -> SoftwareSnapshot:
        try:
            result = self._runner.run(
                "windows-software",
                WINDOWS_SOFTWARE_ARGUMENTS,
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
        if not isinstance(document, list):
            raise CollectorFailure(self.name, "INVALID_OUTPUT")

        products: list[SoftwareProduct] = []
        for item in document[:512]:
            if not isinstance(item, dict):
                continue
            name = _text(item.get("Name"))
            if name is None:
                continue
            products.append(
                SoftwareProduct(
                    name=name,
                    version=_text(item.get("Version")),
                    publisher=_text(item.get("Publisher")),
                    install_location=_text(item.get("InstallLocation")),
                )
            )

        collected_at = self._clock().astimezone(timezone.utc)
        evidence = (
            DiscoveryEvidence(
                source="registry.uninstall.product_count",
                collector=self.name,
                timestamp=collected_at,
                method="powershell-registry",
                confidence=1.0,
                normalized_value=len(products),
            ),
        )
        return SoftwareSnapshot(
            collected_at=collected_at,
            products=tuple(products),
            evidence=evidence,
        )


class WindowsRuntimeCollector:
    name = "runtime"

    def __init__(
        self,
        which: Which,
        runner: DiscoveryCommandRunner,
        *,
        clock: Clock = _utc_now,
    ) -> None:
        self._which = which
        self._runner = runner
        self._clock = clock

    def collect(self) -> RuntimeSnapshot:
        collected_at = self._clock().astimezone(timezone.utc)
        runtimes: list[RuntimeObservation] = []
        all_evidence: list[DiscoveryEvidence] = []
        for definition in RUNTIME_DEFINITIONS:
            path = _text(self._which(definition.executable))
            available = path is not None
            evidence: list[DiscoveryEvidence] = [
                DiscoveryEvidence(
                    source=f"runtime.{definition.executable}.available",
                    collector=self.name,
                    timestamp=collected_at,
                    method="shutil.which",
                    confidence=1.0,
                    normalized_value=available,
                )
            ]
            version = self._version(definition) if available else None
            if available:
                evidence.append(
                    DiscoveryEvidence(
                        source=f"runtime.{definition.executable}.version",
                        collector=self.name,
                        timestamp=collected_at,
                        method="fixed-version-command",
                        confidence=1.0 if version is not None else 0.25,
                        normalized_value=version,
                    )
                )
            observation = RuntimeObservation(
                name=definition.display_name,
                path=path,
                version=version,
                architecture=None,
                available=available,
                evidence=tuple(evidence),
            )
            runtimes.append(observation)
            all_evidence.extend(evidence)
        return RuntimeSnapshot(
            collected_at=collected_at,
            runtimes=tuple(runtimes),
            evidence=tuple(all_evidence),
        )

    def _version(self, definition: RuntimeDefinition) -> str | None:
        try:
            result = self._runner.run(
                definition.command_id,
                definition.command.arguments,
            )
        except (FileNotFoundError, CommandTimeoutError, CommandOutputLimitError):
            return None
        if result.returncode != 0:
            return None
        first_line = result.stdout.splitlines()[0] if result.stdout else ""
        return _text(first_line)
