"""Sanitized environment-backed secret resolution for the operational adapter."""

import os
from types import MappingProxyType

import pytest

from orchestrator.infrastructure.operational.secrets import EnvironmentSecretResolver
from orchestrator.operational.contracts import SecretReference
from orchestrator.operational.ports.secrets import (
    SecretResolutionError,
    SecretResolver,
)

REFERENCE = SecretReference(provider="environment", key="TEST_DB_PASSWORD")


def test_environment_secret_resolver_reads_only_named_key() -> None:
    resolver = EnvironmentSecretResolver(
        {"TEST_DB_PASSWORD": "secret", "OTHER": "ignore"},
    )

    assert resolver.resolve(REFERENCE) == "secret"


def test_resolver_resolves_exactly_the_requested_key() -> None:
    resolver = EnvironmentSecretResolver(
        {"TEST_DB_PASSWORD": "secret", "OTHER": "ignore"},
    )

    assert resolver.resolve(
        SecretReference(provider="environment", key="OTHER"),
    ) == "ignore"


def test_missing_secret_key_fails_closed_without_exposing_environment() -> None:
    mapping = {
        "TEST_DB_PASSWORD": "db-secret-value",
        "OTHER": "ignore",
        "PATH": r"C:\Users\private\directory",
    }
    resolver = EnvironmentSecretResolver(mapping)

    with pytest.raises(SecretResolutionError) as captured:
        resolver.resolve(
            SecretReference(provider="environment", key="MISSING"),
        )

    message = str(captured.value)
    assert "db-secret-value" not in message
    assert "ignore" not in message
    assert "OTHER" not in message
    assert r"C:\Users" not in message
    assert "PATH" not in message
    assert str(mapping) not in message


@pytest.mark.parametrize("provider", ("vault", "windows-credential-manager", "ENVIRONMENT", ""))
def test_unknown_provider_fails_closed_without_exposing_environment(
    provider: str,
) -> None:
    mapping = {"TEST_DB_PASSWORD": "db-secret-value", "OTHER": "ignore"}
    resolver = EnvironmentSecretResolver(mapping)

    with pytest.raises(SecretResolutionError) as captured:
        resolver.resolve(SecretReference(provider=provider, key="TEST_DB_PASSWORD"))

    message = str(captured.value)
    assert "db-secret-value" not in message
    assert "OTHER" not in message
    assert "ignore" not in message
    assert "TEST_DB_PASSWORD" not in message
    assert str(mapping) not in message


def test_resolver_never_reads_ambient_environment_implicitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_DB_PASSWORD", "ambient-secret")
    resolver = EnvironmentSecretResolver({})

    with pytest.raises(SecretResolutionError) as captured:
        resolver.resolve(REFERENCE)

    assert "ambient-secret" not in str(captured.value)


def test_resolver_rejects_non_string_secret_values() -> None:
    resolver = EnvironmentSecretResolver({"TEST_DB_PASSWORD": 12345})  # type: ignore[dict-item]

    with pytest.raises(SecretResolutionError):
        resolver.resolve(REFERENCE)


def test_resolver_snapshots_the_injected_mapping() -> None:
    mapping = {"TEST_DB_PASSWORD": "secret"}
    resolver = EnvironmentSecretResolver(mapping)
    mapping["TEST_DB_PASSWORD"] = "mutated"
    mapping["ADDED_LATER"] = "late-value"

    assert resolver.resolve(REFERENCE) == "secret"
    with pytest.raises(SecretResolutionError):
        resolver.resolve(SecretReference(provider="environment", key="ADDED_LATER"))


def test_resolver_accepts_read_only_and_generic_mappings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_DB_PASSWORD", "explicitly-injected")
    explicit = EnvironmentSecretResolver(os.environ)
    proxy = EnvironmentSecretResolver(
        MappingProxyType({"TEST_DB_PASSWORD": "proxy-value"}),
    )

    assert explicit.resolve(REFERENCE) == "explicitly-injected"
    assert proxy.resolve(REFERENCE) == "proxy-value"


def test_resolved_secret_is_never_retained_by_the_resolver() -> None:
    resolver = EnvironmentSecretResolver({"TEST_DB_PASSWORD": "secret"})

    assert resolver.resolve(REFERENCE) == "secret"
    assert resolver.resolve(REFERENCE) == "secret"
    assert set(vars(resolver)) == {"_environment"}


def test_environment_secret_resolver_satisfies_the_port() -> None:
    resolver: SecretResolver = EnvironmentSecretResolver(
        {"TEST_DB_PASSWORD": "secret"},
    )

    assert resolver.resolve(REFERENCE) == "secret"
