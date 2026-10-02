"""Record one eligible route before delegating one text invocation."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from types import MappingProxyType

from orchestrator.model_fabric.contracts import (
    ModelDescriptor,
    ModelErrorCode,
    ModelInvocationError,
    ModelLocality,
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
            selections = tuple(candidate.selection for candidate in self._ordered)
            snapshot = dict(self._availability.snapshot(selections))
            now = self._clock()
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

        selected = snapshot[decision.selection]
        descriptor = self._descriptors[decision.selection]

        def check_fresh() -> None:
            try:
                current = self._clock()
                valid = (
                    current.tzinfo is not None
                    and current.utcoffset() == timedelta(0)
                    and selected.available
                    and selected.observed_at <= current < selected.expires_at
                    and (
                        descriptor.locality is not ModelLocality.REMOTE
                        or (
                            selected.nonbillable_verified_until is not None
                            and current < selected.nonbillable_verified_until
                        )
                    )
                )
            except Exception:
                valid = False
            if not valid:
                raise ModelInvocationError(ModelErrorCode.UNAVAILABLE) from None

        return self._invocation.invoke(
            request, decision.selection, preflight=check_fresh
        )
