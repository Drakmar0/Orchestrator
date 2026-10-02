"""One selected model invocation with fail-closed policy and durable facts."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from types import MappingProxyType

from orchestrator.model_fabric.contracts import (
    ModelDescriptor,
    ModelErrorCode,
    ModelInvocationError,
    ModelInvocationRecord,
    ModelInvocationStatus,
    ModelRequest,
    ModelResponse,
    ModelSelection,
)
from orchestrator.model_fabric.policy import enforce_policy
from orchestrator.model_fabric.ports import ModelAuditPort, ModelProviderPort


class ModelInvocationService:
    def __init__(
        self,
        registry: Mapping[ModelSelection, tuple[ModelDescriptor, ModelProviderPort]],
        audit: ModelAuditPort,
        clock: Callable[[], datetime],
    ) -> None:
        self._registry = MappingProxyType(dict(registry))
        self._audit = audit
        self._clock = clock

    def invoke(
        self,
        request: ModelRequest,
        selection: ModelSelection,
        *,
        preflight: Callable[[], None] | None = None,
    ) -> ModelResponse:
        entry = self._registry.get(selection)
        if entry is None or (
            entry[0].provider_id != selection.provider_id
            or entry[0].model_id != selection.model_id
        ):
            code = ModelErrorCode.DESTINATION_NOT_CONFIGURED
            self._record(request, selection, None, 0, ModelInvocationStatus.DENIED, code)
            raise ModelInvocationError(code) from None

        descriptor, provider = entry
        try:
            enforce_policy(request, descriptor)
        except ModelInvocationError as error:
            self._record(
                request, selection, descriptor, 0, ModelInvocationStatus.DENIED,
                error.code,
            )
            raise error from None

        self._record(request, selection, descriptor, 0, ModelInvocationStatus.STARTED)
        try:
            if preflight is not None:
                preflight()
            provider.prepare()
            if preflight is not None:
                preflight()
            response = provider.generate(request)
            if (
                not isinstance(response, ModelResponse)
                or response.request_id != request.request_id
                or response.selection != selection
            ):
                raise ModelInvocationError(ModelErrorCode.INVALID_RESPONSE)
        except ModelInvocationError as error:
            self._record(
                request, selection, descriptor, 1, ModelInvocationStatus.FAILED,
                error.code,
            )
            raise error from None
        except Exception:
            code = ModelErrorCode.PROVIDER_FAILURE
            self._record(
                request, selection, descriptor, 1, ModelInvocationStatus.FAILED,
                code,
            )
            raise ModelInvocationError(code) from None

        self._record(
            request, selection, descriptor, 1, ModelInvocationStatus.SUCCEEDED,
            response=response,
        )
        return response

    def _record(
        self,
        request: ModelRequest,
        selection: ModelSelection,
        descriptor: ModelDescriptor | None,
        sequence: int,
        status: ModelInvocationStatus,
        error_code: ModelErrorCode | None = None,
        *,
        response: ModelResponse | None = None,
    ) -> None:
        try:
            values = dict(
                request_id=request.request_id,
                sequence=sequence,
                status=status,
                occurred_at=self._clock(),
                selection=selection,
                locality=descriptor.locality if descriptor else None,
                data_classification=request.data_classification,
                reported_version=(
                    response.reported_version if response else (
                        descriptor.version if descriptor else None
                    )
                ),
                error_code=error_code,
            )
            if response is not None:
                values["usage"] = response.usage
                values["cost"] = response.cost
            self._audit.append(ModelInvocationRecord(**values))
        except Exception:
            raise ModelInvocationError(ModelErrorCode.AUDIT_FAILURE) from None
