"""Atomic JSON persistence for local runtime state."""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4


class AtomicJsonStore:
    def __init__(self, path: Path) -> None:
        self._path = path

    def write(self, document: Mapping[str, object]) -> None:
        serialized = json.dumps(
            document,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        temporary_path = self._path.with_name(
            f".{self._path.name}.{uuid4().hex}.tmp"
        )

        try:
            with temporary_path.open("x", encoding="utf-8", newline="") as stream:
                stream.write(serialized)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, self._path)
        finally:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
