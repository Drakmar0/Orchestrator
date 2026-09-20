"""Operational persistence port definitions and fake stubs for contract/usage proof.

This package exposes narrow persistence ports for V0.1-C operational state only.
It does not provide implementation, aggregate facades, or wildcard re-exports.
"""

from orchestrator.operational.ports.persistence import (
    CapabilityKey,
    CapabilityRepository,
    ClaimUnavailableError,
    OperationalAuditRepository,
    OperationalPersistenceError,
    OperationalUnitOfWork,
    OperationalUnitOfWorkFactory,
    OptimisticConcurrencyError,
    AppendOnlyConflictError,
    QualificationRepository,
    ReadinessRepository,
    ReadyGateRepository,
    FakeCapabilityRepository,
)
from orchestrator.operational.ports.probes import ProbeRunner
from orchestrator.operational.ports.schema import SchemaRevisionReader

