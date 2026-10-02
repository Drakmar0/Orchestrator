"""Model routing values expose no prompt, response, or provider credential."""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from pydantic import ValidationError

from orchestrator.model_fabric.contracts import (
    DataClassification,
    ModelLocality,
    ModelSelection,
)


NOW = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)
REQUEST_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
LOCAL = ModelSelection(provider_id="ollama", model_id="qwen")


def routing():
    return importlib.import_module("orchestrator.model_fabric.routing_contracts")


def test_candidate_and_constraints_are_immutable_and_reject_extra_data() -> None:
    c = routing()
    candidate = c.ConfiguredModelCandidate(
        selection=LOCAL, capability_ids=("text", "code")
    )
    assert candidate.capability_ids == ("text", "code")
    with pytest.raises(ValidationError):
        candidate.capability_ids = ("tools",)
    for capabilities in ((), ("text", "text"), ("",)):
        with pytest.raises(ValidationError):
            c.ConfiguredModelCandidate(selection=LOCAL, capability_ids=capabilities)
    with pytest.raises(ValidationError):
        c.ConfiguredModelCandidate(
            selection=LOCAL, capability_ids=("text",), endpoint="secret"
        )
    constraints = c.RoutingConstraints(
        required_capability_ids=("text",),
        allowed_localities=(ModelLocality.LOCAL,),
    )
    assert constraints.allowed_localities == (ModelLocality.LOCAL,)
    for localities in ((), (ModelLocality.LOCAL, ModelLocality.LOCAL)):
        with pytest.raises(ValidationError):
            c.RoutingConstraints(
                required_capability_ids=("text",), allowed_localities=localities
            )


def test_availability_requires_utc_window_and_nonnegative_known_quota() -> None:
    c = routing()
    availability = c.CandidateAvailability(
        selection=LOCAL,
        available=True,
        observed_at=NOW,
        expires_at=NOW + timedelta(seconds=30),
        remaining_free_requests=None,
    )
    assert availability.remaining_free_requests is None
    for change in (
        {"observed_at": NOW.replace(tzinfo=None)},
        {"expires_at": NOW},
        {"expires_at": NOW.astimezone(timezone(timedelta(hours=1)))},
        {"remaining_free_requests": -1},
        {"nonbillable_verified_until": NOW.replace(tzinfo=None)},
    ):
        with pytest.raises(ValidationError):
            c.CandidateAvailability(**{**availability.model_dump(), **change})


def test_decision_and_record_require_selection_exactly_for_success() -> None:
    c = routing()
    assert {reason.value for reason in c.RouteReason} == {
        "LOCAL_SELECTED", "REMOTE_FREE_SELECTED", "PRIVACY_DENIED",
        "BILLING_DENIED", "LOCATION_DENIED", "CAPABILITY_UNAVAILABLE",
        "UNAVAILABLE", "QUOTA_EXHAUSTED", "CONFIG_INVALID",
    }
    c.ModelRouteDecision(
        request_id=REQUEST_ID, selection=LOCAL, reason=c.RouteReason.LOCAL_SELECTED
    )
    c.ModelRouteDecision(
        request_id=REQUEST_ID, selection=None, reason=c.RouteReason.UNAVAILABLE
    )
    for selection, reason in (
        (LOCAL, c.RouteReason.UNAVAILABLE),
        (None, c.RouteReason.REMOTE_FREE_SELECTED),
    ):
        with pytest.raises(ValidationError):
            c.ModelRouteDecision(
                request_id=REQUEST_ID, selection=selection, reason=reason
            )
    record = c.ModelRouteRecord(
        request_id=REQUEST_ID,
        occurred_at=NOW,
        data_classification=DataClassification.PUBLIC,
        selection=LOCAL,
        reason=c.RouteReason.LOCAL_SELECTED,
    )
    assert record.selection == LOCAL
    for extra in ("messages", "output_text", "credential", "endpoint"):
        with pytest.raises(ValidationError):
            c.ModelRouteRecord(**record.model_dump(), **{extra: "private"})
    with pytest.raises(ValidationError):
        c.ModelRouteRecord(**{**record.model_dump(), "occurred_at": NOW.replace(tzinfo=None)})
