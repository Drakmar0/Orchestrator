import json
from collections.abc import Mapping
from pathlib import Path

from pydantic import ValidationError

from orchestrator.config.models import RuntimeConfig


class ConfigurationError(ValueError):
    """Raised when local runtime configuration cannot be loaded safely."""


_ENVIRONMENT_PATHS = {
    "ORCHESTRATOR_STATE_DIR": ("state_directory",),
    "ORCHESTRATOR_WORKER_NAME": ("worker", "display_name"),
    "ORCHESTRATOR_DISCOVERY_TIMEOUT_SECONDS": (
        "discovery",
        "timeout_seconds",
    ),
    "ORCHESTRATOR_DISCOVERY_MAX_OUTPUT_CHARS": (
        "discovery",
        "max_output_chars",
    ),
}


def _merge(base: dict[str, object], update: Mapping[str, object]) -> None:
    for key, value in update.items():
        current = base.get(key)
        if isinstance(current, dict) and isinstance(value, Mapping):
            _merge(current, value)
        elif isinstance(value, Mapping):
            nested: dict[str, object] = {}
            _merge(nested, value)
            base[key] = nested
        else:
            base[key] = value


def _read_file(config_path: Path) -> Mapping[str, object]:
    try:
        contents = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ConfigurationError("unable to read configuration file") from exc

    try:
        data = json.loads(contents)
    except json.JSONDecodeError as exc:
        raise ConfigurationError("invalid JSON in configuration file") from exc

    if not isinstance(data, dict):
        raise ConfigurationError("configuration file must contain one JSON object")
    return data


def _environment_config(environ: Mapping[str, str]) -> dict[str, object]:
    result: dict[str, object] = {}
    for variable, path in _ENVIRONMENT_PATHS.items():
        if variable not in environ:
            continue
        target = result
        for part in path[:-1]:
            child = target.setdefault(part, {})
            if not isinstance(child, dict):
                raise AssertionError("environment configuration path collision")
            target = child
        target[path[-1]] = environ[variable]
    return result


def _configuration_error_detail(exc: ValidationError) -> str:
    """Describe invalid configuration with field locations only.

    Pydantic error rendering echoes rejected input values; the loader's
    message must never carry them.
    """
    locations = sorted(
        {
            ".".join(str(part) for part in error["loc"]) or "<configuration>"
            for error in exc.errors()
        },
    )
    return "invalid configuration: " + ", ".join(locations)


def load_runtime_config(
    *,
    config_path: Path | None = None,
    environ: Mapping[str, str],
    overrides: Mapping[str, object],
) -> RuntimeConfig:
    merged: dict[str, object] = {}
    if config_path is not None:
        _merge(merged, _read_file(config_path))
    _merge(merged, _environment_config(environ))
    _merge(merged, overrides)

    try:
        return RuntimeConfig.model_validate(merged)
    except ValidationError as exc:
        raise ConfigurationError(_configuration_error_detail(exc)) from exc
