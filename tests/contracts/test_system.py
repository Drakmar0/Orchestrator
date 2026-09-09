import importlib
import pytest


def load_system_contracts():
    try:
        return importlib.import_module("orchestrator.contracts.system")
    except ModuleNotFoundError:
        pytest.fail("El modulo orchestrator.contracts.system aun no existe")


def test_system_states() -> None:
    module = load_system_contracts()
    system_state = getattr(module, "SystemState", None)
    assert system_state is not None
    assert [state.value for state in system_state] == [
        "CREATED",
        "INITIALIZING",
        "DEGRADED",
        "READY",
        "FAILED",
        "RECOVERING",
        "MAINTENANCE",
        "LOCKED",
    ]


def test_health_states() -> None:
    module = load_system_contracts()
    health_state = getattr(module, "HealthState", None)
    assert health_state is not None
    assert [state.value for state in health_state] == [
        "HEALTHY",
        "WARNING",
        "DEGRADED",
        "RECOVERING",
        "CRITICAL",
    ]
