import pytest

from orchestrator.contracts.security import TrustState
from orchestrator.security.context import (
    build_security_context,
    evaluate_worker_trust,
)


def test_verified_integrity_does_not_create_authorization() -> None:
    context = build_security_context(identity_integrity=True)

    assert context.trust_state is TrustState.VERIFIED
    assert context.identity_integrity is True
    assert not hasattr(context, "authorization")


def test_security_context_rejects_authorization_input() -> None:
    with pytest.raises(TypeError):
        build_security_context(
            identity_integrity=True,
            authorization="AUTHORIZED",
        )


@pytest.mark.parametrize(
    (
        "identity_integrity",
        "continuity_verified",
        "discovery_degraded",
        "expected",
    ),
    [
        (False, True, False, (TrustState.REVOKED, 0)),
        (True, False, False, (TrustState.UNVERIFIED, 25)),
        (True, True, True, (TrustState.DEGRADED, 50)),
        (True, True, False, (TrustState.VERIFIED, 75)),
    ],
)
def test_worker_trust_uses_conservative_system_evidence(
    identity_integrity: bool,
    continuity_verified: bool,
    discovery_degraded: bool,
    expected: tuple[TrustState, int],
) -> None:
    result = evaluate_worker_trust(
        identity_integrity=identity_integrity,
        continuity_verified=continuity_verified,
        discovery_degraded=discovery_degraded,
    )

    assert result == expected


def test_security_context_records_system_owned_provenance() -> None:
    context = build_security_context(identity_integrity=False)

    assert context.trust_state is TrustState.REVOKED
    assert tuple((entry.key, entry.value) for entry in context.provenance) == (
        ("identity_integrity", False),
    )
