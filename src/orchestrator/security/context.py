"""Conservative trust evaluation based on system-owned evidence."""

from orchestrator.contracts.security import (
    ProvenanceEntry,
    SecurityContext,
    TrustState,
)


def build_security_context(*, identity_integrity: bool) -> SecurityContext:
    trust_state = (
        TrustState.VERIFIED if identity_integrity else TrustState.REVOKED
    )
    return SecurityContext(
        trust_state=trust_state,
        identity_integrity=identity_integrity,
        provenance=(
            ProvenanceEntry(
                key="identity_integrity",
                value=identity_integrity,
            ),
        ),
    )


def evaluate_worker_trust(
    *,
    identity_integrity: bool,
    continuity_verified: bool,
    discovery_degraded: bool,
) -> tuple[TrustState, int]:
    if not identity_integrity:
        return TrustState.REVOKED, 0
    if not continuity_verified:
        return TrustState.UNVERIFIED, 25
    if discovery_degraded:
        return TrustState.DEGRADED, 50
    return TrustState.VERIFIED, 75
