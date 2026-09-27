"""Task 22 Phase C contracts for qualification probe execution."""

from __future__ import annotations

import importlib
import inspect
from types import ModuleType
from typing import get_type_hints
from uuid import UUID

from orchestrator.operational.contracts.providers import ProviderHandle
from orchestrator.operational.contracts.qualification import (
    ProbeDefinition,
    ProbeResult,
    QualificationRun,
)
from orchestrator.operational.probe_environment import EnvironmentEntry


def execution_ports() -> ModuleType:
    return importlib.import_module(
        "orchestrator.operational.ports.qualification_execution",
    )


def test_qualification_probe_dispatcher_signature_is_exact() -> None:
    protocol = execution_ports().QualificationProbeDispatcher
    signature = inspect.signature(protocol.run)
    assert tuple(signature.parameters) == ("self", "run", "definition")
    assert signature.parameters["run"].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters["definition"].kind is inspect.Parameter.KEYWORD_ONLY
    assert get_type_hints(protocol.run) == {
        "run": QualificationRun,
        "definition": ProbeDefinition,
        "return": ProbeResult,
    }


def test_probe_execution_context_provider_signatures_are_exact() -> None:
    protocol = execution_ports().ProbeExecutionContextProvider
    provider = inspect.signature(protocol.require_provider)
    assert tuple(provider.parameters) == (
        "self",
        "worker_id",
        "provider_reference",
    )
    assert provider.parameters["worker_id"].kind is inspect.Parameter.KEYWORD_ONLY
    assert provider.parameters["provider_reference"].kind is (
        inspect.Parameter.KEYWORD_ONLY
    )
    assert get_type_hints(protocol.require_provider) == {
        "worker_id": UUID,
        "provider_reference": str,
        "return": ProviderHandle,
    }

    environment = inspect.signature(protocol.environment)
    assert tuple(environment.parameters) == ("self", "worker_id", "policy")
    assert environment.parameters["worker_id"].kind is inspect.Parameter.KEYWORD_ONLY
    assert environment.parameters["policy"].kind is inspect.Parameter.KEYWORD_ONLY
    assert get_type_hints(protocol.environment) == {
        "worker_id": UUID,
        "policy": str,
        "return": tuple[EnvironmentEntry, ...],
    }


def test_execution_error_is_a_sanitized_runtime_error_type() -> None:
    error_type = execution_ports().QualificationExecutionError
    assert error_type.__bases__ == (RuntimeError,)
    error = error_type("qualification probe is not supported")
    assert str(error) == "qualification probe is not supported"


def test_execution_ports_expose_only_the_approved_public_surface() -> None:
    module = execution_ports()
    assert module.__all__ == (
        "QualificationExecutionError",
        "QualificationProbeDispatcher",
        "ProbeExecutionContextProvider",
    )
    assert not hasattr(module, "QualificationReconciler")
    assert not hasattr(module, "ProbeResultIdFactory")
