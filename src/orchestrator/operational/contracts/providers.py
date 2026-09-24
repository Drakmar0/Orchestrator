"""Executable provider kind and handle contracts for the safe probe runner."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from uuid import UUID

__all__ = (
    "ProviderKind",
    "ProviderHandle",
)


class ProviderKind(StrEnum):
    EXECUTABLE = "executable"
    CMD_WRAPPER = "cmd_wrapper"


@dataclass(frozen=True, slots=True)
class ProviderHandle:
    worker_id: UUID
    provider_reference: str
    executable_path: Path
    provider_kind: ProviderKind

    def __post_init__(self) -> None:
        if type(self.worker_id) is not UUID:
            raise TypeError("provider worker_id must be UUID")

        if type(self.provider_reference) is not str:
            raise TypeError("provider_reference must be str")

        if self.provider_reference == "":
            raise ValueError("provider_reference must be non-empty")

        if not isinstance(self.executable_path, Path):
            raise TypeError("provider executable_path must be Path")

        if not self.executable_path.is_absolute():
            raise ValueError("provider executable_path must be absolute")

        if ".." in self.executable_path.parts:
            raise ValueError(
                "provider executable_path must not contain parent traversal",
            )

        if type(self.provider_kind) is not ProviderKind:
            raise TypeError("provider_kind must be ProviderKind")
