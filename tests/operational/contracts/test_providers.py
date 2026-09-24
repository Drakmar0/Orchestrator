"""RED tests for Task 17, Phase A: executable provider contracts.

The production module ``orchestrator.operational.contracts.providers`` does
not exist during the RED phase, so it is resolved lazily inside test
execution via ``importlib.import_module``. Every test item must fail with
``ModuleNotFoundError`` until Phase A Step 2 implements the contract.
"""

from __future__ import annotations

import contextlib
import dataclasses
import importlib
import pathlib
from pathlib import Path
from typing import Any, get_type_hints
from unittest import mock
from uuid import UUID

import pytest

PROVIDERS_MODULE = "orchestrator.operational.contracts.providers"

# Closed Task-17 contract literals.
EXPECTED_ALL = ("ProviderKind", "ProviderHandle")
EXPECTED_MEMBERS = (
    ("EXECUTABLE", "executable"),
    ("CMD_WRAPPER", "cmd_wrapper"),
)
EXPECTED_FIELD_NAMES = (
    "worker_id",
    "provider_reference",
    "executable_path",
    "provider_kind",
)

WORKER_ID = UUID("00000000-0000-0000-0000-000000000701")
OTHER_WORKER_ID = UUID("00000000-0000-0000-0000-000000000702")
PROVIDER_REFERENCE = "sha256:" + "a" * 64

# Concrete absolute Windows paths built with Path. None of them needs to
# exist on disk; construction must never consult the filesystem.
EXECUTABLE_PATH = Path("C:\\Orchestrator\\bin\\probe.exe")
CMD_WRAPPER_PATH = Path("C:\\Orchestrator\\bin\\wrapper.cmd")
TRAVERSAL_PATH = Path("C:\\Orchestrator\\bin\\..\\probe.exe")
RELATIVE_PATH = Path("tools\\probe.exe")

# Filesystem-touching pathlib methods that ProviderHandle construction
# must never invoke.
FORBIDDEN_PATH_METHODS = (
    "resolve",
    "exists",
    "is_file",
    "is_dir",
    "is_symlink",
    "stat",
    "lstat",
)


def providers_module() -> Any:
    """Resolve the production module lazily so RED fails during execution."""
    return importlib.import_module(PROVIDERS_MODULE)


def _kind_type() -> type:
    return providers_module().ProviderKind


def _handle_type() -> type:
    return providers_module().ProviderHandle


def _handle(**overrides: object) -> Any:
    fields: dict[str, object] = {
        "worker_id": WORKER_ID,
        "provider_reference": PROVIDER_REFERENCE,
        "executable_path": EXECUTABLE_PATH,
        "provider_kind": _kind_type().EXECUTABLE,
    }
    fields.update(overrides)
    return _handle_type()(**fields)


# ---------------------------------------------------------------------------
# Module surface
# ---------------------------------------------------------------------------


def test_module_exports_exact_public_surface() -> None:
    module = providers_module()
    assert module.__all__ == EXPECTED_ALL
    for name in EXPECTED_ALL:
        assert hasattr(module, name), name


# ---------------------------------------------------------------------------
# ProviderKind
# ---------------------------------------------------------------------------


def test_provider_kind_declares_exact_members_in_order() -> None:
    kind = _kind_type()
    assert tuple(kind) == (kind.EXECUTABLE, kind.CMD_WRAPPER)
    assert tuple((member.name, member.value) for member in kind) == EXPECTED_MEMBERS


def test_provider_kind_has_no_aliases_or_extra_members() -> None:
    kind = _kind_type()
    assert len(kind) == 2
    assert tuple(kind.__members__) == ("EXECUTABLE", "CMD_WRAPPER")
    assert kind.EXECUTABLE.value == "executable"
    assert kind.CMD_WRAPPER.value == "cmd_wrapper"


# ---------------------------------------------------------------------------
# ProviderHandle shape
# ---------------------------------------------------------------------------


def test_provider_handle_is_a_dataclass() -> None:
    assert dataclasses.is_dataclass(_handle_type())


def test_provider_handle_is_frozen() -> None:
    handle = _handle()
    with pytest.raises(dataclasses.FrozenInstanceError):
        handle.worker_id = OTHER_WORKER_ID  # type: ignore[misc]


def test_provider_handle_is_slotted_without_dict() -> None:
    cls = _handle_type()
    handle = _handle()
    assert getattr(cls, "__slots__", None) == EXPECTED_FIELD_NAMES
    assert not hasattr(handle, "__dict__")


def test_provider_handle_field_names_and_order_are_exact() -> None:
    fields = dataclasses.fields(_handle_type())
    assert tuple(field.name for field in fields) == EXPECTED_FIELD_NAMES


def test_provider_handle_declared_type_hints_are_exact() -> None:
    hints = get_type_hints(_handle_type())
    assert hints == {
        "worker_id": UUID,
        "provider_reference": str,
        "executable_path": Path,
        "provider_kind": _kind_type(),
    }


# ---------------------------------------------------------------------------
# Valid instances
# ---------------------------------------------------------------------------


def test_valid_executable_provider_accepts_concrete_windows_path() -> None:
    path = Path("C:\\Orchestrator\\bin\\probe.exe")
    handle = _handle(executable_path=path, provider_kind=_kind_type().EXECUTABLE)
    # The platform-specific concrete Path subclass must satisfy isinstance.
    assert isinstance(handle.executable_path, Path)
    assert handle.executable_path == path
    assert handle.worker_id == WORKER_ID
    assert handle.provider_reference == PROVIDER_REFERENCE
    assert handle.provider_kind is _kind_type().EXECUTABLE


def test_valid_cmd_wrapper_provider_handle() -> None:
    handle = _handle(
        executable_path=CMD_WRAPPER_PATH,
        provider_kind=_kind_type().CMD_WRAPPER,
    )
    assert isinstance(handle.executable_path, Path)
    assert handle.executable_path == CMD_WRAPPER_PATH
    assert handle.provider_kind is _kind_type().CMD_WRAPPER


def test_equivalent_handles_compare_equal() -> None:
    first = _handle()
    second = _handle()
    assert first == second
    assert _handle(worker_id=OTHER_WORKER_ID) != first
    assert _handle(provider_reference="sha256:" + "b" * 64) != first
    assert _handle(executable_path=CMD_WRAPPER_PATH) != first


def test_handle_is_hashable() -> None:
    handle = _handle()
    assert isinstance(hash(handle), int)
    assert len({handle, _handle()}) == 1


# ---------------------------------------------------------------------------
# Exact validation
# ---------------------------------------------------------------------------


def test_worker_id_must_be_uuid() -> None:
    with pytest.raises(TypeError) as excinfo:
        _handle(worker_id="00000000-0000-0000-0000-000000000701")
    assert str(excinfo.value) == "provider worker_id must be UUID"


def test_provider_reference_must_be_str() -> None:
    with pytest.raises(TypeError) as excinfo:
        _handle(provider_reference=123)
    assert str(excinfo.value) == "provider_reference must be str"


def test_provider_reference_must_be_non_empty() -> None:
    with pytest.raises(ValueError) as excinfo:
        _handle(provider_reference="")
    assert str(excinfo.value) == "provider_reference must be non-empty"


def test_whitespace_only_provider_reference_is_preserved_verbatim() -> None:
    handle = _handle(provider_reference="   ")
    assert handle.provider_reference == "   "


def test_executable_path_must_be_path() -> None:
    with pytest.raises(TypeError) as excinfo:
        _handle(executable_path="C:\\Orchestrator\\bin\\probe.exe")
    assert str(excinfo.value) == "provider executable_path must be Path"


def test_executable_path_must_be_absolute() -> None:
    assert not RELATIVE_PATH.is_absolute()
    with pytest.raises(ValueError) as excinfo:
        _handle(executable_path=RELATIVE_PATH)
    assert str(excinfo.value) == "provider executable_path must be absolute"


def test_executable_path_must_not_contain_parent_traversal() -> None:
    assert TRAVERSAL_PATH.is_absolute()
    assert ".." in TRAVERSAL_PATH.parts
    with pytest.raises(ValueError) as excinfo:
        _handle(executable_path=TRAVERSAL_PATH)
    expected = "provider executable_path must not contain parent traversal"
    assert str(excinfo.value) == expected


def test_provider_kind_must_be_provider_kind() -> None:
    with pytest.raises(TypeError) as excinfo:
        _handle(provider_kind="executable")
    assert str(excinfo.value) == "provider_kind must be ProviderKind"


# ---------------------------------------------------------------------------
# No filesystem access or normalization
# ---------------------------------------------------------------------------


def test_construction_does_not_access_filesystem() -> None:
    def forbidden(name: str) -> Any:
        def _raise(*args: object, **kwargs: object) -> object:
            raise AssertionError(
                f"ProviderHandle construction must not call Path.{name}",
            )

        return _raise

    # Scoped patching: restored as soon as construction returns or raises,
    # so pytest's own failure reporting is never affected.
    with contextlib.ExitStack() as stack:
        for method in FORBIDDEN_PATH_METHODS:
            stack.enter_context(
                mock.patch.object(pathlib.Path, method, forbidden(method)),
            )
        handle = _handle()

    assert handle.executable_path == EXECUTABLE_PATH
    assert handle.executable_path.parts == EXECUTABLE_PATH.parts


def test_construction_preserves_path_without_normalization() -> None:
    # The exact supplied Path value must survive construction. A trailing
    # dot survives pathlib's own parser but would be stripped by Win32
    # canonicalization (resolve/normpath), so it pins "no normalization".
    path = Path("C:\\Orchestrator\\bin\\probe.exe.")
    handle = _handle(
        executable_path=path,
        provider_reference="unrelated://provider/reference",
    )
    assert path.is_absolute()
    assert ".." not in path.parts
    assert handle.executable_path == path
    assert handle.executable_path.parts == path.parts
    assert str(handle.executable_path) == str(path)


