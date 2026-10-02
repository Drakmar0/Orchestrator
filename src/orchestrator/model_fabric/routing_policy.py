"""Pure, deterministic eligibility and local-first model selection."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

from orchestrator.model_fabric.contracts import (
    DataClassification,
    ModelDescriptor,
    ModelErrorCode,
    ModelInvocationError,
    ModelLocality,
    ModelRequest,
    ModelSelection,
)
from orchestrator.model_fabric.policy import enforce_policy
from orchestrator.model_fabric.routing_contracts import (
    CandidateAvailability,
    ConfiguredModelCandidate,
    ModelRouteDecision,
    RouteReason,
    RoutingConstraints,
)


def choose_model(
    request: ModelRequest,
    ordered: tuple[ConfiguredModelCandidate, ...],
    descriptors: Mapping[ModelSelection, ModelDescriptor],
    availability: Mapping[ModelSelection, CandidateAvailability],
    constraints: RoutingConstraints,
    now: datetime,
) -> ModelRouteDecision:
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError("routing time must be UTC")

    selections = tuple(candidate.selection for candidate in ordered)
    if (
        not selections
        or len(selections) != len(set(selections))
        or any(
            (descriptor := descriptors.get(selection)) is None
            or descriptor.provider_id != selection.provider_id
            or descriptor.model_id != selection.model_id
            for selection in selections
        )
        or any(
            selection not in selections or item.selection != selection
            for selection, item in availability.items()
        )
    ):
        return ModelRouteDecision(
            request_id=request.request_id,
            selection=None,
            reason=RouteReason.CONFIG_INVALID,
        )

    if request.data_classification is DataClassification.SECRET:
        return ModelRouteDecision(
            request_id=request.request_id,
            selection=None,
            reason=RouteReason.PRIVACY_DENIED,
        )

    eligible: list[tuple[ModelSelection, ModelLocality]] = []
    policy_allowed = location_allowed = capable = currently_available = exhausted = 0
    privacy_rejected = billing_rejected = 0

    for candidate in ordered:
        selection = candidate.selection
        descriptor = descriptors[selection]
        try:
            enforce_policy(request, descriptor)
        except ModelInvocationError as error:
            if error.code is ModelErrorCode.PRIVACY_DENIED:
                privacy_rejected += 1
            else:
                billing_rejected += 1
            continue
        policy_allowed += 1

        if descriptor.locality not in constraints.allowed_localities:
            continue
        location_allowed += 1
        if not set(constraints.required_capability_ids).issubset(candidate.capability_ids):
            continue
        capable += 1

        observed = availability.get(selection)
        if (
            observed is None
            or not observed.available
            or not observed.observed_at <= now < observed.expires_at
            or (
                descriptor.locality is ModelLocality.REMOTE
                and (
                    observed.nonbillable_verified_until is None
                    or observed.nonbillable_verified_until <= now
                )
            )
        ):
            continue
        currently_available += 1
        if observed.remaining_free_requests == 0:
            exhausted += 1
            continue
        eligible.append((selection, descriptor.locality))

    for desired in (ModelLocality.LOCAL, ModelLocality.REMOTE):
        for selection, locality in eligible:
            if locality is desired:
                return ModelRouteDecision(
                    request_id=request.request_id,
                    selection=selection,
                    reason=(
                        RouteReason.LOCAL_SELECTED
                        if desired is ModelLocality.LOCAL
                        else RouteReason.REMOTE_FREE_SELECTED
                    ),
                )

    if not policy_allowed:
        reason = (
            RouteReason.PRIVACY_DENIED
            if privacy_rejected
            else RouteReason.BILLING_DENIED
        )
    elif not location_allowed:
        reason = RouteReason.LOCATION_DENIED
    elif not capable:
        reason = RouteReason.CAPABILITY_UNAVAILABLE
    elif currently_available and exhausted == currently_available:
        reason = RouteReason.QUOTA_EXHAUSTED
    else:
        reason = RouteReason.UNAVAILABLE
    return ModelRouteDecision(
        request_id=request.request_id, selection=None, reason=reason
    )
