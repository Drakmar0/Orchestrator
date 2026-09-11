import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from orchestrator.contracts.identity import IdentityType
from orchestrator.infrastructure.persistence.atomic_json import AtomicJsonStore
from orchestrator.infrastructure.persistence.identity import (
    IdentityIntegrityError,
    SystemIdentityRepository,
)


def test_system_identity_is_reused_across_repository_instances(
    tmp_path: Path,
) -> None:
    path = tmp_path / "system-identity.json"

    first = SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")
    second = SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")

    assert first.identity_id == second.identity_id
    assert first.identity_type is IdentityType.SYSTEM
    assert first.name == "Orchestrator"
    assert first.owner == "owner"


def test_atomic_store_writes_canonical_json_and_cleans_temporary_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.json"

    AtomicJsonStore(path).write({"z": 1, "a": {"b": True}})

    assert path.read_text(encoding="utf-8") == '{"a":{"b":true},"z":1}'
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_store_preserves_target_when_replace_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "state.json"
    path.write_text('{"original":true}', encoding="utf-8")

    def fail_replace(source: Path, target: Path) -> None:
        raise OSError("injected replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(OSError, match="injected replace failure"):
        AtomicJsonStore(path).write({"replacement": True})

    assert path.read_text(encoding="utf-8") == '{"original":true}'
    assert list(tmp_path.iterdir()) == [path]


def test_corrupt_identity_is_not_regenerated(tmp_path: Path) -> None:
    path = tmp_path / "system-identity.json"
    original = SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")
    document = json.loads(path.read_text(encoding="utf-8"))
    document["payload"]["name"] = "tampered"
    path.write_text(json.dumps(document), encoding="utf-8")
    corrupted_contents = path.read_text(encoding="utf-8")

    with pytest.raises(IdentityIntegrityError):
        SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")

    assert path.read_text(encoding="utf-8") == corrupted_contents
    assert str(original.identity_id) in corrupted_contents


@pytest.mark.parametrize(
    ("mutate", "resign_payload"),
    [
        (lambda document: document.update(schema_version=2), False),
        (lambda document: document.pop("digest"), False),
        (lambda document: document["payload"].update(trust_level=101), True),
        (lambda document: document["payload"].update(identity_type="WORKER"), True),
    ],
    ids=["schema", "structure", "payload", "identity-type"],
)
def test_invalid_existing_identity_fails_integrity_checks(
    tmp_path: Path,
    mutate: Callable[[dict[str, object]], object],
    resign_payload: bool,
) -> None:
    path = tmp_path / "system-identity.json"
    SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")
    document = json.loads(path.read_text(encoding="utf-8"))
    mutate(document)
    if resign_payload:
        canonical_payload = json.dumps(
            document["payload"],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        document["digest"] = (
            "sha256:" + hashlib.sha256(canonical_payload).hexdigest()
        )
    path.write_text(json.dumps(document), encoding="utf-8")
    corrupted_contents = path.read_text(encoding="utf-8")

    with pytest.raises(IdentityIntegrityError):
        SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")

    assert path.read_text(encoding="utf-8") == corrupted_contents


def test_malformed_existing_identity_fails_without_exposing_contents(
    tmp_path: Path,
) -> None:
    path = tmp_path / "system-identity.json"
    sensitive_contents = "not-json-private-value"
    path.write_text(sensitive_contents, encoding="utf-8")

    with pytest.raises(IdentityIntegrityError) as captured:
        SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")

    assert sensitive_contents not in str(captured.value)
    assert path.read_text(encoding="utf-8") == sensitive_contents
