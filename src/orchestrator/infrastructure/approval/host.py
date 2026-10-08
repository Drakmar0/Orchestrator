"""Local-only server runner. No LAN or remote fallback."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from secrets import token_bytes
from urllib.parse import urlsplit
from uuid import uuid4

from starlette.applications import Starlette
from sqlalchemy.orm import Session
import uvicorn

from orchestrator.approval.identity import LocalIdentityService
from orchestrator.approval.requests import LocalApprovalService
from orchestrator.authorization.service import ActionAuthorizationService
from orchestrator.infrastructure.approval.local_http import create_local_approval_app
from orchestrator.infrastructure.approval.port import LocalPasskeyApprovalPort
from orchestrator.infrastructure.approval.postgresql import PostgreSQLLocalApprovalStore
from orchestrator.infrastructure.approval.webauthn_verifier import LocalWebAuthnVerifier
from orchestrator.infrastructure.authorization.postgresql import PostgreSQLAuthorizationStore
from orchestrator.workers.registry import WorkerRegistry


def compose_local_approval_app(
    session_factory: Callable[[], Session], workers: WorkerRegistry, port: int,
    *, clock: Callable[[], datetime] | None = None,
    random_bytes: Callable[[int], bytes] = token_bytes,
) -> Starlette:
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError("invalid local port")
    origin = f"http://localhost:{port}"
    now = clock or (lambda: datetime.now(timezone.utc))
    verifier = LocalWebAuthnVerifier()
    store = PostgreSQLLocalApprovalStore(session_factory)
    identity = LocalIdentityService(
        store, verifier, now, random_bytes, origin=origin,
    )
    port_adapter = LocalPasskeyApprovalPort(store, now)
    approval = LocalApprovalService(
        store, verifier, now, port_adapter.notify, origin=origin,
    )
    authorization = PostgreSQLAuthorizationStore(
        session_factory, require_local_session=True,
    )
    actions = ActionAuthorizationService(
        port_adapter, authorization, workers, now, uuid4,
    )
    app = create_local_approval_app(identity, approval, actions)
    app.state.approval_port = port_adapter
    return app


def run_local_approval_host(app: Starlette, port: int) -> None:
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError("invalid local port")
    if urlsplit(app.state.identity.origin).port != port:
        raise ValueError("local origin port mismatch")
    try:
        code, challenge_id, options = app.state.identity.start_first_enrollment()
    except Exception:
        # An existing local actor has no bootstrap code to display.
        pass
    else:
        app.state.bootstrap = (challenge_id, options)
        print("Orchestrator local enrollment code (shown once):", code)
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)
