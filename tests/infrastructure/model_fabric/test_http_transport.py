"""Bounded direct HTTP for model adapters, with no redirects or proxy use."""

from __future__ import annotations

import importlib
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from orchestrator.model_fabric.contracts import ModelErrorCode, ModelInvocationError


def transport_module():
    return importlib.import_module("orchestrator.infrastructure.model_fabric.http_transport")


@contextmanager
def server(status=200, body=b'{"ok":true}', headers=None):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.command, self.path, b"", dict(self.headers)))
            self._reply()

        def do_POST(self):
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.command, self.path, payload, dict(self.headers)))
            self._reply()

        def _reply(self):
            self.send_response(status)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", seen
    finally:
        httpd.shutdown()
        thread.join(timeout=3)
        httpd.server_close()


def test_post_sends_json_directly_to_loopback_with_timeout_and_limit(monkeypatch) -> None:
    transport = transport_module().BoundedHttpTransport()
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:8080")
    with server() as (base, seen):
        reply = transport.post_json(
            base + "/api/chat",
            headers={"X-Test": "yes"},
            payload={"model": "qwen", "stream": False},
            timeout_seconds=2,
            max_response_bytes=100,
        )
    assert (reply.status_code, reply.body) == (200, b'{"ok":true}')
    assert len(seen) == 1
    assert seen[0][:2] == ("POST", "/api/chat")
    assert json.loads(seen[0][2]) == {"model": "qwen", "stream": False}
    assert seen[0][3]["Accept-Encoding"] == "identity"


def test_get_reads_local_model_list_without_body() -> None:
    transport = transport_module().BoundedHttpTransport()
    with server(body=b'{"models":[]}') as (base, seen):
        reply = transport.get(
            base + "/api/tags", headers={}, timeout_seconds=2,
            max_response_bytes=100,
        )
    assert reply.body == b'{"models":[]}'
    assert seen[0][:3] == ("GET", "/api/tags", b"")


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.com/api/chat",
        "http://localhost:11434/api/chat",
        "ftp://example.com/api/chat",
        "https://user:secret@example.com/v1/chat/completions",
        "https://example.com/v1/chat/completions?key=secret",
        "https://example.com/v1/chat/completions#fragment",
    ],
)
def test_endpoint_validation_rejects_unsafe_configuration(endpoint) -> None:
    transport = transport_module().BoundedHttpTransport()
    with pytest.raises(ModelInvocationError) as exc:
        transport.get(endpoint, headers={}, timeout_seconds=2, max_response_bytes=100)
    assert exc.value.code is ModelErrorCode.REQUEST_REJECTED
    assert "secret" not in str(exc.value)


def test_redirect_is_rejected_not_followed() -> None:
    transport = transport_module().BoundedHttpTransport()
    with server(status=302, headers={"Location": "https://evil.invalid/collect"}) as (base, seen):
        with pytest.raises(ModelInvocationError) as exc:
            transport.get(base + "/api/tags", headers={}, timeout_seconds=2, max_response_bytes=100)
    assert exc.value.code is ModelErrorCode.PROVIDER_FAILURE
    assert len(seen) == 1


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (b"x" * 101, {}),
        (b"compressed", {"Content-Encoding": "gzip"}),
    ],
)
def test_oversized_or_encoded_body_is_rejected(body, headers) -> None:
    transport = transport_module().BoundedHttpTransport()
    with server(body=body, headers=headers) as (base, _):
        with pytest.raises(ModelInvocationError) as exc:
            transport.get(base + "/api/tags", headers={}, timeout_seconds=2, max_response_bytes=100)
    assert exc.value.code is ModelErrorCode.INVALID_RESPONSE


def test_connection_timeout_is_sanitized(monkeypatch) -> None:
    module = transport_module()

    class TimeoutConnection:
        def __init__(self, *_args, **_kwargs):
            raise TimeoutError("token=secret in external trace")

    monkeypatch.setattr(module.http.client, "HTTPConnection", TimeoutConnection)
    with pytest.raises(ModelInvocationError) as exc:
        module.BoundedHttpTransport().get(
            "http://127.0.0.1:11435/api/tags", headers={},
            timeout_seconds=2, max_response_bytes=100,
        )
    assert exc.value.code is ModelErrorCode.TIMEOUT
    assert "secret" not in str(exc.value)


def test_guarded_post_checks_connected_socket_before_sending_body() -> None:
    transport = transport_module().BoundedHttpTransport()
    checked = []
    with server() as (base, seen):
        reply = transport.post_json_guarded(
            base + "/api/chat", headers={}, payload={"content": "private"},
            timeout_seconds=2, max_response_bytes=100,
            connection_guard=lambda connected: checked.append(
                (connected.getsockname(), connected.getpeername())
            ) or True,
        )
    assert reply.status_code == 200
    assert len(checked) == 1
    assert checked[0][1][0] == "127.0.0.1"
    assert len(seen) == 1


def test_guarded_post_does_not_send_body_when_connection_is_foreign() -> None:
    transport = transport_module().BoundedHttpTransport()
    with server() as (base, seen):
        with pytest.raises(ModelInvocationError) as exc:
            transport.post_json_guarded(
                base + "/api/chat", headers={}, payload={"content": "private"},
                timeout_seconds=2, max_response_bytes=100,
                connection_guard=lambda _connected: False,
            )
    assert exc.value.code is ModelErrorCode.UNAVAILABLE
    assert seen == []
