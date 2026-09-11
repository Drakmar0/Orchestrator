"""Privacy-preserving Windows environment discovery."""

import locale
import platform
import socket
import sys
from collections.abc import Callable
from datetime import datetime, timezone

from orchestrator.contracts.discovery import (
    DiscoveryEvidence,
    EnvironmentSnapshot,
)


PlatformSupplier = Callable[[], tuple[str, str, str, str]]
OptionalTextSupplier = Callable[[], str | None]
PythonSupplier = Callable[[], tuple[str, str]]
Clock = Callable[[], datetime]


def _platform_values() -> tuple[str, str, str, str]:
    return (
        platform.system(),
        platform.version(),
        platform.machine(),
        socket.gethostname(),
    )


def _locale_name() -> str | None:
    language, encoding = locale.getlocale()
    if language is None:
        return encoding
    if encoding is None:
        return language
    return f"{language}.{encoding}"


def _timezone_name() -> str | None:
    return datetime.now().astimezone().tzname()


def _python_values() -> tuple[str, str]:
    return sys.version.split()[0], platform.architecture()[0]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize(value: str) -> str:
    printable = "".join(
        character for character in value if character.isprintable()
    )
    return printable.strip()[:256]


def _normalize_optional(value: str | None) -> str | None:
    return None if value is None else _normalize(value)


class WindowsEnvironmentCollector:
    name = "environment"

    def __init__(
        self,
        *,
        platform_supplier: PlatformSupplier = _platform_values,
        locale_supplier: OptionalTextSupplier = _locale_name,
        timezone_supplier: OptionalTextSupplier = _timezone_name,
        python_supplier: PythonSupplier = _python_values,
        clock: Clock = _utc_now,
    ) -> None:
        self._platform_supplier = platform_supplier
        self._locale_supplier = locale_supplier
        self._timezone_supplier = timezone_supplier
        self._python_supplier = python_supplier
        self._clock = clock

    def collect(self) -> EnvironmentSnapshot:
        os_name, os_version, architecture, hostname = self._platform_supplier()
        python_version, process_architecture = self._python_supplier()
        collected_at = self._clock().astimezone(timezone.utc)
        values: tuple[tuple[str, str | None], ...] = (
            ("locale", _normalize_optional(self._locale_supplier())),
            ("platform.architecture", _normalize(process_architecture)),
            ("platform.machine", _normalize(architecture)),
            ("platform.system", _normalize(os_name)),
            ("platform.version", _normalize(os_version)),
            ("python.version", _normalize(python_version)),
            ("socket.hostname", _normalize(hostname)),
            ("timezone", _normalize_optional(self._timezone_supplier())),
        )
        evidence = tuple(
            DiscoveryEvidence(
                source=source,
                collector=self.name,
                timestamp=collected_at,
                method="python-stdlib",
                confidence=1.0 if value is not None else 0.0,
                normalized_value=value,
            )
            for source, value in values
        )
        normalized = dict(values)
        return EnvironmentSnapshot(
            collected_at=collected_at,
            os_name=normalized["platform.system"] or "",
            os_version=normalized["platform.version"] or "",
            architecture=normalized["platform.machine"] or "",
            hostname=normalized["socket.hostname"] or "",
            locale=normalized["locale"],
            timezone=normalized["timezone"],
            python_version=normalized["python.version"] or "",
            process_architecture=normalized["platform.architecture"] or "",
            evidence=evidence,
        )
