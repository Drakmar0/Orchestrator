"""Small WebAuthn verification boundary; raw browser responses stay ephemeral."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import options_to_json
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    UserVerificationRequirement,
)


class LocalApprovalVerificationError(ValueError):
    """The local passkey ceremony could not be verified."""


@dataclass(frozen=True, slots=True)
class CeremonyOptions:
    challenge: bytes
    public_options_json: str


@dataclass(frozen=True, slots=True)
class VerifiedCredential:
    credential_id: bytes
    public_key: bytes
    sign_count: int


@dataclass(frozen=True, slots=True)
class VerifiedAssertion:
    credential_id: bytes
    sign_count: int


class LocalWebAuthnVerifier:
    def begin_registration(
        self, actor_id: UUID, excluded_ids: tuple[bytes, ...], rp_id: str
    ) -> CeremonyOptions:
        try:
            options = generate_registration_options(
                rp_id=rp_id,
                rp_name="Orchestrator local",
                user_name=str(actor_id),
                user_id=actor_id.bytes,
                authenticator_selection=AuthenticatorSelectionCriteria(
                    user_verification=UserVerificationRequirement.REQUIRED,
                ),
                exclude_credentials=[PublicKeyCredentialDescriptor(id=value) for value in excluded_ids],
            )
            return CeremonyOptions(options.challenge, options_to_json(options))
        except Exception:
            raise LocalApprovalVerificationError("passkey verification failed") from None

    def verify_registration(
        self, response_json: str, challenge: bytes, origin: str, rp_id: str
    ) -> VerifiedCredential:
        try:
            verified = verify_registration_response(
                credential=response_json,
                expected_challenge=challenge,
                expected_origin=origin,
                expected_rp_id=rp_id,
                require_user_verification=True,
            )
            return VerifiedCredential(
                verified.credential_id,
                verified.credential_public_key,
                verified.sign_count,
            )
        except Exception:
            raise LocalApprovalVerificationError("passkey verification failed") from None

    def begin_authentication(
        self, credential_ids: tuple[bytes, ...], rp_id: str
    ) -> CeremonyOptions:
        try:
            options = generate_authentication_options(
                rp_id=rp_id,
                allow_credentials=[PublicKeyCredentialDescriptor(id=value) for value in credential_ids],
                user_verification=UserVerificationRequirement.REQUIRED,
            )
            return CeremonyOptions(options.challenge, options_to_json(options))
        except Exception:
            raise LocalApprovalVerificationError("passkey verification failed") from None

    def verify_authentication(
        self,
        response_json: str,
        challenge: bytes,
        credential: VerifiedCredential,
        origin: str,
        rp_id: str,
    ) -> VerifiedAssertion:
        try:
            verified = verify_authentication_response(
                credential=response_json,
                expected_challenge=challenge,
                expected_origin=origin,
                expected_rp_id=rp_id,
                credential_public_key=credential.public_key,
                credential_current_sign_count=credential.sign_count,
                require_user_verification=True,
            )
            if verified.credential_id != credential.credential_id:
                raise LocalApprovalVerificationError("passkey verification failed")
            return VerifiedAssertion(verified.credential_id, verified.new_sign_count)
        except Exception:
            raise LocalApprovalVerificationError("passkey verification failed") from None
