"""Direct, bounded HTTP used only inside model provider adapters."""

from __future__ import annotations

import http.client
import json
import math
import socket
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from orchestrator.model_fabric.contracts import ModelErrorCode, ModelInvocationError


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status_code: int
    body: bytes


class BoundedHttpTransport:
    def get(
        self,
        endpoint: str,
        headers: Mapping[str, str],
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> HttpResponse:
        return self._send(
            "GET", endpoint, headers, None, timeout_seconds, max_response_bytes
        )

    def post_json(
        self,
        endpoint: str,
        headers: Mapping[str, str],
        payload: Mapping[str, object],
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> HttpResponse:
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            raise ModelInvocationError(ModelErrorCode.REQUEST_REJECTED) from None
        return self._send(
            "POST", endpoint, headers, body, timeout_seconds, max_response_bytes
        )

    def post_json_guarded(
        self,
        endpoint: str,
        headers: Mapping[str, str],
        payload: Mapping[str, object],
        timeout_seconds: float,
        max_response_bytes: int,
        connection_guard: Callable[[socket.socket], bool],
    ) -> HttpResponse:
        """Prove ownership of the established socket before sending the body."""
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            raise ModelInvocationError(ModelErrorCode.REQUEST_REJECTED) from None
        return self._send(
            "POST", endpoint, headers, body, timeout_seconds, max_response_bytes,
            connection_guard=connection_guard,
        )

    def _send(
        self,
        method: str,
        endpoint: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout_seconds: float,
        max_response_bytes: int,
        connection_guard: Callable[[socket.socket], bool] | None = None,
    ) -> HttpResponse:
        if (
            not isinstance(timeout_seconds, (float, int))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or not isinstance(max_response_bytes, int)
            or max_response_bytes <= 0
        ):
            raise ModelInvocationError(ModelErrorCode.REQUEST_REJECTED) from None
        try:
            parts = urlsplit(endpoint)
            host, port = parts.hostname, parts.port
            if (
                parts.scheme not in {"http", "https"}
                or not host
                or not parts.netloc
                or parts.username is not None
                or parts.password is not None
                or parts.query
                or parts.fragment
                or not parts.path.startswith("/")
                or (parts.scheme == "http" and host != "127.0.0.1")
            ):
                raise ValueError("invalid endpoint")
        except (TypeError, ValueError):
            raise ModelInvocationError(ModelErrorCode.REQUEST_REJECTED) from None

        connection = None
        try:
            if parts.scheme == "https":
                connection = http.client.HTTPSConnection(
                    host, port, timeout=timeout_seconds,
                    context=ssl.create_default_context(),
                )
            else:
                connection = http.client.HTTPConnection(
                    host, port, timeout=timeout_seconds,
                )
            outbound_headers = dict(headers)
            outbound_headers["Accept-Encoding"] = "identity"
            if body is not None:
                outbound_headers["Content-Type"] = "application/json"
            path = parts.path
            if connection_guard is not None:
                connection.connect()
                if connection.sock is None or not connection_guard(connection.sock):
                    raise ModelInvocationError(ModelErrorCode.UNAVAILABLE)
            connection.request(method, path, body=body, headers=outbound_headers)
            response = connection.getresponse()
            if 300 <= response.status < 400:
                raise ModelInvocationError(ModelErrorCode.PROVIDER_FAILURE)
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ModelInvocationError(ModelErrorCode.INVALID_RESPONSE)
            content = response.read(max_response_bytes + 1)
            if len(content) > max_response_bytes:
                raise ModelInvocationError(ModelErrorCode.INVALID_RESPONSE)
            return HttpResponse(response.status, content)
        except ModelInvocationError:
            raise
        except TimeoutError:
            raise ModelInvocationError(ModelErrorCode.TIMEOUT) from None
        except Exception:
            raise ModelInvocationError(ModelErrorCode.UNAVAILABLE) from None
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
