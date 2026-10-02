"""Record one eligible route before delegating one text invocation."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from types import MappingProxyType

from orchestrator.model_fabric.contracts import (
    ModelDescriptor,
    ModelErrorCode,
    ModelInvocationError,
    ModelRequest,
    ModelResponse,
    ModelSelection,
)
from orchestrator.model_fabric.ports import ModelAuditPort, ModelProviderPort
from orchestrator.model_fabric.routing_contracts import (
    ConfiguredModelCandidate,
    ModelRouteRecord,
    RouteReason,
    RoutingConstraints,
)
from orchestrator.model_fabric.routing_policy import choose_model
from orchestrator.model_fabric.routing_ports import (
    ModelAvailabilityPort,
    ModelRouteAuditPort,
)
from orchestrator.model_fabric.service import ModelInvocationService


_ERROR_FOR_REASON = {
    RouteReason.CONFIG_INVALID: ModelErrorCode.DESTINATION_NOT_CONFIGURED,
    RouteReason.QUOTA_EXHAUSTED: ModelErrorCode.QUOTA,
    RouteReason.UNAVAILABLE: ModelErrorCode.UNAVAILABLE,
    RouteReason.CAPABILITY_UNAVAILABLE: ModelErrorCode.UNAVAILABLE,
    RouteReason.LOCATION_DENIED: ModelErrorCode.PRIVACY_DENIED,
    RouteReason.PRIVACY_DENIED: ModelErrorCode.PRIVACY_DENIED,
    RouteReason.BILLING_DENIED: ModelErrorCode.BILLING_DENIED,
}


class ModelRoutingService:
    def __init__(
        self,
        registry: Mapping[ModelSelection, tuple[ModelDescriptor, ModelProviderPort]],
        ordered: tuple[ConfiguredModelCandidate, ...],
        availability: ModelAvailabilityPort,
        route_audit: ModelRouteAuditPort,
        invocation_audit: ModelAuditPort,
        clock: Callable[[], datetime],
    ) -> None:
        frozen_registry = MappingProxyType(dict(registry))
        self._descriptors = MappingProxyType(
            {selection: entry[0] for selection, entry in frozen_registry.items()}
        )
        self._ordered = tuple(ordered)
        self._availability = availability
        self._route_audit = route_audit
        self._clock = clock
        self._invocation = ModelInvocationService(
            registry=frozen_registry, audit=invocation_audit, clock=clock
        )

    def invoke(
        self, request: ModelRequest, constraints: RoutingConstraints
    ) -> ModelResponse:
        try:
            now = self._clock()
            selections = tuple(candidate.selection for candidate in self._ordered)
            snapshot = dict(self._availability.snapshot(selections))
            decision = choose_model(
                request,
                self._ordered,
                self._descriptors,
                snapshot,
                constraints,
                now,
            )
        except Exception:
            raise ModelInvocationError(ModelErrorCode.UNAVAILABLE) from None

        try:
            record = ModelRouteRecord(
                request_id=request.request_id,
                occurred_at=now,
                data_classification=request.data_classification,
                selection=decision.selection,
                reason=decision.reason,
            )
            self._route_audit.append(record)
        except Exception:
            raise ModelInvocationError(ModelErrorCode.AUDIT_FAILURE) from None

        if decision.selection is None:
            raise ModelInvocationError(_ERROR_FOR_REASON[decision.reason]) from None
        return self._invocation.invoke(request, decision.selection)
