"""Deterministic capability observations from runtime observations."""

from orchestrator.contracts.capabilities import CapabilityObservation, CapabilityState
from orchestrator.contracts.discovery import (
    DiscoveryEvidence,
    RuntimeObservation,
    RuntimeSnapshot,
)

_RUNTIME_TO_CAPABILITY = {
    "Python": "python_runtime",
    "Git": "version_control",
    "Node.js": "javascript_runtime",
    "npm": "javascript_runtime",
    "PowerShell": "powershell_runtime",
    "VS Code": "code_editor",
    "Docker": "container_runtime",
}

_SEVERITY = {
    CapabilityState.DEGRADED: 0,
    CapabilityState.OBSERVED: 1,
    CapabilityState.UNAVAILABLE: 2,
    CapabilityState.UNSUPPORTED: 3,
}


def observe_capabilities(
    runtime_snapshot: RuntimeSnapshot,
) -> tuple[CapabilityObservation, ...]:
    """Map, consolidate and sort runtime observations into capability observations."""
    candidates: dict[str, list[CapabilityObservation]] = {}
    for runtime in runtime_snapshot.runtimes:
        capability = _RUNTIME_TO_CAPABILITY.get(runtime.name)
        if capability is None:
            continue
        candidates.setdefault(capability, []).append(
            CapabilityObservation(
                capability=capability,
                state=_observe_state(runtime),
                observed_at=runtime_snapshot.collected_at,
                evidence=runtime.evidence,
            )
        )
    return tuple(
        CapabilityObservation(
            capability=capability,
            state=_consolidate(candidates[capability]),
            observed_at=runtime_snapshot.collected_at,
            evidence=_consolidated_evidence(candidates[capability]),
        )
        for capability in sorted(candidates)
    )


def _observe_state(runtime: RuntimeObservation) -> CapabilityState:
    if not runtime.available:
        return CapabilityState.UNAVAILABLE
    if runtime.version is None:
        return CapabilityState.DEGRADED
    return CapabilityState.OBSERVED


def _consolidate(
    observations: list[CapabilityObservation],
) -> CapabilityState:
    return min(
        (observation.state for observation in observations),
        key=_SEVERITY.__getitem__,
    )


def _consolidated_evidence(
    observations: list[CapabilityObservation],
) -> tuple[DiscoveryEvidence, ...]:
    evidence: list[DiscoveryEvidence] = []
    for observation in observations:
        evidence.extend(observation.evidence)
    return tuple(evidence)