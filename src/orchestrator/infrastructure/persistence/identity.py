"""Persistent system identity with integrity validation."""

import hashlib
import hmac
import json
from pathlib import Path

from pydantic import ValidationError

from orchestrator.contracts.identity import Identity, IdentityType
from orchestrator.infrastructure.persistence.atomic_json import AtomicJsonStore


class IdentityIntegrityError(ValueError):
    """Raised when a persisted system identity fails integrity validation."""


def _canonical_payload(payload: object) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _digest(payload: object) -> str:
    return "sha256:" + hashlib.sha256(_canonical_payload(payload)).hexdigest()


class SystemIdentityRepository:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._store = AtomicJsonStore(path)

    def load_or_create(self, name: str, owner: str) -> Identity:
        if self._path.exists():
            return self._load()

        identity = Identity(
            identity_type=IdentityType.SYSTEM,
            name=name,
            owner=owner,
            origin="local",
            trust_level=100,
            status="ACTIVE",
            provenance={"source": "bootstrap"},
        )
        payload = identity.model_dump(mode="json")
        self._store.write(
            {
                "schema_version": 1,
                "payload": payload,
                "digest": _digest(payload),
            }
        )
        return identity

    def _load(self) -> Identity:
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(document, dict):
                raise TypeError("identity envelope must be an object")
            if set(document) != {"schema_version", "payload", "digest"}:
                raise ValueError("identity envelope has invalid structure")
            if document["schema_version"] != 1:
                raise ValueError("identity schema version is unsupported")

            payload = document["payload"]
            stored_digest = document["digest"]
            if not isinstance(payload, dict) or not isinstance(stored_digest, str):
                raise TypeError("identity envelope values have invalid types")
            if not hmac.compare_digest(stored_digest, _digest(payload)):
                raise ValueError("identity digest does not match")

            identity = Identity.model_validate(payload)
            if identity.identity_type is not IdentityType.SYSTEM:
                raise ValueError("persisted identity is not a system identity")
            return identity
        except (
            OSError,
            UnicodeError,
            json.JSONDecodeError,
            TypeError,
            ValueError,
            ValidationError,
        ) as exc:
            raise IdentityIntegrityError(
                "persisted system identity failed integrity validation"
            ) from exc
