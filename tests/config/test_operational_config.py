"""Security contracts for operational PostgreSQL configuration."""

import json
from pathlib import Path
from typing import Any, get_args, get_origin

import pytest
from pydantic import BaseModel, ValidationError

from orchestrator.config import (
    ConfigurationError,
    RuntimeConfig,
    load_runtime_config,
)
from orchestrator.config.models import OperationalConfig, PostgreSQLConfig
from orchestrator.operational.contracts import SecretReference

FORBIDDEN_ANNOTATIONS = {Any, object, dict, list, set}
OPERATIONAL_MODELS = (OperationalConfig, PostgreSQLConfig)
VALID_TARGET = "postgresql+psycopg://db.example/orchestrator"
VALID_SECRET = SecretReference(provider="environment", key="TEST_DB_PASSWORD")
VALID_REVISION = "0001_v01c_operational_core"


def postgresql_config(
    *,
    target: str = VALID_TARGET,
    secret: SecretReference = VALID_SECRET,
    required_revision: str = VALID_REVISION,
) -> PostgreSQLConfig:
    return PostgreSQLConfig(
        target=target,
        secret=secret,
        required_revision=required_revision,
    )


def operational_config() -> OperationalConfig:
    return OperationalConfig(postgresql=postgresql_config())


def assert_annotation_is_deeply_immutable(annotation: object) -> None:
    origin = get_origin(annotation)
    assert annotation not in FORBIDDEN_ANNOTATIONS
    assert origin not in FORBIDDEN_ANNOTATIONS
    for argument in get_args(annotation):
        if argument is not type(None):
            assert_annotation_is_deeply_immutable(argument)


def assert_value_is_deeply_immutable(value: object) -> None:
    assert not isinstance(value, (dict, list, set))
    if isinstance(value, BaseModel):
        for field_name in type(value).model_fields:
            assert_value_is_deeply_immutable(getattr(value, field_name))
    elif isinstance(value, tuple):
        for item in value:
            assert_value_is_deeply_immutable(item)


def test_postgres_config_separates_target_from_secret() -> None:
    config = postgresql_config()

    assert config.target == VALID_TARGET
    assert config.secret == VALID_SECRET
    assert config.required_revision == VALID_REVISION
    # Case-sensitive: the JSON carries no password field and no secret value.
    assert "password" not in config.model_dump_json()


def test_postgres_config_json_never_contains_a_resolved_password() -> None:
    config = postgresql_config()

    dumped = json.loads(config.model_dump_json())
    assert dumped == {
        "target": VALID_TARGET,
        "secret": {"provider": "environment", "key": "TEST_DB_PASSWORD"},
        "required_revision": VALID_REVISION,
    }
    assert "password" not in json.dumps(dumped)


@pytest.mark.parametrize(
    "target",
    (
        "postgresql+psycopg://db-user:db-password@db.example/orchestrator",
        "postgresql+psycopg://:db-password@db.example/orchestrator",
        "postgresql+psycopg://db-user@db.example/orchestrator",
        "postgresql+psycopg://db.example/orchestrator?password=db-password",
    ),
)
def test_target_rejects_embedded_credentials(target: str) -> None:
    with pytest.raises(ValidationError, match="target must not embed"):
        postgresql_config(target=target)


@pytest.mark.parametrize(
    "target",
    (
        "postgresql+psycopg://db.example/orchestrator",
        "postgresql+psycopg://db.example:5432/orchestrator?sslmode=require",
    ),
)
def test_target_accepts_credential_free_targets(target: str) -> None:
    assert postgresql_config(target=target).target == target


def test_operational_configuration_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        PostgreSQLConfig(
            target=VALID_TARGET,
            secret=VALID_SECRET,
            required_revision=VALID_REVISION,
            unused="forbidden",
        )
    with pytest.raises(ValidationError):
        postgresql_config(
            secret=SecretReference(
                provider="environment",
                key="TEST_DB_PASSWORD",
                value="forbidden",
            ),
        )
    with pytest.raises(ValidationError):
        OperationalConfig(postgresql=postgresql_config(), enabled="forbidden")


def test_configuration_secret_reference_stays_immutable() -> None:
    config = postgresql_config()

    with pytest.raises(ValidationError):
        config.secret.key = "changed"
    with pytest.raises(ValidationError):
        config.target = "changed"


def test_required_revision_is_obligatory() -> None:
    with pytest.raises(ValidationError):
        PostgreSQLConfig(target=VALID_TARGET, secret=VALID_SECRET)


@pytest.mark.parametrize(
    "required_revision",
    (
        "",
        "0001 v01c operational core",
        "0001.v01c",
        "0" * 33,
    ),
)
def test_required_revision_is_validated(required_revision: str) -> None:
    with pytest.raises(ValidationError):
        postgresql_config(required_revision=required_revision)

    assert postgresql_config(required_revision="a" * 32).required_revision == "a" * 32


def test_runtime_configuration_defaults_leave_operational_unset() -> None:
    config = load_runtime_config(environ={}, overrides={})

    assert config.operational is None
    assert config == RuntimeConfig()


def test_loader_loads_operational_configuration_without_resolving_secrets(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "operational": {
                    "postgresql": {
                        "target": VALID_TARGET,
                        "secret": {
                            "provider": "environment",
                            "key": "TEST_DB_PASSWORD",
                        },
                        "required_revision": VALID_REVISION,
                    },
                },
            },
        ),
        encoding="utf-8",
    )

    config = load_runtime_config(
        config_path=path,
        environ={"TEST_DB_PASSWORD": "resolved-password"},
        overrides={},
    )

    assert config.operational is not None
    assert config.operational.postgresql.secret == VALID_SECRET
    assert config.operational.postgresql.target == VALID_TARGET
    dumped = config.model_dump_json()
    assert "resolved-password" not in dumped
    assert "password" not in dumped


def test_loader_operational_precedence_keeps_existing_rules(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "operational": {
                    "postgresql": {
                        "target": VALID_TARGET,
                        "secret": {
                            "provider": "environment",
                            "key": "TEST_DB_PASSWORD",
                        },
                        "required_revision": VALID_REVISION,
                    },
                },
            },
        ),
        encoding="utf-8",
    )

    config = load_runtime_config(
        config_path=path,
        environ={},
        overrides={
            "operational": {
                "postgresql": {
                    "target": "postgresql+psycopg://other.example/orchestrator",
                },
            },
        },
    )

    assert config.operational is not None
    assert config.operational.postgresql.target == (
        "postgresql+psycopg://other.example/orchestrator"
    )
    assert config.operational.postgresql.secret == VALID_SECRET
    assert config.operational.postgresql.required_revision == VALID_REVISION


def test_loader_ignores_unallowlisted_operational_environment_variables() -> None:
    config = load_runtime_config(
        environ={
            "ORCHESTRATOR_OPERATIONAL_TARGET": (
                "postgresql+psycopg://injected.example/orchestrator"
            ),
        },
        overrides={},
    )

    assert config.operational is None


def test_loader_fails_closed_on_credential_bearing_targets(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "operational": {
                    "postgresql": {
                        "target": (
                            "postgresql+psycopg://db-user:db-password"
                            "@db.example/orchestrator"
                        ),
                        "secret": {
                            "provider": "environment",
                            "key": "TEST_DB_PASSWORD",
                        },
                        "required_revision": VALID_REVISION,
                    },
                },
            },
        ),
        encoding="utf-8",
    )

    with pytest.raises(ConfigurationError, match="invalid configuration") as captured:
        load_runtime_config(config_path=path, environ={}, overrides={})

    message = str(captured.value)
    assert "db-password" not in message
    assert "db-user" not in message
    assert "postgresql+psycopg://" not in message
    assert "operational.postgresql.target" in message


def test_loader_fails_closed_when_secret_carries_a_value(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "operational": {
                    "postgresql": {
                        "target": VALID_TARGET,
                        "secret": {
                            "provider": "environment",
                            "key": "TEST_DB_PASSWORD",
                            "value": "leaked-password",
                        },
                        "required_revision": VALID_REVISION,
                    },
                },
            },
        ),
        encoding="utf-8",
    )

    with pytest.raises(ConfigurationError, match="invalid configuration") as captured:
        load_runtime_config(config_path=path, environ={}, overrides={})

    message = str(captured.value)
    assert "leaked-password" not in message
    assert "operational.postgresql.secret.value" in message


def test_operational_contract_annotations_are_deeply_immutable() -> None:
    for model in OPERATIONAL_MODELS:
        for field in model.model_fields.values():
            assert_annotation_is_deeply_immutable(field.annotation)


def test_operational_contract_values_are_deeply_immutable() -> None:
    config = operational_config()

    assert_value_is_deeply_immutable(config)
    with pytest.raises(ValidationError):
        config.postgresql.secret.key = "changed"


def test_configuration_contracts_do_not_expose_secret_resolution() -> None:
    for model in OPERATIONAL_MODELS:
        assert not hasattr(model, "resolve")
