"""Operational schema revision reader port."""

from __future__ import annotations

from typing import Protocol


class SchemaRevisionReader(Protocol):
    """Read the current Alembic schema revision without opening a migration."""

    def current_revision(self) -> str: ...
