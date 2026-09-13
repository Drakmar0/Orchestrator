"""Deterministic capability observation derivation."""
from datetime import datetime, timezone

import pytest

from orchestrator.capabilities.discovery import observe_capabilities
from orchestrator.contracts.capabilities import CapabilityState
from orchestrator.contracts.discovery import (
    DiscoveryEvidence,
    RuntimeObservation,
    RuntimeSnapshot,
)


def collected_at() -> datetime:
    return datetime(2026, 9, 11, 12, 30, tzinfo=timezone.utc)


def evidence() -> DiscoveryEvidence:
    return DiscoveryEvidence(
        source="test.source",
        collector="runtime",
        timestamp=collected_at(),
        method="test",
        confidence=1.0,
        normalized_value=True,
    )


def runtime_observation(
    name: str,
    *,
    available: bool = True,
    version: str | None = "1.0",
) -> RuntimeObservation:
    return RuntimeObservation(
        name=name,
        path=f"C:/{name}.exe" if available else None,
        version=version if available else None,
        architecture="64bit",
        available=available,
        evidence=(evidence(),),
    )


def snapshot_with(observations: tuple[RuntimeObservation, ...]) -> RuntimeSnapshot:
    return RuntimeSnapshot(
        collected_at=collected_at(),
        runtimes=observations,
        evidence=(evidence(),),
    )


@pytest.fixture
def runtime_snapshot() -> RuntimeSnapshot:
    return snapshot_with(
        (
            runtime_observation("Python"),
            runtime_observation("Git"),
            runtime_observation("Node.js"),
            runtime_observation("npm", available=False),
            runtime_observation("PowerShell"),
            runtime_observation("VS Code"),
            runtime_observation("Docker"),
            runtime_observation("MysteryWare"),
        )
    )


@pytest.fixture
def runtime_snapshot_with_duplicate_git() -> RuntimeSnapshot:
    return snapshot_with(
        (
            runtime_observation("Git", version="2.51.0"),
            runtime_observation("Git", available=False),
            runtime_observation("Python"),
        )
    )


def test_git_runtime_yields_observed_version_control(runtime_snapshot) -> None:
    observations = observe_capabilities(runtime_snapshot)
    version_control = next(
        item for item in observations if item.capability == "version_control"
    )
    assert version_control.state is CapabilityState.OBSERVED
    assert version_control.evidence
    assert "AUTHORIZED" not in version_control.model_dump_json()


def test_duplicate_runtime_results_yield_one_deterministic_observation(
    runtime_snapshot_with_duplicate_git,
) -> None:
    observations = observe_capabilities(runtime_snapshot_with_duplicate_git)
    version_control = next(
        item for item in observations if item.capability == "version_control"
    )
    assert [item.capability for item in observations].count("version_control") == 1
    assert version_control.state is CapabilityState.OBSERVED
    assert len(version_control.evidence) == 2


def test_known_runtime_mapping_is_exhaustive(runtime_snapshot) -> None:
    observations = observe_capabilities(runtime_snapshot)
    assert {item.capability for item in observations} == {
        "python_runtime",
        "version_control",
        "javascript_runtime",
        "powershell_runtime",
        "code_editor",
        "container_runtime",
    }


def test_available_runtime_without_version_is_degraded() -> None:
    observations = observe_capabilities(
        snapshot_with((runtime_observation("Git", version=None),))
    )
    version_control = next(
        item for item in observations if item.capability == "version_control"
    )
    assert version_control.state is CapabilityState.DEGRADED
    assert version_control.evidence


def test_unavailable_runtime_is_unavailable() -> None:
    observations = observe_capabilities(
        snapshot_with((runtime_observation("Docker", available=False),))
    )
    container_runtime = next(
        item for item in observations if item.capability == "container_runtime"
    )
    assert container_runtime.state is CapabilityState.UNAVAILABLE
    assert container_runtime.evidence


def test_node_and_npm_consolidate_into_javascript_runtime_with_evidence() -> None:
    observations = observe_capabilities(
        snapshot_with(
            (
                runtime_observation("Node.js"),
                runtime_observation("npm", available=False),
            )
        )
    )
    javascript_runtime = next(
        item for item in observations if item.capability == "javascript_runtime"
    )
    assert [item.capability for item in observations].count("javascript_runtime") == 1
    assert javascript_runtime.state is CapabilityState.OBSERVED
    assert len(javascript_runtime.evidence) == 2


def test_observations_are_sorted_by_capability_name(runtime_snapshot) -> None:
    observations = observe_capabilities(runtime_snapshot)
    assert [item.capability for item in observations] == sorted(
        item.capability for item in observations
    )


def test_unknown_runtime_is_ignored_without_inventing_capabilities() -> None:
    observations = observe_capabilities(
        snapshot_with((runtime_observation("MysteryWare"),))
    )
    assert observations == ()


def test_observation_uses_snapshot_timestamp(runtime_snapshot) -> None:
    observations = observe_capabilities(runtime_snapshot)
    assert observations
    assert all(item.observed_at == collected_at() for item in observations)


def test_observations_never_contain_authorization_states(runtime_snapshot) -> None:
    serialized = [item.model_dump_json() for item in observe_capabilities(runtime_snapshot)]
    assert serialized
    assert all(
        "AUTHORIZED" not in payload and "EXECUTED" not in payload
        for payload in serialized
    )