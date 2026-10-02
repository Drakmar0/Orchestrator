"""Immutable, provider-neutral inputs and facts for one routing decision."""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.model_fabric.contracts import (
    DataClassification,
    ModelLocality,
    ModelSelection,
)


def _require_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("routing timestamps must be UTC")
    return value


def _unique_nonempty(values: tuple[str, ...]) -> tuple[str, ...]:
    if not values or any(not value.strip() for value in values):
        raise ValueError("at least one nonempty capability is required")
    if len(values) != len(set(values)):
        raise ValueError("capability IDs must be unique")
    return values


class ConfiguredModelCandidate(ContractModel):
    selection: ModelSelection
    capability_ids: tuple[str, ...]

    @field_validator("capability_ids")
    @classmethod
    def validate_capabilities(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_nonempty(values)


class RoutingConstraints(ContractModel):
    required_capability_ids: tuple[str, ...]
    allowed_localities: tuple[ModelLocality, ...]

    @field_validator("required_capability_ids")
    @classmethod
    def validate_capabilities(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_nonempty(values)

    @field_validator("allowed_localities")
    @classmethod
    def validate_localities(
        cls, values: tuple[ModelLocality, ...]
    ) -> tuple[ModelLocality, ...]:
        if not values or len(values) != len(set(values)):
            raise ValueError("allowed localities must be nonempty and unique")
        return values


class CandidateAvailability(ContractModel):
    selection: ModelSelection
    available: bool
    observed_at: datetime
    expires_at: datetime
    remaining_free_requests: int | None = Field(default=None, ge=0)
    nonbillable_verified_until: datetime | None = None

    @field_validator("observed_at", "expires_at", "nonbillable_verified_until")
    @classmethod
    def validate_utc(cls, value: datetime | None) -> datetime | None:
        return _require_utc(value) if value is not None else None

    @model_validator(mode="after")
    def validate_window(self) -> CandidateAvailability:
        if self.expires_at <= self.observed_at:
            raise ValueError("availability expiry must follow observation")
        return self


class RouteReason(StrEnum):
    LOCAL_SELECTED = "LOCAL_SELECTED"
    REMOTE_FREE_SELECTED = "REMOTE_FREE_SELECTED"
    PRIVACY_DENIED = "PRIVACY_DENIED"
    BILLING_DENIED = "BILLING_DENIED"
    LOCATION_DENIED = "LOCATION_DENIED"
    CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"
    QUOTA_EXHAUSTED = "QUOTA_EXHAUSTED"
    CONFIG_INVALID = "CONFIG_INVALID"


def _validate_selection(selection: ModelSelection | None, reason: RouteReason) -> None:
    selected = reason in {RouteReason.LOCAL_SELECTED, RouteReason.REMOTE_FREE_SELECTED}
    if (selection is not None) != selected:
        raise ValueError("routing selection and reason disagree")


class ModelRouteDecision(ContractModel):
    request_id: UUID
    selection: ModelSelection | None
    reason: RouteReason

    @model_validator(mode="after")
    def validate_selection(self) -> ModelRouteDecision:
        _validate_selection(self.selection, self.reason)
        return self


class ModelRouteRecord(ContractModel):
    request_id: UUID
    occurred_at: datetime
    data_classification: DataClassification
    selection: ModelSelection | None
    reason: RouteReason

    @field_validator("occurred_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        return _require_utc(value)

    @model_validator(mode="after")
    def validate_selection(self) -> ModelRouteRecord:
        _validate_selection(self.selection, self.reason)
        return self
