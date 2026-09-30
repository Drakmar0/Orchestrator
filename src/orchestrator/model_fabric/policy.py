"""Initial privacy and billing policy, evaluated before provider preparation."""

from orchestrator.model_fabric.contracts import (
    BillingMode,
    DataClassification,
    ModelDescriptor,
    ModelErrorCode,
    ModelInvocationError,
    ModelLocality,
    ModelRequest,
)


def enforce_policy(request: ModelRequest, descriptor: ModelDescriptor) -> None:
    if request.data_classification is DataClassification.SECRET:
        raise ModelInvocationError(ModelErrorCode.PRIVACY_DENIED)
    if descriptor.locality is ModelLocality.REMOTE:
        if request.data_classification is not DataClassification.PUBLIC:
            raise ModelInvocationError(ModelErrorCode.PRIVACY_DENIED)
        if descriptor.billing_mode is not BillingMode.FREE:
            raise ModelInvocationError(ModelErrorCode.BILLING_DENIED)
    elif descriptor.billing_mode is not BillingMode.LOCAL:
        raise ModelInvocationError(ModelErrorCode.BILLING_DENIED)
