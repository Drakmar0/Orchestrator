"""Controlled authenticator vectors for the local WebAuthn boundary."""

import hashlib
import json
from dataclasses import fields
from uuid import uuid4

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import bytes_to_base64url


ORIGIN = "http://localhost:8123"
RP_ID = "localhost"


def verifier_module():
    from orchestrator.infrastructure.approval import webauthn_verifier

    return webauthn_verifier


def _client_data(kind: str, challenge: bytes, origin: str = ORIGIN) -> bytes:
    return json.dumps(
        {"type": kind, "challenge": bytes_to_base64url(challenge), "origin": origin},
        separators=(",", ":"),
    ).encode()


def _key_material():
    private = ec.generate_private_key(ec.SECP256R1())
    numbers = private.public_key().public_numbers()
    cose = cbor2.dumps(
        {1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")}
    )
    return private, cose


def _registration(challenge: bytes, *, uv: bool = True, origin: str = ORIGIN,
                  rp_id: str = RP_ID,
                  credential_id: bytes = b"controlled-credential-id"):
    private, cose = _key_material()
    flags = 0x41 | (0x04 if uv else 0)
    auth_data = (
        hashlib.sha256(rp_id.encode()).digest()
        + bytes([flags])
        + (1).to_bytes(4, "big")
        + bytes(16)
        + len(credential_id).to_bytes(2, "big")
        + credential_id
        + cose
    )
    attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
    response = {
        "id": bytes_to_base64url(credential_id),
        "rawId": bytes_to_base64url(credential_id),
        "type": "public-key",
        "response": {
            "clientDataJSON": bytes_to_base64url(_client_data("webauthn.create", challenge, origin)),
            "attestationObject": bytes_to_base64url(attestation),
        },
    }
    return json.dumps(response), private


def _assertion(challenge: bytes, private, *, uv: bool = True, origin: str = ORIGIN,
               rp_id: str = RP_ID, count: int = 2, credential_id: bytes = b"controlled-credential-id"):
    client_data = _client_data("webauthn.get", challenge, origin)
    auth_data = hashlib.sha256(rp_id.encode()).digest() + bytes([0x01 | (0x04 if uv else 0)]) + count.to_bytes(4, "big")
    signature = private.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
    return json.dumps({
        "id": bytes_to_base64url(credential_id),
        "rawId": bytes_to_base64url(credential_id),
        "type": "public-key",
        "response": {
            "clientDataJSON": bytes_to_base64url(client_data),
            "authenticatorData": bytes_to_base64url(auth_data),
            "signature": bytes_to_base64url(signature),
        },
    })


def test_registration_rejects_wrong_origin_rp_and_missing_uv():
    module = verifier_module()
    verifier = module.LocalWebAuthnVerifier()
    options = verifier.begin_registration(uuid4(), (), RP_ID)
    public = json.loads(options.public_options_json)
    assert public["authenticatorSelection"]["userVerification"] == "required"
    assert options.challenge
    response, _ = _registration(options.challenge)
    credential = verifier.verify_registration(response, options.challenge, ORIGIN, RP_ID)
    assert credential.credential_id == b"controlled-credential-id"
    assert credential.public_key
    assert credential.sign_count == 1
    cases = (
        (_registration(options.challenge, origin="http://other.local")[0], ORIGIN, RP_ID),
        (_registration(options.challenge, rp_id="other.local")[0], ORIGIN, RP_ID),
        (_registration(options.challenge, uv=False)[0], ORIGIN, RP_ID),
    )
    for bad, origin, rp_id in cases:
        with pytest.raises(module.LocalApprovalVerificationError, match="passkey verification failed") as error:
            verifier.verify_registration(bad, options.challenge, origin, rp_id)
        assert error.value.__cause__ is None


def test_authentication_rejects_replay_bad_signature_and_missing_uv():
    module = verifier_module()
    verifier = module.LocalWebAuthnVerifier()
    registration_challenge = verifier.begin_registration(uuid4(), (), RP_ID).challenge
    registration, private = _registration(registration_challenge)
    credential = verifier.verify_registration(registration, registration_challenge, ORIGIN, RP_ID)
    options = verifier.begin_authentication((credential.credential_id,), RP_ID)
    public = json.loads(options.public_options_json)
    assert public["userVerification"] == "required"
    valid = _assertion(options.challenge, private)
    verified = verifier.verify_authentication(valid, options.challenge, credential, ORIGIN, RP_ID)
    assert verified.credential_id == credential.credential_id
    assert verified.sign_count == 2
    changed_key, _ = _key_material()
    cases = (
        (valid, b"different-challenge", credential),
        (valid, options.challenge, module.VerifiedCredential(credential.credential_id, credential.public_key, 2)),
        (_assertion(options.challenge, changed_key), options.challenge, credential),
        (_assertion(options.challenge, private, uv=False), options.challenge, credential),
        (_assertion(options.challenge, private, count=1), options.challenge, credential),
        (_assertion(options.challenge, private, origin="http://other.local"), options.challenge, credential),
        (_assertion(options.challenge, private, rp_id="other.local"), options.challenge, credential),
        (_assertion(options.challenge, private, credential_id=b"other-credential"), options.challenge, credential),
    )
    for bad, challenge, stored in cases:
        with pytest.raises(module.LocalApprovalVerificationError, match="passkey verification failed"):
            verifier.verify_authentication(bad, challenge, stored, ORIGIN, RP_ID)


def test_verified_records_exclude_raw_assertion():
    module = verifier_module()
    verifier = module.LocalWebAuthnVerifier()
    challenge = verifier.begin_registration(uuid4(), (), RP_ID).challenge
    registration, private = _registration(challenge)
    credential = verifier.verify_registration(registration, challenge, ORIGIN, RP_ID)
    assert {field.name for field in fields(credential)} == {"credential_id", "public_key", "sign_count"}
    auth_challenge = verifier.begin_authentication((credential.credential_id,), RP_ID).challenge
    raw = _assertion(auth_challenge, private)
    assertion = verifier.verify_authentication(raw, auth_challenge, credential, ORIGIN, RP_ID)
    assert {field.name for field in fields(assertion)} == {"credential_id", "sign_count"}
    assert raw not in repr(assertion)
