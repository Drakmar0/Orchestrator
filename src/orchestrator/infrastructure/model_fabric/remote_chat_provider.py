"""Explicit HTTPS Chat Completions adapter for text-only remote inference."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from orchestrator.infrastructure.model_fabric.http_transport import BoundedHttpTransport
from orchestrator.model_fabric.contracts import (
    CostEstimate,
    CostSource,
    DataClassification,
    FinishReason,
    ModelErrorCode,
    ModelInvocationError,
    ModelRequest,
    ModelResponse,
    ModelSelection,
    ModelUsage,
)
from orchestrator.operational.contracts.common import SecretReference
from orchestrator.operational.ports.secrets import SecretResolver


def _status_error(status: int) -> ModelErrorCode:
    if status in (401, 403):
        return ModelErrorCode.AUTHENTICATION
    if status == 429:
        return ModelErrorCode.QUOTA
    if status in (408, 504):
        return ModelErrorCode.TIMEOUT
    if 400 <= status < 500:
        return ModelErrorCode.REQUEST_REJECTED
    return ModelErrorCode.PROVIDER_FAILURE


def _count(data: dict[str, object], name: str) -> int | None:
    value = data.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("invalid usage")
    return value


class RemoteChatTextProvider:
    def __init__(
        self,
        provider_id: str,
        endpoint: str,
        model_id: str,
        credential_reference: SecretReference,
        secret_resolver: SecretResolver,
        transport: BoundedHttpTransport,
    ) -> None:
        self._provider_id = provider_id
        self._endpoint = endpoint
        self._model_id = model_id
        self._credential_reference = credential_reference
        self._secret_resolver = secret_resolver
        self._transport = transport

    def prepare(self) -> None:
        try:
            parts = urlsplit(self._endpoint)
            if (
                parts.scheme != "https"
                or not parts.hostname
                or not parts.netloc
                or parts.username is not None
                or parts.password is not None
                or parts.query
                or parts.fragment
                or not parts.path.startswith("/")
                or parts.port == 0
                or not self._provider_id
                or not self._model_id
            ):
                raise ValueError("invalid remote configuration")
        except (TypeError, ValueError):
            raise ModelInvocationError(ModelErrorCode.REQUEST_REJECTED) from None

    def generate(self, request: ModelRequest) -> ModelResponse:
        # Defend direct adapter callers as well as service-mediated invocations.
        if request.data_classification is not DataClassification.PUBLIC:
            raise ModelInvocationError(ModelErrorCode.PRIVACY_DENIED) from None
        self.prepare()
        try:
            token = self._secret_resolver.resolve(self._credential_reference)
            if not isinstance(token, str) or not token or "\r" in token or "\n" in token:
                raise ValueError("invalid credential")
        except Exception:
            raise ModelInvocationError(ModelErrorCode.AUTHENTICATION) from None

        payload: dict[str, object] = {
            "model": self._model_id,
            "messages": [
                {"role": message.role.value.lower(), "content": message.content}
                for message in request.messages
            ],
            "stream": False,
            "n": 1,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_output_tokens is not None:
            payload["max_tokens"] = request.max_output_tokens
        response = self._transport.post_json(
            self._endpoint,
            headers={"Authorization": f"Bearer {token}"},
            payload=payload,
            timeout_seconds=60,
            max_response_bytes=1_000_000,
        )
        if response.status_code != 200:
            raise ModelInvocationError(_status_error(response.status_code)) from None
        try:
            data = json.loads(response.body)
            if not isinstance(data, dict):
                raise ValueError("invalid response")
            choices = data["choices"]
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError("invalid choices")
            choice = choices[0]
            if not isinstance(choice, dict):
                raise ValueError("invalid choice")
            message = choice["message"]
            if not isinstance(message, dict):
                raise ValueError("invalid message")
            content = message["content"]
            if (
                message.get("role") != "assistant"
                or not isinstance(content, str)
                or not content
                or "tool_calls" in message
                or "function_call" in message
            ):
                raise ValueError("nontext response")
            reason = choice["finish_reason"]
            if not isinstance(reason, str) or reason in {"tool_calls", "function_call"}:
                raise ValueError("invalid finish reason")
            finish = {
                "stop": FinishReason.STOP,
                "length": FinishReason.LENGTH,
                "content_filter": FinishReason.CONTENT_FILTER,
            }.get(reason, FinishReason.OTHER)
            usage_data = data.get("usage", {})
            if not isinstance(usage_data, dict):
                raise ValueError("invalid usage")
            version = data.get("model")
            if version is not None and not isinstance(version, str):
                raise ValueError("invalid model")
            return ModelResponse(
                request_id=request.request_id,
                selection=ModelSelection(
                    provider_id=self._provider_id, model_id=self._model_id
                ),
                output_text=content,
                finish_reason=finish,
                reported_version=version,
                usage=ModelUsage(
                    input_tokens=_count(usage_data, "prompt_tokens"),
                    output_tokens=_count(usage_data, "completion_tokens"),
                    total_tokens=_count(usage_data, "total_tokens"),
                ),
                cost=CostEstimate(source=CostSource.NOT_AVAILABLE),
            )
        except ModelInvocationError:
            raise
        except Exception:
            raise ModelInvocationError(ModelErrorCode.INVALID_RESPONSE) from None
