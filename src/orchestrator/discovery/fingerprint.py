"""Deterministic device fingerprint evidence."""

import hashlib
import json
from collections.abc import Mapping

from orchestrator.contracts.security import ScalarValue


def build_device_fingerprint(
    *,
    stable_signals: Mapping[str, ScalarValue],
) -> str:
    canonical = json.dumps(
        dict(stable_signals),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()
