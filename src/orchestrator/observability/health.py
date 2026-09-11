"""Deterministic in-memory health aggregation."""

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.system import HealthState


_SEVERITY = {
    HealthState.HEALTHY: 0,
    HealthState.WARNING: 1,
    HealthState.DEGRADED: 2,
    HealthState.RECOVERING: 3,
    HealthState.CRITICAL: 4,
}


class HealthCheck(ContractModel):
    """Latest health state reported by one component."""

    component: str
    state: HealthState


class HealthReport(ContractModel):
    """Aggregate health state and its component evidence."""

    state: HealthState
    checks: tuple[HealthCheck, ...]


class HealthRegistry:
    """Keep the latest check for each component."""

    def __init__(self) -> None:
        self._checks: dict[str, HealthCheck] = {}

    def update(self, check: HealthCheck) -> None:
        self._checks[check.component] = check

    def report(self) -> HealthReport:
        checks = tuple(
            self._checks[component]
            for component in sorted(self._checks)
        )
        if not checks:
            return HealthReport(state=HealthState.DEGRADED, checks=())
        state = max(
            (check.state for check in checks),
            key=_SEVERITY.__getitem__,
        )
        return HealthReport(state=state, checks=checks)
