from pathlib import Path

import pytest
from pydantic import ValidationError

from orchestrator.config import (
    ConfigurationError,
    RuntimeConfig,
    load_runtime_config,
)


def test_configuration_defaults_are_typed_and_immutable() -> None:
    config = load_runtime_config(environ={}, overrides={})

    assert config == RuntimeConfig()
    assert config.state_directory == Path("data/runtime")
    assert config.discovery.enabled_collectors == (
        "environment",
        "hardware",
        "software",
        "runtime",
        "resources",
    )
    with pytest.raises(ValidationError):
        config.worker.display_name = "Changed"


def test_configuration_precedence_and_environment_allowlist(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        '{"system":{"owner":"From file"},'
        '"worker":{"display_name":"From file"},'
        '"discovery":{"timeout_seconds":4,"max_output_chars":32768}}',
        encoding="utf-8",
    )

    config = load_runtime_config(
        config_path=path,
        environ={
            "ORCHESTRATOR_WORKER_NAME": "From environment",
            "ORCHESTRATOR_DISCOVERY_TIMEOUT_SECONDS": "6",
            "ORCHESTRATOR_DISCOVERY_MAX_OUTPUT_CHARS": "131072",
            "UNRELATED_SECRET": "must-not-appear",
        },
        overrides={
            "worker": {"display_name": "From runtime"},
            "discovery": {"timeout_seconds": 8},
        },
    )

    assert config.worker.display_name == "From runtime"
    assert config.discovery.timeout_seconds == 8
    assert config.discovery.max_output_chars == 131072
    assert config.system.owner == "From file"
    assert "UNRELATED_SECRET" not in config.model_dump_json()
    assert "must-not-appear" not in config.model_dump_json()


def test_allowlisted_environment_values_are_loaded() -> None:
    config = load_runtime_config(
        environ={
            "ORCHESTRATOR_STATE_DIR": "custom/runtime",
            "ORCHESTRATOR_WORKER_NAME": "Local worker",
            "ORCHESTRATOR_DISCOVERY_TIMEOUT_SECONDS": "7.5",
            "ORCHESTRATOR_DISCOVERY_MAX_OUTPUT_CHARS": "131072",
        },
        overrides={},
    )

    assert config.state_directory == Path("custom/runtime")
    assert config.worker.display_name == "Local worker"
    assert config.discovery.timeout_seconds == 7.5
    assert config.discovery.max_output_chars == 131072


@pytest.mark.parametrize(
    ("contents", "expected_context"),
    [
        ('{"discovery":{"timeout_seconds":0}}', "invalid configuration"),
        ("not-json", "invalid JSON"),
        ("[]", "JSON object"),
    ],
)
def test_invalid_configuration_fails_closed(
    tmp_path: Path,
    contents: str,
    expected_context: str,
) -> None:
    path = tmp_path / "config.json"
    path.write_text(contents, encoding="utf-8")

    with pytest.raises(ConfigurationError, match=expected_context) as captured:
        load_runtime_config(config_path=path, environ={}, overrides={})

    assert contents not in str(captured.value)


def test_file_error_fails_closed_without_exposing_path(tmp_path: Path) -> None:
    missing_path = tmp_path / "private-config.json"

    with pytest.raises(ConfigurationError, match="unable to read") as captured:
        load_runtime_config(config_path=missing_path, environ={}, overrides={})

    assert str(missing_path) not in str(captured.value)
