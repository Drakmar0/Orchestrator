import pytest

from orchestrator.contracts.system import HealthState


@pytest.mark.parametrize(
    "state",
    [
        HealthState.HEALTHY,
        HealthState.WARNING,
        HealthState.DEGRADED,
        HealthState.RECOVERING,
        HealthState.CRITICAL,
    ],
)
def test_single_component_determines_report_state(state: HealthState) -> None:
    from orchestrator.observability.health import HealthCheck, HealthRegistry

    registry = HealthRegistry()
    registry.update(HealthCheck(component="event_bus", state=state))

    report = registry.report()

    assert report.state is state
    assert report.checks == (
        HealthCheck(component="event_bus", state=state),
    )


def test_report_uses_worst_component_state() -> None:
    from orchestrator.observability.health import HealthCheck, HealthRegistry

    registry = HealthRegistry()
    registry.update(
        HealthCheck(component="logging", state=HealthState.WARNING),
    )
    registry.update(
        HealthCheck(component="event_bus", state=HealthState.RECOVERING),
    )
    registry.update(
        HealthCheck(component="storage", state=HealthState.DEGRADED),
    )

    assert registry.report().state is HealthState.RECOVERING


def test_empty_registry_is_degraded_instead_of_healthy() -> None:
    from orchestrator.observability.health import HealthRegistry

    report = HealthRegistry().report()

    assert report.state is HealthState.DEGRADED
    assert report.checks == ()


def test_updating_component_replaces_previous_check() -> None:
    from orchestrator.observability.health import HealthCheck, HealthRegistry

    registry = HealthRegistry()
    registry.update(
        HealthCheck(component="event_bus", state=HealthState.CRITICAL),
    )
    registry.update(
        HealthCheck(component="event_bus", state=HealthState.HEALTHY),
    )

    report = registry.report()

    assert report.state is HealthState.HEALTHY
    assert report.checks == (
        HealthCheck(component="event_bus", state=HealthState.HEALTHY),
    )


def test_report_order_is_deterministic() -> None:
    from orchestrator.observability.health import HealthCheck, HealthRegistry

    registry = HealthRegistry()
    registry.update(
        HealthCheck(component="storage", state=HealthState.HEALTHY),
    )
    registry.update(
        HealthCheck(component="event_bus", state=HealthState.HEALTHY),
    )

    assert [check.component for check in registry.report().checks] == [
        "event_bus",
        "storage",
    ]
