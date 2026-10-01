"""Text-only Ollama chat adapter; model output never becomes an action."""

from __future__ import annotations

import json
import math

from orchestrator.infrastructure.model_fabric.http_transport import BoundedHttpTransport
from orchestrator.infrastructure.model_fabric.ollama_runtime import ManagedOllamaRuntime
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


def _count(data: dict, name: str) -> int | None:
    value = data.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("invalid token count")
    return value


class OllamaTextProvider:
    def __init__(
        self,
        runtime: ManagedOllamaRuntime,
        model_id: str,
        transport: BoundedHttpTransport,
        *,
        timeout_seconds: float = 60,
    ) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 300
        ):
            raise ModelInvocationError(ModelErrorCode.REQUEST_REJECTED) from None
        self._runtime = runtime
        self._model_id = model_id
        self._transport = transport
        self._timeout_seconds = timeout_seconds

    def prepare(self) -> None:
        self._runtime.verify_installed(self._model_id)

    def generate(self, request: ModelRequest) -> ModelResponse:
        # Also protect direct adapter use outside ModelInvocationService.
        if (
            not isinstance(request.data_classification, DataClassification)
            or request.data_classification is DataClassification.SECRET
        ):
            raise ModelInvocationError(ModelErrorCode.PRIVACY_DENIED) from None
        self.prepare()
        payload: dict[str, object] = {
            "model": self._model_id,
            "messages": [
                {"role": message.role.value.lower(), "content": message.content}
                for message in request.messages
            ],
            "stream": False,
        }
        options: dict[str, object] = {}
        if request.temperature is not None:
            options["temperature"] = request.temperature
        if request.max_output_tokens is not None:
            options["num_predict"] = request.max_output_tokens
        if options:
            payload["options"] = options
        response = self._transport.post_json_guarded(
            self._runtime.endpoint + "/api/chat",
            headers={}, payload=payload,
            timeout_seconds=self._timeout_seconds, max_response_bytes=1_000_000,
            connection_guard=self._runtime.connection_is_managed,
        )
        if response.status_code != 200:
            raise ModelInvocationError(_status_error(response.status_code)) from None
        try:
            data = json.loads(response.body)
            message = data["message"]
            content = message["content"]
            if (
                data.get("done") is not True
                or not isinstance(message, dict)
                or message.get("role") != "assistant"
                or not isinstance(content, str)
                or not content
                or "tool_calls" in message
            ):
                raise ValueError("invalid text response")
            reason = data.get("done_reason")
            if not isinstance(reason, str) or reason == "tool_calls":
                raise ValueError("invalid finish reason")
            finish = {
                "stop": FinishReason.STOP,
                "length": FinishReason.LENGTH,
            }.get(reason, FinishReason.OTHER)
            inbound = _count(data, "prompt_eval_count")
            outbound = _count(data, "eval_count")
            usage = ModelUsage(
                input_tokens=inbound,
                output_tokens=outbound,
                total_tokens=(inbound + outbound if inbound is not None and outbound is not None else None),
            )
            return ModelResponse(
                request_id=request.request_id,
                selection=ModelSelection(provider_id="ollama", model_id=self._model_id),
                output_text=content,
                finish_reason=finish,
                usage=usage,
                cost=CostEstimate(source=CostSource.NOT_AVAILABLE),
            )
        except ModelInvocationError:
            raise
        except Exception:
            raise ModelInvocationError(ModelErrorCode.INVALID_RESPONSE) from None
