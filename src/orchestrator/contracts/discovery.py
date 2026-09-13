"""Deeply immutable discovery contracts."""

import json
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Self, TypeAlias

from pydantic import Field, field_validator, model_validator

from orchestrator.contracts.base import ContractModel
from orchestrator.contracts.security import ScalarValue


def require_aware_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value


class DiscoveryEvidence(ContractModel):
    source: str
    collector: str
    timestamp: datetime
    method: str
    confidence: float = Field(ge=0.0, le=1.0)
    normalized_value: ScalarValue
    raw_reference: str | None = None

    _validate_timestamp = field_validator("timestamp")(require_aware_datetime)


class StorageDevice(ContractModel):
    identifier: str
    name: str
    mount_point: str | None = None
    media_type: str | None = None
    total_bytes: int | None = Field(default=None, ge=0)


class Accelerator(ContractModel):
    name: str
    kind: str
    memory_bytes: int | None = Field(default=None, ge=0)
    driver_version: str | None = None


class SoftwareProduct(ContractModel):
    name: str
    version: str | None = None
    publisher: str | None = None
    install_location: str | None = None


class RuntimeObservation(ContractModel):
    name: str
    path: str | None
    version: str | None
    architecture: str | None
    available: bool
    evidence: tuple[DiscoveryEvidence, ...]


class ResourceMetric(ContractModel):
    name: str
    value: int | float | None
    unit: str
    available: bool
    evidence: tuple[DiscoveryEvidence, ...]


class EnvironmentSnapshot(ContractModel):
    collected_at: datetime
    os_name: str
    os_version: str
    architecture: str
    hostname: str
    locale: str | None
    timezone: str | None
    python_version: str
    process_architecture: str
    evidence: tuple[DiscoveryEvidence, ...]

    _validate_collected_at = field_validator("collected_at")(
        require_aware_datetime,
    )


class HardwareSnapshot(ContractModel):
    collected_at: datetime
    manufacturer: str | None
    model: str | None
    cpu_name: str | None
    physical_cores: int | None = Field(default=None, ge=0)
    logical_processors: int | None = Field(default=None, ge=0)
    memory_bytes: int | None = Field(default=None, ge=0)
    storage: tuple[StorageDevice, ...]
    accelerators: tuple[Accelerator, ...]
    firmware_version: str | None
    network_interfaces: tuple[str, ...]
    power_source: str | None
    evidence: tuple[DiscoveryEvidence, ...]

    _validate_collected_at = field_validator("collected_at")(
        require_aware_datetime,
    )


class SoftwareSnapshot(ContractModel):
    collected_at: datetime
    products: tuple[SoftwareProduct, ...]
    evidence: tuple[DiscoveryEvidence, ...]

    _validate_collected_at = field_validator("collected_at")(
        require_aware_datetime,
    )


class RuntimeSnapshot(ContractModel):
    collected_at: datetime
    runtimes: tuple[RuntimeObservation, ...]
    evidence: tuple[DiscoveryEvidence, ...]

    _validate_collected_at = field_validator("collected_at")(
        require_aware_datetime,
    )


class ResourceSnapshot(ContractModel):
    collected_at: datetime
    metrics: tuple[ResourceMetric, ...]
    evidence: tuple[DiscoveryEvidence, ...]

    _validate_collected_at = field_validator("collected_at")(
        require_aware_datetime,
    )


class CollectionStatus(StrEnum):
    SUCCESS = "SUCCESS"
    PARTIAL = "PARTIAL"
    UNSUPPORTED = "UNSUPPORTED"
    FAILED = "FAILED"


DiscoverySnapshot: TypeAlias = (
    EnvironmentSnapshot
    | HardwareSnapshot
    | SoftwareSnapshot
    | RuntimeSnapshot
    | ResourceSnapshot
)


class CollectionResult(ContractModel):
    collector: str
    status: CollectionStatus
    snapshot: DiscoverySnapshot | None
    evidence: tuple[DiscoveryEvidence, ...]
    failure_code: str | None = None
    failure_message: str | None = None

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        has_failure = (
            self.failure_code is not None
            or self.failure_message is not None
        )
        if self.status is CollectionStatus.SUCCESS:
            if self.snapshot is None or has_failure:
                raise ValueError("SUCCESS requires a snapshot without failure")
        elif self.status is CollectionStatus.PARTIAL:
            if self.snapshot is None or self.failure_code is None:
                raise ValueError("PARTIAL requires a snapshot and failure code")
        elif self.snapshot is not None or self.failure_code is None:
            raise ValueError(
                "UNSUPPORTED and FAILED require no snapshot and a failure code",
            )
        return self


class CollectionDiagnosticCode(StrEnum):
    DUPLICATE_EQUIVALENT = "DUPLICATE_EQUIVALENT"
    CONFLICTING_PAYLOADS = "CONFLICTING_PAYLOADS"
    MIXED_STATUSES = "MIXED_STATUSES"


class ConsolidatedCollectionResult(ContractModel):
    collector: str
    status: CollectionStatus
    snapshot: DiscoverySnapshot | None
    evidence: tuple[DiscoveryEvidence, ...]
    diagnostics: tuple[CollectionDiagnosticCode, ...]


def _require_aware_utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    if value.utcoffset() != timedelta(0):
        raise ValueError("datetime must be UTC")
    return value


def _canonical_json(value) -> str:
    return json.dumps(
        value.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


class DiscoveryReport(ContractModel):
    """Deeply immutable report of one discovery run.

    Only the four stored fields are authoritative; snapshot views, failures and
    evidence are derived read-only views over ``consolidated_results``.
    """

    results: tuple[CollectionResult, ...]
    consolidated_results: tuple[ConsolidatedCollectionResult, ...]
    started_at: datetime
    completed_at: datetime

    _validate_started_at = field_validator("started_at")(
        _require_aware_utc_datetime,
    )
    _validate_completed_at = field_validator("completed_at")(
        _require_aware_utc_datetime,
    )

    @model_validator(mode="after")
    def validate_interval(self) -> Self:
        if self.completed_at < self.started_at:
            raise ValueError("completed_at must be on or after started_at")
        return self

    @property
    def environment(self) -> EnvironmentSnapshot | None:
        return self._snapshot_view("environment", EnvironmentSnapshot)

    @property
    def hardware(self) -> HardwareSnapshot | None:
        return self._snapshot_view("hardware", HardwareSnapshot)

    @property
    def software(self) -> SoftwareSnapshot | None:
        return self._snapshot_view("software", SoftwareSnapshot)

    @property
    def runtimes(self) -> RuntimeSnapshot | None:
        return self._snapshot_view("runtime", RuntimeSnapshot)

    @property
    def resources(self) -> ResourceSnapshot | None:
        return self._snapshot_view("resources", ResourceSnapshot)

    @property
    def failures(self) -> tuple[ConsolidatedCollectionResult, ...]:
        return tuple(
            result
            for result in self.consolidated_results
            if result.status is not CollectionStatus.SUCCESS
        )

    @property
    def evidence(self) -> tuple[DiscoveryEvidence, ...]:
        seen: set[str] = set()
        distinct: list[DiscoveryEvidence] = []
        for result in self.consolidated_results:
            for item in result.evidence:
                key = _canonical_json(item)
                if key not in seen:
                    seen.add(key)
                    distinct.append(item)
        return tuple(sorted(distinct, key=_canonical_json))

    def _snapshot_view(
        self,
        collector: str,
        snapshot_type: type,
    ) -> DiscoverySnapshot | None:
        for result in self.consolidated_results:
            if result.collector != collector:
                continue
            if result.status is not CollectionStatus.SUCCESS:
                return None
            if type(result.snapshot) is not snapshot_type:
                return None
            return result.snapshot
        return None
