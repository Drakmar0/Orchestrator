"""Locality requires a managed Ollama child, not an arbitrary loopback socket."""

from __future__ import annotations

import importlib
import json
import os
import socket
import sys
from pathlib import Path

import pytest

from orchestrator.infrastructure.model_fabric.http_transport import HttpResponse
from orchestrator.model_fabric.contracts import ModelErrorCode, ModelInvocationError


def runtime_module():
    return importlib.import_module("orchestrator.infrastructure.model_fabric.ollama_runtime")


class FakeProcess:
    def __init__(self):
        self.returncode = None
        self.pid = 12345
        self.terminated = 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated += 1
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode


class FakeTransport:
    def __init__(self, names=("qwen:latest",)):
        self.names = names
        self.calls = []
        self.timeouts = []

    def get(self, endpoint, headers, timeout_seconds, max_response_bytes):
        self.calls.append(endpoint)
        self.timeouts.append(timeout_seconds)
        body = json.dumps({"models": [{"name": name} for name in self.names]}).encode()
        return HttpResponse(200, body)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_managed_child_forces_no_cloud_and_does_not_inherit_secret(monkeypatch, tmp_path) -> None:
    module = runtime_module()
    executable = tmp_path / "ollama.exe"
    executable.write_bytes(b"stub")
    monkeypatch.setenv("OLLAMA_DEBUG_LOG_REQUESTS", "1")
    monkeypatch.setenv("OLLAMA_API_KEY", "secret")
    monkeypatch.setenv("OLLAMA_MODELS", "C:\\untrusted-model-store")
    spawned = []
    process = FakeProcess()

    def fake_popen(args, **kwargs):
        spawned.append((args, kwargs))
        return process

    monkeypatch.setattr(module.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(module, "_listener_owner_pid", lambda _port: process.pid)
    transport = FakeTransport()
    port = free_port()
    runtime = module.ManagedOllamaRuntime(executable, port, transport)
    runtime.start()
    runtime.verify_installed("qwen:latest")
    assert len(spawned) == 1
    assert spawned[0][0] == [str(executable), "serve"]
    env = spawned[0][1]["env"]
    assert env["OLLAMA_NO_CLOUD"] == "1"
    assert env["OLLAMA_HOST"] == f"127.0.0.1:{port}"
    assert "OLLAMA_DEBUG_LOG_REQUESTS" not in env
    assert "OLLAMA_API_KEY" not in env
    assert "OLLAMA_MODELS" not in env
    assert transport.calls == [f"http://127.0.0.1:{port}/api/tags"]
    assert transport.timeouts == [30]
    runtime.stop()
    assert process.terminated == 1


def test_existing_foreign_socket_is_rejected_before_spawn(monkeypatch, tmp_path) -> None:
    module = runtime_module()
    executable = tmp_path / "ollama.exe"
    executable.write_bytes(b"stub")
    spawned = []
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: spawned.append(a))
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        runtime = module.ManagedOllamaRuntime(
            executable, occupied.getsockname()[1], FakeTransport()
        )
        with pytest.raises(ModelInvocationError) as exc:
            runtime.start()
    assert exc.value.code is ModelErrorCode.UNAVAILABLE
    assert spawned == []


def test_dead_child_or_missing_installed_model_blocks_content(monkeypatch, tmp_path) -> None:
    module = runtime_module()
    executable = tmp_path / "ollama.exe"
    executable.write_bytes(b"stub")
    process = FakeProcess()
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: process)
    monkeypatch.setattr(module, "_listener_owner_pid", lambda _port: process.pid)
    transport = FakeTransport(names=("other:latest",))
    runtime = module.ManagedOllamaRuntime(executable, free_port(), transport)
    runtime.start()
    with pytest.raises(ModelInvocationError) as absent:
        runtime.verify_installed("qwen:latest")
    assert absent.value.code is ModelErrorCode.DESTINATION_NOT_CONFIGURED
    process.returncode = 1
    with pytest.raises(ModelInvocationError) as dead:
        runtime.verify_installed("other:latest")
    assert dead.value.code is ModelErrorCode.UNAVAILABLE
    assert len(transport.calls) == 1


def test_managed_child_can_use_an_explicit_local_model_store(monkeypatch, tmp_path) -> None:
    module = runtime_module()
    executable = tmp_path / "ollama.exe"
    executable.write_bytes(b"stub")
    model_store = tmp_path / "models"
    model_store.mkdir()
    process = FakeProcess()
    spawned = []
    monkeypatch.setattr(
        module.subprocess, "Popen",
        lambda args, **kwargs: spawned.append(kwargs) or process,
    )
    runtime = module.ManagedOllamaRuntime(
        executable, free_port(), FakeTransport(), model_store=model_store,
    )
    runtime.start()
    assert spawned[0]["env"]["OLLAMA_MODELS"] == str(model_store)
    runtime.stop()


def test_model_list_waits_briefly_for_the_managed_listener(monkeypatch, tmp_path) -> None:
    module = runtime_module()
    executable = tmp_path / "ollama.exe"
    executable.write_bytes(b"stub")
    process = FakeProcess()
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: process)
    owners = iter([None, None, process.pid, process.pid])
    monkeypatch.setattr(module, "_listener_owner_pid", lambda _port: next(owners))
    transport = FakeTransport()
    runtime = module.ManagedOllamaRuntime(executable, free_port(), transport)
    runtime.start()
    runtime.verify_installed("qwen:latest")
    assert len(transport.calls) == 1
    runtime.stop()


@pytest.mark.parametrize("model_id", ["model:cloud", "model-cloud"])
def test_cloud_named_model_is_rejected_without_network(monkeypatch, tmp_path, model_id) -> None:
    module = runtime_module()
    executable = tmp_path / "ollama.exe"
    executable.write_bytes(b"stub")
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: FakeProcess())
    transport = FakeTransport(names=(model_id,))
    runtime = module.ManagedOllamaRuntime(executable, free_port(), transport)
    runtime.start()
    with pytest.raises(ModelInvocationError) as exc:
        runtime.verify_installed(model_id)
    assert exc.value.code is ModelErrorCode.PRIVACY_DENIED
    assert transport.calls == []


def test_foreign_listener_owner_blocks_model_list_and_content(monkeypatch, tmp_path) -> None:
    module = runtime_module()
    executable = tmp_path / "ollama.exe"
    executable.write_bytes(b"stub")
    process = FakeProcess()
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: process)
    monkeypatch.setattr(module, "_listener_owner_pid", lambda _port: process.pid + 1)
    transport = FakeTransport()
    runtime = module.ManagedOllamaRuntime(executable, free_port(), transport)
    runtime.start()
    with pytest.raises(ModelInvocationError) as exc:
        runtime.verify_installed("qwen:latest")
    assert exc.value.code is ModelErrorCode.UNAVAILABLE
    assert transport.calls == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows TCP owner API")
def test_windows_listener_owner_matches_actual_process() -> None:
    module = runtime_module()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        assert module._listener_owner_pid(listener.getsockname()[1]) == os.getpid()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows TCP owner API")
def test_windows_established_connection_owner_matches_server_process() -> None:
    module = runtime_module()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with socket.create_connection(listener.getsockname()) as client:
            with listener.accept()[0] as accepted:
                assert module._established_owner_pid(
                    listener.getsockname()[1], client.getsockname()[1]
                ) == os.getpid()
                assert accepted.getpeername() == client.getsockname()
