"""Operational schema revision reader port."""

from __future__ import annotations

from typing import Protocol


class SchemaRevisionReader(Protocol):
    """Observe every current Alembic head without opening a migration."""

    def current_revision(self) -> tuple[str, ...]: ...
