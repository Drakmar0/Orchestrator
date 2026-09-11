from uuid import UUID
import pytest

from pydantic import ValidationError


def test_identity_contract() -> None:
    from orchestrator.contracts.identity import Identity, IdentityType

    identity = Identity(
        identity_type=IdentityType.SYSTEM,
        name="Orchestrator",
        owner="system",
        origin="local",
        trust_level=100,
        status="ACTIVE",
        provenance={"source": "bootstrap"},
    )

    assert isinstance(identity.identity_id, UUID)
    assert identity.identity_type is IdentityType.SYSTEM
    assert identity.name == "Orchestrator"


def test_identity_is_immutable() -> None:
    from orchestrator.contracts.identity import Identity, IdentityType

    identity = Identity(
        identity_type=IdentityType.SYSTEM,
        name="Orchestrator",
        owner="system",
        origin="local",
        trust_level=100,
        status="ACTIVE",
        provenance={"source": "bootstrap"},
    )

    with pytest.raises(ValidationError):
        identity.name = "Alterado"


def test_identity_rejects_unknown_fields() -> None:
    from orchestrator.contracts.identity import Identity, IdentityType

    with pytest.raises(ValidationError):
        Identity(
            identity_type=IdentityType.SYSTEM,
            name="Orchestrator",
            owner="system",
            origin="local",
            trust_level=100,
            status="ACTIVE",
            provenance={"source": "bootstrap"},
            campo_desconocido=True,
        )
