"""Routing records one choice before one V0.2-A provider invocation."""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from orchestrator.model_fabric.contracts import (
    BillingMode,
    DataClassification,
    FinishReason,
    ModelDescriptor,
    ModelErrorCode,
    ModelInvocationError,
    ModelLocality,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelRole,
    ModelSelection,
)
from orchestrator.model_fabric.routing_contracts import (
    CandidateAvailability,
    ConfiguredModelCandidate,
    RouteReason,
    RoutingConstraints,
)


NOW = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)
REQUEST_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
LOCAL = ModelSelection(provider_id="local", model_id="qwen")
REMOTE = ModelSelection(provider_id="free", model_id="flash")


def service_type():
    return importlib.import_module("orchestrator.model_fabric.routing_service").ModelRoutingService


def request(classification: DataClassification = DataClassification.PUBLIC) -> ModelRequest:
    return ModelRequest(
        request_id=REQUEST_ID,
        messages=(ModelMessage(role=ModelRole.USER, content="private prompt"),),
        data_classification=classification,
    )


def constraints() -> RoutingConstraints:
    return RoutingConstraints(
        required_capability_ids=("text",),
        allowed_localities=(ModelLocality.LOCAL, ModelLocality.REMOTE),
    )


class Availability:
    def __init__(self, events: list[str], local: bool = True, failure=None) -> None:
        self.events = events
        self.local = local
        self.failure = failure
        self.calls = 0

    def snapshot(self, selections):
        self.calls += 1
        self.events.append("snapshot")
        if self.failure:
            raise self.failure
        return {
            selection: CandidateAvailability(
                selection=selection,
                available=self.local if selection == LOCAL else True,
                observed_at=NOW - timedelta(seconds=1),
                expires_at=NOW + timedelta(minutes=1),
                nonbillable_verified_until=(
                    NOW + timedelta(days=1) if selection == REMOTE else None
                ),
            )
            for selection in selections
        }


class RouteAudit:
    def __init__(self, events: list[str], failure=None, after_append=None) -> None:
        self.events = events
        self.failure = failure
        self.after_append = after_append
        self.keys = set()
        self.records = []

    def append(self, record):
        self.events.append("route-audit")
        if self.failure or record.request_id in self.keys:
            raise self.failure or RuntimeError("duplicate; password=secret")
        self.keys.add(record.request_id)
        self.records.append(record)
        if self.after_append:
            self.after_append()


class InvocationAudit:
    def __init__(self, events: list[str], after_start=None) -> None:
        self.events = events
        self.records = []
        self.after_start = after_start

    def append(self, record):
        self.events.append(f"invocation:{record.status.value}")
        self.records.append(record)
        if record.status.value == "STARTED" and self.after_start:
            self.after_start()


class Provider:
    def __init__(
        self, events: list[str], selection: ModelSelection, error=None,
        after_prepare=None,
    ) -> None:
        self.events = events
        self.selection = selection
        self.error = error
        self.after_prepare = after_prepare

    def prepare(self):
        self.events.append(f"prepare:{self.selection.provider_id}")
        if self.after_prepare:
            self.after_prepare()

    def generate(self, incoming):
        self.events.append(f"generate:{self.selection.provider_id}")
        if self.error:
            raise self.error
        return ModelResponse(
            request_id=incoming.request_id,
            selection=self.selection,
            output_text="answer",
            finish_reason=FinishReason.STOP,
        )


def build(
    events,
    *,
    local=True,
    route_failure=None,
    snapshot_failure=None,
    local_error=None,
    remote_error=None,
    invalid_registry=False,
    clock=None,
    availability_override=None,
    after_route_audit=None,
    after_invocation_start=None,
    after_local_prepare=None,
):
    route_audit = RouteAudit(events, route_failure, after_route_audit)
    invocation_audit = InvocationAudit(events, after_invocation_start)
    availability = availability_override or Availability(events, local, snapshot_failure)
    local_provider = Provider(events, LOCAL, local_error, after_local_prepare)
    remote_provider = Provider(events, REMOTE, remote_error)
    registry = {
        LOCAL: (
            ModelDescriptor(
                provider_id="local",
                model_id="wrong" if invalid_registry else "qwen",
                locality=ModelLocality.LOCAL,
                billing_mode=BillingMode.LOCAL,
            ),
            local_provider,
        ),
        REMOTE: (
            ModelDescriptor(
                provider_id="free", model_id="flash",
                locality=ModelLocality.REMOTE, billing_mode=BillingMode.FREE,
            ),
            remote_provider,
        ),
    }
    moments = iter(NOW + timedelta(seconds=i) for i in range(100))
    service = service_type()(
        registry=registry,
        ordered=(
            ConfiguredModelCandidate(selection=REMOTE, capability_ids=("text",)),
            ConfiguredModelCandidate(selection=LOCAL, capability_ids=("text",)),
        ),
        availability=availability,
        route_audit=route_audit,
        invocation_audit=invocation_audit,
        clock=clock or (lambda: next(moments)),
    )
    return service, route_audit, invocation_audit, availability


def test_mobile_origin_still_selects_local_and_audits_before_provider() -> None:
    events = []
    service, routes, invocations, availability = build(events)
    response = service.invoke(request(), constraints())
    assert response.selection == LOCAL
    assert availability.calls == 1
    assert routes.records[0].reason is RouteReason.LOCAL_SELECTED
    assert events == [
        "snapshot", "route-audit", "invocation:STARTED",
        "prepare:local", "generate:local", "invocation:SUCCEEDED",
    ]
    assert [item.status.value for item in invocations.records] == ["STARTED", "SUCCEEDED"]


def test_remote_is_selected_only_when_local_unavailable_and_public() -> None:
    events = []
    service, routes, _, _ = build(events, local=False)
    response = service.invoke(request(), constraints())
    assert response.selection == REMOTE
    assert routes.records[0].reason is RouteReason.REMOTE_FREE_SELECTED
    assert "prepare:local" not in events


def test_no_eligible_model_records_reason_without_provider_calls() -> None:
    events = []
    service, routes, _, _ = build(events, local=False)
    with pytest.raises(ModelInvocationError) as error:
        service.invoke(request(DataClassification.PRIVATE), constraints())
    assert error.value.code is ModelErrorCode.UNAVAILABLE
    assert routes.records[0].selection is None
    assert routes.records[0].reason is RouteReason.UNAVAILABLE
    assert events == ["snapshot", "route-audit"]


def test_trusted_constraints_are_applied_before_any_provider_receives_content() -> None:
    events = []
    service, routes, _, _ = build(events, local=False)
    restricted = RoutingConstraints(
        required_capability_ids=("vision",),
        allowed_localities=(ModelLocality.LOCAL,),
    )
    with pytest.raises(ModelInvocationError) as error:
        service.invoke(request(), restricted)
    assert error.value.code is ModelErrorCode.UNAVAILABLE
    assert routes.records[0].reason is RouteReason.CAPABILITY_UNAVAILABLE
    assert events == ["snapshot", "route-audit"]


def test_route_audit_failure_blocks_provider_and_sanitizes_error() -> None:
    events = []
    service, _, _, _ = build(events, route_failure=RuntimeError("DSN=password=secret"))
    with pytest.raises(ModelInvocationError) as error:
        service.invoke(request(), constraints())
    assert error.value.code is ModelErrorCode.AUDIT_FAILURE
    assert error.value.__cause__ is None
    assert "secret" not in str(error.value)
    assert events == ["snapshot", "route-audit"]


def test_duplicate_request_id_blocks_second_provider_call() -> None:
    events = []
    service, _, _, _ = build(events)
    service.invoke(request(), constraints())
    with pytest.raises(ModelInvocationError) as error:
        service.invoke(request(), constraints())
    assert error.value.code is ModelErrorCode.AUDIT_FAILURE
    assert events.count("generate:local") == 1


def test_invalid_registry_records_config_error_and_does_not_prepare() -> None:
    events = []
    service, routes, _, _ = build(events, invalid_registry=True)
    with pytest.raises(ModelInvocationError) as error:
        service.invoke(request(), constraints())
    assert error.value.code is ModelErrorCode.DESTINATION_NOT_CONFIGURED
    assert routes.records[0].reason is RouteReason.CONFIG_INVALID
    assert events == ["snapshot", "route-audit"]


@pytest.mark.parametrize(
    "failure", [
        ModelInvocationError(ModelErrorCode.TIMEOUT),
        ModelInvocationError(ModelErrorCode.QUOTA),
    ]
)
def test_failure_after_start_never_falls_back(failure) -> None:
    events = []
    service, routes, _, _ = build(events, local_error=failure)
    with pytest.raises(ModelInvocationError) as error:
        service.invoke(request(), constraints())
    assert error.value.code is failure.code
    assert routes.records[0].selection == LOCAL
    assert events.count("generate:local") == 1
    assert "prepare:free" not in events


def test_external_snapshot_or_clock_error_is_sanitized_without_provider() -> None:
    for settings in (
        {"snapshot_failure": RuntimeError("password=secret")},
        {"clock": lambda: (_ for _ in ()).throw(RuntimeError("password=secret"))},
    ):
        events = []
        service, _, _, _ = build(events, **settings)
        with pytest.raises(ModelInvocationError) as error:
            service.invoke(request(), constraints())
        assert error.value.code is ModelErrorCode.UNAVAILABLE
        assert "secret" not in str(error.value)
        assert not any(event.startswith("prepare") for event in events)


def test_route_record_and_error_never_include_prompt_or_credentials() -> None:
    events = []
    service, routes, _, _ = build(events, local=False)
    service.invoke(request(), constraints())
    values = routes.records[0].model_dump()
    assert not set(values) & {"messages", "output_text", "credential", "endpoint"}
    assert "private prompt" not in str(values)


def test_observation_created_during_snapshot_is_evaluated_at_snapshot_return() -> None:
    events = []
    state = {"now": NOW}

    class FreshDuringSnapshot(Availability):
        def snapshot(self, selections):
            self.events.append("snapshot")
            state["now"] = NOW + timedelta(seconds=2)
            return {
                selection: CandidateAvailability(
                    selection=selection,
                    available=True,
                    observed_at=NOW + timedelta(seconds=1),
                    expires_at=NOW + timedelta(minutes=1),
                    nonbillable_verified_until=NOW + timedelta(days=1),
                )
                for selection in selections
            }

    service, _, _, _ = build(
        events, availability_override=FreshDuringSnapshot(events),
        clock=lambda: state["now"],
    )
    assert service.invoke(request(), constraints()).selection == LOCAL
    assert "prepare:local" in events


def test_expiry_during_snapshot_blocks_local_before_prepare() -> None:
    events = []
    state = {"now": NOW}

    class ExpiredDuringSnapshot(Availability):
        def snapshot(self, selections):
            self.events.append("snapshot")
            state["now"] = NOW + timedelta(seconds=2)
            return {
                selection: CandidateAvailability(
                    selection=selection,
                    available=selection == LOCAL,
                    observed_at=NOW - timedelta(seconds=1),
                    expires_at=NOW + timedelta(seconds=1),
                    nonbillable_verified_until=NOW + timedelta(days=1),
                )
                for selection in selections
            }

    service, routes, _, _ = build(
        events, availability_override=ExpiredDuringSnapshot(events),
        clock=lambda: state["now"],
    )
    with pytest.raises(ModelInvocationError) as error:
        service.invoke(request(), constraints())
    assert error.value.code is ModelErrorCode.UNAVAILABLE
    assert routes.records[0].selection is None
    assert "prepare:local" not in events
    assert "prepare:free" not in events


def test_nonbillable_confirmation_expiring_during_route_audit_blocks_remote() -> None:
    events = []
    state = {"now": NOW}

    class ShortConfirmation(Availability):
        def snapshot(self, selections):
            self.events.append("snapshot")
            return {
                selection: CandidateAvailability(
                    selection=selection,
                    available=selection == REMOTE,
                    observed_at=NOW - timedelta(seconds=1),
                    expires_at=NOW + timedelta(minutes=1),
                    nonbillable_verified_until=NOW + timedelta(seconds=1),
                )
                for selection in selections
            }

    service, routes, _, _ = build(
        events,
        availability_override=ShortConfirmation(events),
        clock=lambda: state["now"],
        after_route_audit=lambda: state.update(now=NOW + timedelta(seconds=2)),
    )
    with pytest.raises(ModelInvocationError) as error:
        service.invoke(request(), constraints())
    assert error.value.code is ModelErrorCode.UNAVAILABLE
    assert routes.records[0].reason is RouteReason.REMOTE_FREE_SELECTED
    assert "prepare:free" not in events
    assert "generate:free" not in events


@pytest.mark.parametrize("advance_at", ["start_audit", "prepare"])
def test_expiry_at_provider_boundary_blocks_send_without_fallback(advance_at) -> None:
    events = []
    state = {"now": NOW}

    class ShortLocalLease(Availability):
        def snapshot(self, selections):
            self.events.append("snapshot")
            return {
                selection: CandidateAvailability(
                    selection=selection,
                    available=selection == LOCAL,
                    observed_at=NOW - timedelta(seconds=1),
                    expires_at=NOW + timedelta(seconds=1),
                )
                for selection in selections
            }

    advance = lambda: state.update(now=NOW + timedelta(seconds=2))
    service, _, _, _ = build(
        events,
        availability_override=ShortLocalLease(events),
        clock=lambda: state["now"],
        after_invocation_start=advance if advance_at == "start_audit" else None,
        after_local_prepare=advance if advance_at == "prepare" else None,
    )
    with pytest.raises(ModelInvocationError) as error:
        service.invoke(request(), constraints())
    assert error.value.code is ModelErrorCode.UNAVAILABLE
    assert "generate:local" not in events
    assert "prepare:free" not in events
    if advance_at == "start_audit":
        assert "prepare:local" not in events
