"""Own a dedicated loopback Ollama child with cloud delegation disabled."""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import ctypes
from pathlib import Path
from time import monotonic, sleep

from orchestrator.infrastructure.model_fabric.http_transport import BoundedHttpTransport
from orchestrator.model_fabric.contracts import ModelErrorCode, ModelInvocationError


_INHERITED_ENVIRONMENT = (
    "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATHEXT",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOME",
)


def _listener_owner_pid(port: int) -> int | None:
    """Return the Windows PID bound to this exact IPv4 loopback listener."""
    if sys.platform != "win32":
        return None  # Fail closed until another platform has an owner proof.
    try:
        size = ctypes.c_ulong(0)
        query = ctypes.windll.iphlpapi.GetExtendedTcpTable
        query.argtypes = (
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.c_bool,
            ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong,
        )
        query.restype = ctypes.c_ulong
        # TCP_TABLE_OWNER_PID_LISTENER = 3; ERROR_INSUFFICIENT_BUFFER = 122.
        if query(None, ctypes.byref(size), False, socket.AF_INET, 3, 0) != 122:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if query(buffer, ctypes.byref(size), False, socket.AF_INET, 3, 0) != 0:
            return None
        count = struct.unpack_from("<I", buffer.raw, 0)[0]
        if size.value < 4 + count * 24:
            return None
        owners: set[int] = set()
        for index in range(count):
            state, address, local_port, _remote, _remote_port, pid = (
                struct.unpack_from("<6I", buffer.raw, 4 + index * 24)
            )
            if (
                state == 2  # MIB_TCP_STATE_LISTEN
                and socket.ntohs(local_port & 0xFFFF) == port
                and socket.inet_ntoa(struct.pack("<I", address)) == "127.0.0.1"
            ):
                owners.add(pid)
        return next(iter(owners)) if len(owners) == 1 else None
    except Exception:
        return None


def _established_owner_pid(server_port: int, client_port: int) -> int | None:
    """Find the server PID for one established IPv4 loopback connection."""
    if sys.platform != "win32":
        return None
    try:
        size = ctypes.c_ulong(0)
        query = ctypes.windll.iphlpapi.GetExtendedTcpTable
        query.argtypes = (
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.c_bool,
            ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong,
        )
        query.restype = ctypes.c_ulong
        # TCP_TABLE_OWNER_PID_ALL = 5, ERROR_INSUFFICIENT_BUFFER = 122.
        if query(None, ctypes.byref(size), False, socket.AF_INET, 5, 0) != 122:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if query(buffer, ctypes.byref(size), False, socket.AF_INET, 5, 0) != 0:
            return None
        count = struct.unpack_from("<I", buffer.raw, 0)[0]
        if size.value < 4 + count * 24:
            return None
        owners: set[int] = set()
        for index in range(count):
            state, address, local_port, remote, remote_port, pid = (
                struct.unpack_from("<6I", buffer.raw, 4 + index * 24)
            )
            if (
                state == 5  # MIB_TCP_STATE_ESTAB
                and socket.inet_ntoa(struct.pack("<I", address)) == "127.0.0.1"
                and socket.inet_ntoa(struct.pack("<I", remote)) == "127.0.0.1"
                and socket.ntohs(local_port & 0xFFFF) == server_port
                and socket.ntohs(remote_port & 0xFFFF) == client_port
            ):
                owners.add(pid)
        return next(iter(owners)) if len(owners) == 1 else None
    except Exception:
        return None


class ManagedOllamaRuntime:
    def __init__(
        self,
        executable: Path,
        port: int,
        transport: BoundedHttpTransport,
        model_store: Path | None = None,
    ) -> None:
        self._executable = executable
        self._port = port
        self._transport = transport
        self._model_store = model_store
        self._process: subprocess.Popen | None = None

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def start(self) -> None:
        if (
            self._process is not None
            or not self._executable.is_file()
            or not isinstance(self._port, int)
            or not 1 <= self._port <= 65535
            or (
                self._model_store is not None
                and (
                    not isinstance(self._model_store, Path)
                    or not self._model_store.is_absolute()
                    or not self._model_store.is_dir()
                    or str(self._model_store).startswith("\\\\")
                )
            )
        ):
            raise ModelInvocationError(ModelErrorCode.UNAVAILABLE) from None
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as guard:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    guard.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                guard.bind(("127.0.0.1", self._port))
            environment = {
                name: os.environ[name]
                for name in _INHERITED_ENVIRONMENT
                if name in os.environ
            }
            environment["OLLAMA_HOST"] = f"127.0.0.1:{self._port}"
            environment["OLLAMA_NO_CLOUD"] = "1"
            if self._model_store is not None:
                environment["OLLAMA_MODELS"] = str(self._model_store)
            self._process = subprocess.Popen(
                [str(self._executable), "serve"],
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if self._process.poll() is not None:
                self._process = None
                raise ModelInvocationError(ModelErrorCode.UNAVAILABLE)
        except ModelInvocationError:
            raise
        except Exception:
            self._process = None
            raise ModelInvocationError(ModelErrorCode.UNAVAILABLE) from None

    def verify_installed(self, model_id: str) -> None:
        if model_id.lower().endswith((":cloud", "-cloud")):
            raise ModelInvocationError(ModelErrorCode.PRIVACY_DENIED) from None
        process = self._process
        if process is None or process.poll() is not None:
            raise ModelInvocationError(ModelErrorCode.UNAVAILABLE) from None
        owner = _listener_owner_pid(self._port)
        deadline = monotonic() + 10
        while owner is None and process.poll() is None and monotonic() < deadline:
            sleep(0.05)
            owner = _listener_owner_pid(self._port)
        if owner != process.pid:
            raise ModelInvocationError(ModelErrorCode.UNAVAILABLE) from None
        response = self._transport.get(
            self.endpoint + "/api/tags", headers={},
            timeout_seconds=30, max_response_bytes=1_000_000,
        )
        if (
            process.poll() is not None
            or _listener_owner_pid(self._port) != process.pid
            or response.status_code != 200
        ):
            raise ModelInvocationError(ModelErrorCode.UNAVAILABLE) from None
        try:
            data = json.loads(response.body)
            names = {
                model["name"] for model in data["models"]
                if isinstance(model, dict) and isinstance(model.get("name"), str)
            }
            if not isinstance(data["models"], list):
                raise ValueError("invalid model list")
        except (ValueError, TypeError, KeyError):
            raise ModelInvocationError(ModelErrorCode.INVALID_RESPONSE) from None
        if model_id not in names:
            raise ModelInvocationError(ModelErrorCode.DESTINATION_NOT_CONFIGURED) from None

    def connection_is_managed(self, connected: socket.socket) -> bool:
        """Bind prompt delivery to the child that owns the accepted socket."""
        process = self._process
        if process is None or process.poll() is not None:
            return False
        try:
            client_host, client_port = connected.getsockname()[:2]
            server_host, server_port = connected.getpeername()[:2]
            return (
                client_host == server_host == "127.0.0.1"
                and server_port == self._port
                and _established_owner_pid(server_port, client_port) == process.pid
                and process.poll() is None
            )
        except Exception:
            return False

    def stop(self) -> None:
        process, self._process = self._process, None
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
        except Exception:
            raise ModelInvocationError(ModelErrorCode.UNAVAILABLE) from None
