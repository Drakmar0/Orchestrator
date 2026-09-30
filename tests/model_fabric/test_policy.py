"""Fail-closed privacy and billing matrix before provider preparation."""

from __future__ import annotations

import importlib

import pytest


def modules():
    return (
        importlib.import_module("orchestrator.model_fabric.contracts"),
        importlib.import_module("orchestrator.model_fabric.policy"),
    )


@pytest.mark.parametrize(
    ("classification", "locality", "billing", "allowed", "code"),
    [
        ("PUBLIC", "LOCAL", "LOCAL", True, None),
        ("INTERNAL", "LOCAL", "LOCAL", True, None),
        ("PRIVATE", "LOCAL", "LOCAL", True, None),
        ("SECRET", "LOCAL", "LOCAL", False, "PRIVACY_DENIED"),
        ("PUBLIC", "REMOTE", "FREE", True, None),
        ("INTERNAL", "REMOTE", "FREE", False, "PRIVACY_DENIED"),
        ("PRIVATE", "REMOTE", "FREE", False, "PRIVACY_DENIED"),
        ("SECRET", "REMOTE", "FREE", False, "PRIVACY_DENIED"),
        ("PUBLIC", "REMOTE", "PAID", False, "BILLING_DENIED"),
        ("PUBLIC", "REMOTE", "UNKNOWN", False, "BILLING_DENIED"),
        ("PUBLIC", "REMOTE", "LOCAL", False, "BILLING_DENIED"),
        ("PUBLIC", "LOCAL", "FREE", False, "BILLING_DENIED"),
    ],
)
def test_initial_policy_matrix(classification, locality, billing, allowed, code) -> None:
    c, policy = modules()
    request = c.ModelRequest(
        request_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        messages=(c.ModelMessage(role=c.ModelRole.USER, content="hello"),),
        data_classification=c.DataClassification[classification],
    )
    descriptor = c.ModelDescriptor(
        provider_id="provider",
        model_id="model",
        locality=c.ModelLocality[locality],
        billing_mode=c.BillingMode[billing],
    )
    if allowed:
        assert policy.enforce_policy(request, descriptor) is None
    else:
        with pytest.raises(c.ModelInvocationError) as exc:
            policy.enforce_policy(request, descriptor)
        assert exc.value.code.name == code
