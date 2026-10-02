"""Routing considers trusted capability, locality, availability and cost."""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from orchestrator.model_fabric.contracts import (
    BillingMode,
    DataClassification,
    ModelDescriptor,
    ModelLocality,
    ModelMessage,
    ModelRequest,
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
LOCAL = ModelSelection(provider_id="ollama", model_id="qwen")
SECOND_LOCAL = ModelSelection(provider_id="llama", model_id="second")
REMOTE = ModelSelection(provider_id="free", model_id="flash")


def route():
    return importlib.import_module("orchestrator.model_fabric.routing_policy").choose_model


def request(classification: DataClassification = DataClassification.PUBLIC) -> ModelRequest:
    return ModelRequest(
        request_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
        messages=(ModelMessage(role=ModelRole.USER, content="do not reveal me"),),
        data_classification=classification,
    )


def candidate(selection: ModelSelection, *capabilities: str) -> ConfiguredModelCandidate:
    return ConfiguredModelCandidate(
        selection=selection, capability_ids=capabilities or ("text",)
    )


def descriptor(
    selection: ModelSelection, locality: ModelLocality, billing: BillingMode
) -> ModelDescriptor:
    return ModelDescriptor(
        provider_id=selection.provider_id,
        model_id=selection.model_id,
        locality=locality,
        billing_mode=billing,
    )


def observed(
    selection: ModelSelection,
    *,
    available: bool = True,
    expires_at: datetime | None = None,
    quota: int | None = None,
    verified: datetime | None = None,
) -> CandidateAvailability:
    return CandidateAvailability(
        selection=selection,
        available=available,
        observed_at=NOW - timedelta(seconds=5),
        expires_at=expires_at or NOW + timedelta(seconds=30),
        remaining_free_requests=quota,
        nonbillable_verified_until=verified,
    )


def constraints(*localities: ModelLocality, capability: str = "text") -> RoutingConstraints:
    return RoutingConstraints(
        required_capability_ids=(capability,),
        allowed_localities=localities or (ModelLocality.LOCAL, ModelLocality.REMOTE),
    )


def test_local_wins_over_earlier_remote_even_for_mobile_origin() -> None:
    decision = route()(
        request(),
        (candidate(REMOTE), candidate(LOCAL)),
        {
            REMOTE: descriptor(REMOTE, ModelLocality.REMOTE, BillingMode.FREE),
            LOCAL: descriptor(LOCAL, ModelLocality.LOCAL, BillingMode.LOCAL),
        },
        {
            REMOTE: observed(REMOTE, verified=NOW + timedelta(days=1)),
            LOCAL: observed(LOCAL),
        },
        constraints(),
        NOW,
    )
    assert (decision.selection, decision.reason) == (LOCAL, RouteReason.LOCAL_SELECTED)


def test_public_uses_verified_free_remote_when_local_unavailable() -> None:
    decision = route()(
        request(),
        (candidate(LOCAL), candidate(REMOTE)),
        {
            LOCAL: descriptor(LOCAL, ModelLocality.LOCAL, BillingMode.LOCAL),
            REMOTE: descriptor(REMOTE, ModelLocality.REMOTE, BillingMode.FREE),
        },
        {
            LOCAL: observed(LOCAL, available=False),
            REMOTE: observed(REMOTE, verified=NOW + timedelta(days=1)),
        },
        constraints(),
        NOW,
    )
    assert (decision.selection, decision.reason) == (
        REMOTE, RouteReason.REMOTE_FREE_SELECTED
    )


def test_remote_without_current_nonbillable_verification_is_not_selected() -> None:
    for verified in (None, NOW):
        decision = route()(
            request(),
            (candidate(REMOTE),),
            {REMOTE: descriptor(REMOTE, ModelLocality.REMOTE, BillingMode.FREE)},
            {REMOTE: observed(REMOTE, verified=verified)},
            constraints(),
            NOW,
        )
        assert (decision.selection, decision.reason) == (None, RouteReason.UNAVAILABLE)


@pytest.mark.parametrize(
    ("classification", "ordered", "expected"),
    [
        (DataClassification.SECRET, (LOCAL,), RouteReason.PRIVACY_DENIED),
        (DataClassification.PRIVATE, (REMOTE,), RouteReason.PRIVACY_DENIED),
        (DataClassification.PRIVATE, (LOCAL, REMOTE), RouteReason.UNAVAILABLE),
    ],
)
def test_private_or_secret_never_leaks_to_remote(
    classification: DataClassification,
    ordered: tuple[ModelSelection, ...],
    expected: RouteReason,
) -> None:
    decision = route()(
        request(classification),
        tuple(candidate(item) for item in ordered),
        {
            LOCAL: descriptor(LOCAL, ModelLocality.LOCAL, BillingMode.LOCAL),
            REMOTE: descriptor(REMOTE, ModelLocality.REMOTE, BillingMode.FREE),
        },
        {item: {
            LOCAL: observed(LOCAL, available=False),
            REMOTE: observed(REMOTE, verified=NOW + timedelta(days=1)),
        }[item] for item in ordered},
        constraints(),
        NOW,
    )
    assert (decision.selection, decision.reason) == (None, expected)


def test_trusted_location_and_capability_constraints_exclude_models() -> None:
    remote_only = route()(
        request(),
        (candidate(REMOTE),),
        {REMOTE: descriptor(REMOTE, ModelLocality.REMOTE, BillingMode.FREE)},
        {REMOTE: observed(REMOTE, verified=NOW + timedelta(days=1))},
        constraints(ModelLocality.LOCAL),
        NOW,
    )
    wrong_capability = route()(
        request(),
        (candidate(LOCAL, "text"),),
        {LOCAL: descriptor(LOCAL, ModelLocality.LOCAL, BillingMode.LOCAL)},
        {LOCAL: observed(LOCAL)},
        constraints(capability="vision"),
        NOW,
    )
    assert remote_only.reason is RouteReason.LOCATION_DENIED
    assert wrong_capability.reason is RouteReason.CAPABILITY_UNAVAILABLE
    assert remote_only.selection is wrong_capability.selection is None


def test_paid_or_unknown_candidates_are_denied_even_when_available() -> None:
    for mode in (BillingMode.PAID, BillingMode.UNKNOWN):
        decision = route()(
            request(),
            (candidate(REMOTE),),
            {REMOTE: descriptor(REMOTE, ModelLocality.REMOTE, mode)},
            {REMOTE: observed(REMOTE, verified=NOW + timedelta(days=1))},
            constraints(),
            NOW,
        )
        assert (decision.selection, decision.reason) == (None, RouteReason.BILLING_DENIED)


def test_exhausted_free_quota_never_falls_through_to_paid() -> None:
    decision = route()(
        request(),
        (candidate(REMOTE), candidate(LOCAL)),
        {
            REMOTE: descriptor(REMOTE, ModelLocality.REMOTE, BillingMode.FREE),
            LOCAL: descriptor(LOCAL, ModelLocality.LOCAL, BillingMode.PAID),
        },
        {
            REMOTE: observed(REMOTE, quota=0, verified=NOW + timedelta(days=1)),
            LOCAL: observed(LOCAL),
        },
        constraints(),
        NOW,
    )
    assert (decision.selection, decision.reason) == (None, RouteReason.QUOTA_EXHAUSTED)


def test_unknown_free_quota_is_not_mistaken_for_zero() -> None:
    decision = route()(
        request(),
        (candidate(REMOTE),),
        {REMOTE: descriptor(REMOTE, ModelLocality.REMOTE, BillingMode.FREE)},
        {REMOTE: observed(REMOTE, quota=None, verified=NOW + timedelta(days=1))},
        constraints(),
        NOW,
    )
    assert decision.reason is RouteReason.REMOTE_FREE_SELECTED


def test_missing_stale_or_future_observations_do_not_prove_availability() -> None:
    for values in (
        {},
        {LOCAL: observed(LOCAL, expires_at=NOW)},
        {LOCAL: CandidateAvailability(
            selection=LOCAL,
            available=True,
            observed_at=NOW + timedelta(seconds=1),
            expires_at=NOW + timedelta(seconds=30),
        )},
    ):
        decision = route()(
            request(),
            (candidate(LOCAL),),
            {LOCAL: descriptor(LOCAL, ModelLocality.LOCAL, BillingMode.LOCAL)},
            values,
            constraints(),
            NOW,
        )
        assert (decision.selection, decision.reason) == (None, RouteReason.UNAVAILABLE)


def test_equal_locality_uses_configured_order() -> None:
    decision = route()(
        request(),
        (candidate(SECOND_LOCAL), candidate(LOCAL)),
        {
            SECOND_LOCAL: descriptor(SECOND_LOCAL, ModelLocality.LOCAL, BillingMode.LOCAL),
            LOCAL: descriptor(LOCAL, ModelLocality.LOCAL, BillingMode.LOCAL),
        },
        {SECOND_LOCAL: observed(SECOND_LOCAL), LOCAL: observed(LOCAL)},
        constraints(),
        NOW,
    )
    assert decision.selection == SECOND_LOCAL


def test_duplicate_unknown_or_mismatched_selection_is_configuration_error() -> None:
    for ordered, descriptors, availability in (
        ((candidate(LOCAL), candidate(LOCAL)),
         {LOCAL: descriptor(LOCAL, ModelLocality.LOCAL, BillingMode.LOCAL)},
         {LOCAL: observed(LOCAL)}),
        ((candidate(LOCAL),), {}, {LOCAL: observed(LOCAL)}),
        ((candidate(LOCAL),),
         {LOCAL: descriptor(LOCAL, ModelLocality.LOCAL, BillingMode.LOCAL)},
         {LOCAL: observed(REMOTE)}),
    ):
        decision = route()(request(), ordered, descriptors, availability, constraints(), NOW)
        assert (decision.selection, decision.reason) == (None, RouteReason.CONFIG_INVALID)
