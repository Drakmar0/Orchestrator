"""Minimal probe environment policy (Task 16).

Public surface is exactly ``EnvironmentEntry``, ``ProbeConfigurationError``,
``MinimalProbeEnvironmentPolicy`` and ``WINDOWS_PROBE_ENVIRONMENT``. The
module builds an immutable tuple of requested environment entries exclusively
from an injected host mapping; it never reads the process-global environment
and never exposes a converter to mutable mappings.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

__all__ = (
    "EnvironmentEntry",
    "ProbeConfigurationError",
    "MinimalProbeEnvironmentPolicy",
    "WINDOWS_PROBE_ENVIRONMENT",
)

WINDOWS_PROBE_ENVIRONMENT: tuple[str, ...] = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "PATHEXT",
)


class ProbeConfigurationError(ValueError):
    """The requested probe environment configuration is invalid."""


@dataclass(frozen=True, slots=True)
class EnvironmentEntry:
    name: str
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise TypeError("environment entry name must be str")
        if not isinstance(self.value, str):
            raise TypeError("environment entry value must be str")
        if self.name == "":
            raise ValueError("environment entry name must be non-empty")


class MinimalProbeEnvironmentPolicy:
    """Selects requested allowlisted variables from an injected host mapping."""

    def build(
        self,
        host: Mapping[str, str],
        required_names: tuple[str, ...],
    ) -> tuple[EnvironmentEntry, ...]:
        if required_names == ():
            return ()

        canonical_requests = dict.fromkeys(
            required_name.upper() for required_name in required_names
        )
        for canonical_name in canonical_requests:
            if canonical_name not in WINDOWS_PROBE_ENVIRONMENT:
                raise ProbeConfigurationError(
                    "probe environment variable not allowed: "
                    + canonical_name
                )

        entries: list[EnvironmentEntry] = []
        for canonical_name in WINDOWS_PROBE_ENVIRONMENT:
            if canonical_name not in canonical_requests:
                continue
            matches = [
                host_key
                for host_key in host
                if host_key.upper() == canonical_name
            ]
            if not matches:
                raise ProbeConfigurationError(
                    "required probe environment variable missing: "
                    + canonical_name
                )
            if len(matches) > 1:
                raise ProbeConfigurationError(
                    "ambiguous probe environment variable: " + canonical_name
                )
            entries.append(
                EnvironmentEntry(
                    name=canonical_name,
                    value=host[matches[0]],
                )
            )
        return tuple(entries)
