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
    # model_copy(update=...) does not validate; never let an untyped value
    # fall through the locality or privacy branches.
    if not isinstance(request.data_classification, DataClassification):
        raise ModelInvocationError(ModelErrorCode.PRIVACY_DENIED)
    if not isinstance(descriptor.locality, ModelLocality):
        raise ModelInvocationError(ModelErrorCode.PRIVACY_DENIED)
    if not isinstance(descriptor.billing_mode, BillingMode):
        raise ModelInvocationError(ModelErrorCode.BILLING_DENIED)
    if request.data_classification is DataClassification.SECRET:
        raise ModelInvocationError(ModelErrorCode.PRIVACY_DENIED)
    if descriptor.locality is ModelLocality.REMOTE:
        if request.data_classification is not DataClassification.PUBLIC:
            raise ModelInvocationError(ModelErrorCode.PRIVACY_DENIED)
        if descriptor.billing_mode is not BillingMode.FREE:
            raise ModelInvocationError(ModelErrorCode.BILLING_DENIED)
    elif descriptor.locality is ModelLocality.LOCAL:
        if descriptor.billing_mode is not BillingMode.LOCAL:
            raise ModelInvocationError(ModelErrorCode.BILLING_DENIED)
    else:
        raise ModelInvocationError(ModelErrorCode.PRIVACY_DENIED)
