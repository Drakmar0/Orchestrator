"""RED tests for Task 16: minimal probe environment policy.

The production module ``orchestrator.operational.probe_environment`` does not
exist during the RED phase, so it is resolved lazily inside test execution.
Every test must fail with ModuleNotFoundError until GREEN implements the
policy.
"""

from __future__ import annotations

import collections.abc
import dataclasses
import importlib
import inspect
from typing import Any, get_args, get_origin, get_type_hints

import pytest

PROBE_ENVIRONMENT_MODULE = "orchestrator.operational.probe_environment"

# Closed contract literal: the canonical Windows allowlist and output order.
CANONICAL_ORDER = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "PATHEXT",
)

APPROVED_PUBLIC_SYMBOLS = (
    "EnvironmentEntry",
    "ProbeConfigurationError",
    "MinimalProbeEnvironmentPolicy",
    "WINDOWS_PROBE_ENVIRONMENT",
)

FORBIDDEN_CONVERTER_NAMES = (
    "to_dict",
    "as_env",
    "build_dict",
    "subprocess_environment",
)


def probe_environment_module() -> Any:
    """Resolve the production module lazily so RED fails during execution."""
    return importlib.import_module(PROBE_ENVIRONMENT_MODULE)


def _entry_type() -> type:
    return probe_environment_module().EnvironmentEntry


def _entry(name: str, value: str) -> Any:
    return _entry_type()(name=name, value=value)


def _error_type() -> type[Exception]:
    return probe_environment_module().ProbeConfigurationError


def _policy_type() -> type:
    return probe_environment_module().MinimalProbeEnvironmentPolicy


def _build() -> Any:
    policy = _policy_type()()
    return policy.build


def _allowlist() -> tuple[str, ...]:
    return probe_environment_module().WINDOWS_PROBE_ENVIRONMENT


# ---------------------------------------------------------------------------
# EnvironmentEntry
# ---------------------------------------------------------------------------


def test_environment_entry_is_a_dataclass() -> None:
    assert dataclasses.is_dataclass(_entry_type())


def test_environment_entry_is_frozen() -> None:
    entry = _entry("TEMP", "t")
    with pytest.raises(dataclasses.FrozenInstanceError):
        entry.value = "other"


def test_environment_entry_is_slotted() -> None:
    cls = _entry_type()
    entry = _entry("TEMP", "t")
    assert getattr(cls, "__slots__", None) == ("name", "value")
    assert not hasattr(entry, "__dict__")


def test_environment_entry_fields_are_exactly_name_then_value() -> None:
    assert [field.name for field in dataclasses.fields(_entry_type())] == [
        "name",
        "value",
    ]


def test_environment_entry_declared_type_hints_are_exactly_str() -> None:
    hints = get_type_hints(_entry_type())
    assert hints == {"name": str, "value": str}


def test_environment_entry_structurally_equal_values_compare_equal() -> None:
    assert _entry("TEMP", "t") == _entry("TEMP", "t")
    assert _entry("TEMP", "t") != _entry("TEMP", "other")


def test_environment_entry_name_must_be_str() -> None:
    cls = _entry_type()
    with pytest.raises(TypeError) as excinfo:
        cls(name=1, value="v")
    assert str(excinfo.value) == "environment entry name must be str"


def test_environment_entry_value_must_be_str() -> None:
    cls = _entry_type()
    with pytest.raises(TypeError) as excinfo:
        cls(name="TEMP", value=1)
    assert str(excinfo.value) == "environment entry value must be str"


def test_environment_entry_name_must_be_non_empty() -> None:
    cls = _entry_type()
    with pytest.raises(ValueError) as excinfo:
        cls(name="", value="v")
    assert type(excinfo.value) is ValueError
    assert str(excinfo.value) == "environment entry name must be non-empty"


def test_environment_entry_empty_value_is_preserved() -> None:
    entry = _entry("TEMP", "")
    assert entry.value == ""


def test_environment_entry_does_not_normalize_its_own_name() -> None:
    entry = _entry(" PaTh ", "v")
    assert entry.name == " PaTh "


# ---------------------------------------------------------------------------
# ProbeConfigurationError and allowlist
# ---------------------------------------------------------------------------


def test_probe_configuration_error_derives_from_value_error() -> None:
    assert issubclass(_error_type(), ValueError)


def test_windows_probe_environment_is_the_exact_ordered_tuple() -> None:
    allowlist = _allowlist()
    assert isinstance(allowlist, tuple)
    assert allowlist == CANONICAL_ORDER


# ---------------------------------------------------------------------------
# Empty request
# ---------------------------------------------------------------------------


def test_empty_request_returns_empty_tuple() -> None:
    build = _build()
    host = {"Path": "A", "PATH": "B", "HOME": "/home", "TEMP": "temp"}
    result = build(host, required_names=())
    assert result == ()
    assert isinstance(result, tuple)


# ---------------------------------------------------------------------------
# Request canonicalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "requested",
    ("Path", "PATH", "path"),
    ids=("request-Path", "request-PATH", "request-path"),
)
def test_requested_names_canonicalize_with_upper_only(requested: str) -> None:
    build = _build()
    result = build({"PATH": "p"}, required_names=(requested,))
    assert result == (_entry("PATH", "p"),)


def test_unpadded_request_is_not_trimmed() -> None:
    build = _build()
    with pytest.raises(_error_type()) as excinfo:
        build({"PATH": "p"}, required_names=(" PATH ",))
    assert str(excinfo.value) == "probe environment variable not allowed:  PATH "


# ---------------------------------------------------------------------------
# Duplicate requests
# ---------------------------------------------------------------------------


def test_duplicate_requests_collapse_to_one_entry() -> None:
    build = _build()
    result = build({"PATH": "p"}, required_names=("Path", "PATH", "path"))
    assert result == (_entry("PATH", "p"),)
    assert len(result) == 1


# ---------------------------------------------------------------------------
# Disallowed requests
# ---------------------------------------------------------------------------


def test_disallowed_request_raises_exact_message() -> None:
    build = _build()
    with pytest.raises(_error_type()) as excinfo:
        build({"HOME": "/home"}, required_names=("HOME",))
    assert str(excinfo.value) == "probe environment variable not allowed: HOME"


def test_disallowed_request_is_validated_before_host_resolution() -> None:
    build = _build()
    ambiguous_host = {"Path": "A", "PATH": "B"}
    with pytest.raises(_error_type()) as excinfo:
        build(ambiguous_host, required_names=("PATH", "HOME"))
    assert str(excinfo.value) == "probe environment variable not allowed: HOME"


# ---------------------------------------------------------------------------
# Host matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host_key",
    ("Path", "PATH", "path"),
    ids=("host-Path", "host-PATH", "host-path"),
)
def test_host_keys_match_case_insensitively_with_canonical_output(
    host_key: str,
) -> None:
    build = _build()
    result = build({host_key: "host-value"}, required_names=("PATH",))
    assert result == (_entry("PATH", "host-value"),)
    assert result[0].name == "PATH"


# ---------------------------------------------------------------------------
# Host collisions
# ---------------------------------------------------------------------------


def test_requested_host_collision_is_ambiguous() -> None:
    build = _build()
    with pytest.raises(_error_type()) as excinfo:
        build({"Path": "A", "PATH": "B"}, required_names=("PATH",))
    assert str(excinfo.value) == "ambiguous probe environment variable: PATH"


def test_equal_valued_host_collision_is_still_ambiguous() -> None:
    build = _build()
    with pytest.raises(_error_type()) as excinfo:
        build({"Path": "same", "PATH": "same"}, required_names=("PATH",))
    assert str(excinfo.value) == "ambiguous probe environment variable: PATH"


def test_unrequested_host_collision_does_not_fail_the_build() -> None:
    build = _build()
    result = build(
        {"Temp": "a", "TEMP": "b", "PATH": "p"},
        required_names=("PATH",),
    )
    assert result == (_entry("PATH", "p"),)


# ---------------------------------------------------------------------------
# Missing variables
# ---------------------------------------------------------------------------


def test_missing_allowlisted_request_raises_exact_message() -> None:
    build = _build()
    with pytest.raises(_error_type()) as excinfo:
        build({"PATH": "p"}, required_names=("PATH", "TEMP"))
    assert str(excinfo.value) == "required probe environment variable missing: TEMP"


def test_missing_error_is_distinct_from_disallowed_error() -> None:
    build = _build()
    with pytest.raises(_error_type()) as missing:
        build({}, required_names=("TEMP",))
    with pytest.raises(_error_type()) as not_allowed:
        build({}, required_names=("HOME",))
    assert str(missing.value) == "required probe environment variable missing: TEMP"
    assert str(not_allowed.value) == "probe environment variable not allowed: HOME"
    assert str(missing.value) != str(not_allowed.value)


# ---------------------------------------------------------------------------
# Values and filtering
# ---------------------------------------------------------------------------


def test_empty_host_value_is_present_and_preserved() -> None:
    build = _build()
    result = build({"TEMP": ""}, required_names=("TEMP",))
    assert result == (_entry("TEMP", ""),)
    assert result[0].value == ""


def test_unrequested_host_variables_are_omitted_and_absent_from_repr() -> None:
    build = _build()
    host = {
        "PATH": "requested-path-value",
        "SYSTEMROOT": "unrequested-systemroot-value",
        "TEMP": "unrequested-temp-value",
        "TOKEN": "secret-token-value",
        "API_KEY": "secret-api-key-value",
    }
    result = build(host, required_names=("PATH",))
    assert result == (_entry("PATH", "requested-path-value"),)
    text = repr(result)
    for omitted in (
        "unrequested-systemroot-value",
        "unrequested-temp-value",
        "secret-token-value",
        "secret-api-key-value",
    ):
        assert omitted not in text


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------


def test_output_order_follows_allowlist_order() -> None:
    build = _build()
    host_forward = {
        "PATHEXT": ".COM;.EXE",
        "TMP": "tmp-value",
        "TEMP": "temp-value",
        "WINDIR": "windir-value",
        "SYSTEMROOT": "sysroot-value",
        "PATH": "path-value",
    }
    host_reversed = dict(reversed(tuple(host_forward.items())))
    requested_forward = CANONICAL_ORDER
    requested_reversed = tuple(reversed(CANONICAL_ORDER))
    result_forward = build(host_forward, required_names=requested_forward)
    result_reversed = build(host_reversed, required_names=requested_reversed)
    assert [entry.name for entry in result_forward] == list(CANONICAL_ORDER)
    values = {entry.name: entry.value for entry in result_forward}
    assert values == {name: host_forward[name] for name in CANONICAL_ORDER}
    assert result_forward == result_reversed


# ---------------------------------------------------------------------------
# Global environment isolation
# ---------------------------------------------------------------------------


def test_global_environment_cannot_satisfy_a_missing_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEMP", "global-temp-value")
    monkeypatch.setenv("PATH", "global-path-value")
    build = _build()
    with pytest.raises(_error_type()) as excinfo:
        build({}, required_names=("TEMP",))
    assert str(excinfo.value) == "required probe environment variable missing: TEMP"
    assert build({}, required_names=()) == ()


def test_output_values_come_only_from_the_host_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "global-path-value")
    monkeypatch.setenv("SYSTEMROOT", "global-systemroot-value")
    monkeypatch.setenv("WINDIR", "global-windir-value")
    build = _build()
    result = build({"PATH": "host-path-value"}, required_names=("PATH",))
    assert result == (_entry("PATH", "host-path-value"),)
    text = repr(result)
    assert "global-path-value" not in text
    assert "global-systemroot-value" not in text
    assert "global-windir-value" not in text


# ---------------------------------------------------------------------------
# Immutability and determinism
# ---------------------------------------------------------------------------


def test_build_returns_an_immutable_tuple() -> None:
    build = _build()
    result = build({"PATH": "p"}, required_names=("PATH",))
    assert isinstance(result, tuple)
    for entry in result:
        with pytest.raises(dataclasses.FrozenInstanceError):
            entry.value = "mutated"


def test_equivalent_mappings_produce_structurally_equal_tuples() -> None:
    build = _build()
    first = build({"PATH": "p", "TEMP": "t"}, required_names=("PATH", "TEMP"))
    second = build({"TEMP": "t", "PATH": "p"}, required_names=("TEMP", "PATH"))
    assert isinstance(first, tuple)
    assert isinstance(second, tuple)
    assert first == second


# ---------------------------------------------------------------------------
# MinimalProbeEnvironmentPolicy build signature
# ---------------------------------------------------------------------------


def test_build_public_signature_and_declared_types() -> None:
    build = _policy_type().build
    signature = inspect.signature(build)
    parameters = list(signature.parameters.values())
    assert [parameter.name for parameter in parameters] == [
        "self",
        "host",
        "required_names",
    ]
    for parameter in parameters:
        assert parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert (
        signature.parameters["host"].default is inspect.Parameter.empty
    )
    assert (
        signature.parameters["required_names"].default
        is inspect.Parameter.empty
    )

    hints = get_type_hints(build)
    host_origin = get_origin(hints["host"])
    assert host_origin is collections.abc.Mapping
    assert get_args(hints["host"]) == (str, str)

    required_origin = get_origin(hints["required_names"])
    assert required_origin is tuple
    assert get_args(hints["required_names"]) == (str, ...)

    return_origin = get_origin(hints["return"])
    assert return_origin is tuple
    assert get_args(hints["return"]) == (_entry_type(), Ellipsis)


# ---------------------------------------------------------------------------
# Task 17 boundary
# ---------------------------------------------------------------------------


def test_approved_public_symbols_exist() -> None:
    module = probe_environment_module()
    for name in APPROVED_PUBLIC_SYMBOLS:
        assert hasattr(module, name), name


def test_no_public_mutable_mapping_converter_exists() -> None:
    module = probe_environment_module()
    for name in FORBIDDEN_CONVERTER_NAMES:
        assert not hasattr(module, name), name
