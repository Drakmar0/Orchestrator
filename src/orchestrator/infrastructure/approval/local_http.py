"""Same-origin loopback browser surface for one passkey-approved Worker read."""

from __future__ import annotations

import asyncio
from base64 import urlsafe_b64decode
from dataclasses import dataclass
import json
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from orchestrator.approval.identity import LocalIdentityService
from orchestrator.approval.requests import LocalApprovalService
from orchestrator.authorization.contracts import (
    ActionLocality, ActionOperation, ActionProposal, AuthorizationError,
    VerifiedActorContext,
)
from orchestrator.authorization.service import ActionAuthorizationService
from orchestrator.infrastructure.authorization.postgresql import PostgreSQLAuthorizationStore


_COOKIE = "orchestrator_session"
_MAX_BODY = 16 * 1024
_STATIC = Path(__file__).resolve().parent / "static"
_CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"


@dataclass(slots=True)
class _Operation:
    actor: VerifiedActorContext
    proposal: ActionProposal
    created_at: float
    state: str = "PENDING"
    result: dict[str, str] | None = None
    error: str | None = None


def _failure(status: int) -> JSONResponse:
    return JSONResponse({"error": "local request unavailable"}, status_code=status)


async def _body(request: Request, required: set[str]) -> dict[str, Any]:
    length = request.headers.get("content-length")
    if length is not None:
        try:
            if int(length) > _MAX_BODY:
                raise HTTPException(413)
        except ValueError:
            raise HTTPException(400) from None
    chunks = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > _MAX_BODY:
            raise HTTPException(413)
        chunks.append(chunk)
    raw = b"".join(chunks)
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400) from None
    if not isinstance(value, dict) or set(value) != required:
        raise HTTPException(400)
    return value


def _uuid(value: Any) -> UUID:
    if not isinstance(value, str):
        raise HTTPException(400)
    try:
        parsed = UUID(value)
    except ValueError:
        raise HTTPException(400) from None
    if str(parsed) != value:
        raise HTTPException(400)
    return parsed


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_BODY:
        raise HTTPException(400)
    return value


def _bytes(value: Any) -> bytes:
    encoded = _text(value)
    try:
        return urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except (ValueError, UnicodeEncodeError):
        raise HTTPException(400) from None


def _session(request: Request, *, mutate: bool = False) -> tuple[str, VerifiedActorContext]:
    token = request.cookies.get(_COOKIE)
    if not token:
        raise HTTPException(401)
    actor = request.app.state.identity.resolve_session(token)
    if actor is None:
        raise HTTPException(401)
    if mutate and not request.app.state.identity.verify_csrf(
        token, request.headers.get("x-orchestrator-csrf", ""),
    ):
        raise HTTPException(403)
    return token, actor


def _action_id(request: Request) -> UUID:
    return _uuid(request.path_params["action_id"])


async def _index(request: Request) -> Response:
    return Response((_STATIC / "index.html").read_text(encoding="utf-8"), media_type="text/html")


async def _script(request: Request) -> Response:
    return Response((_STATIC / "app.js").read_text(encoding="utf-8"), media_type="application/javascript")


async def _enrollment_options(request: Request) -> Response:
    bootstrap = request.app.state.bootstrap
    if bootstrap is None:
        raise HTTPException(404)
    challenge_id, options = bootstrap
    return JSONResponse({"challenge_id": str(challenge_id),
                         "options": json.loads(options.public_options_json)})


async def _enroll(request: Request) -> Response:
    data = await _body(request, {"code", "challenge_id", "response"})
    challenge_id = _uuid(data["challenge_id"])
    bootstrap = request.app.state.bootstrap
    if bootstrap is None or challenge_id != bootstrap[0]:
        raise HTTPException(403)
    _, recovery_key = request.app.state.identity.finish_first_enrollment(
        _text(data["code"]), json.dumps(data["response"]), challenge_id,
    )
    request.app.state.bootstrap = None
    return JSONResponse({"recovery_key": recovery_key})


async def _login_begin(request: Request) -> Response:
    data = await _body(request, {"credential_id"})
    challenge_id, options = request.app.state.identity.begin_login(_bytes(data["credential_id"]))
    return JSONResponse({"challenge_id": str(challenge_id),
                         "options": json.loads(options.public_options_json)})


async def _login_complete(request: Request) -> Response:
    data = await _body(request, {"challenge_id", "response"})
    _, token, csrf = request.app.state.identity.finish_login(
        _uuid(data["challenge_id"]), json.dumps(data["response"]),
    )
    result = JSONResponse({"csrf": csrf})
    result.set_cookie(_COOKIE, token, httponly=True, samesite="strict", path="/",
                      max_age=15 * 60)
    return result


async def _recovery_begin(request: Request) -> Response:
    data = await _body(request, {"recovery_key"})
    challenge_id, options = request.app.state.identity.begin_recovery(
        _text(data["recovery_key"]),
    )
    return JSONResponse({"challenge_id": str(challenge_id),
                         "options": json.loads(options.public_options_json)})


async def _recovery_complete(request: Request) -> Response:
    data = await _body(request, {"recovery_key", "challenge_id", "response"})
    rotated_key = request.app.state.identity.recover_local_actor(
        _text(data["recovery_key"]), json.dumps(data["response"]),
        _uuid(data["challenge_id"]),
    )
    result = JSONResponse({"recovery_key": rotated_key})
    result.delete_cookie(_COOKIE, path="/")
    return result


async def _sensitive_assertion(request: Request, purpose: str) -> Response:
    token, _ = _session(request, mutate=True)
    await _body(request, set())
    challenge_id, options = request.app.state.identity.begin_sensitive_operation(
        token, purpose,
    )
    return JSONResponse({"challenge_id": str(challenge_id),
                         "options": json.loads(options.public_options_json)})


async def _add_key_assertion(request: Request) -> Response:
    return await _sensitive_assertion(request, "ADD_KEY")


async def _add_key_begin(request: Request) -> Response:
    token, _ = _session(request, mutate=True)
    data = await _body(request, {"challenge_id", "response"})
    challenge_id, options = request.app.state.identity.begin_add_credential(
        token, _uuid(data["challenge_id"]), json.dumps(data["response"]),
    )
    return JSONResponse({"challenge_id": str(challenge_id),
                         "options": json.loads(options.public_options_json)})


async def _add_key_complete(request: Request) -> Response:
    token, _ = _session(request, mutate=True)
    data = await _body(request, {"challenge_id", "response"})
    request.app.state.identity.finish_add_credential(
        token, _uuid(data["challenge_id"]), json.dumps(data["response"]),
    )
    return JSONResponse({"state": "ADDED"})


async def _revoke_key_assertion(request: Request) -> Response:
    return await _sensitive_assertion(request, "REVOKE_KEY")


async def _revoke_key(request: Request) -> Response:
    token, _ = _session(request, mutate=True)
    data = await _body(request, {"challenge_id", "response", "credential_id"})
    request.app.state.identity.revoke_credential(
        token, _uuid(data["challenge_id"]), json.dumps(data["response"]),
        _bytes(data["credential_id"]),
    )
    return JSONResponse({"state": "REVOKED"})


async def _logout(request: Request) -> Response:
    token, _ = _session(request, mutate=True)
    await _body(request, set())
    request.app.state.identity.logout(token)
    result = JSONResponse({"state": "LOGGED_OUT"})
    result.delete_cookie(_COOKIE, path="/")
    return result


async def _execute(app: Starlette, operation: _Operation) -> None:
    try:
        grant_id = await asyncio.to_thread(
            app.state.actions.request_grant, operation.actor, operation.proposal,
        )
        operation.state = "GRANTED"
        view = await asyncio.to_thread(
            app.state.actions.read_worker_status,
            operation.actor, operation.proposal, grant_id,
        )
        operation.result = {
            "worker_id": str(view.worker_id), "status": view.status.value,
            "health": view.health.value, "observed_at": view.observed_at.isoformat(),
        }
        operation.state = "COMPLETED"
    except AuthorizationError as error:
        operation.error = error.code.value
        operation.state = "RESULT_UNCERTAIN" if operation.state == "GRANTED" else "FAILED"
    except Exception:
        operation.error = "RESULT_UNCERTAIN"
        operation.state = "RESULT_UNCERTAIN"


async def _start_action(request: Request) -> Response:
    _, actor = _session(request, mutate=True)
    data = await _body(request, {"worker_id"})
    worker_id = _uuid(data["worker_id"])
    proposal = ActionProposal(
        action_id=uuid4(), operation=ActionOperation.WORKER_STATUS_READ,
        resource_id=worker_id, locality=ActionLocality.LOCAL,
    )
    current = monotonic()
    operations = request.app.state.operations
    for previous_id, previous in tuple(operations.items()):
        if current - previous.created_at > 600 and previous.state != "PENDING":
            operations.pop(previous_id, None)
    if len(operations) >= 100 or sum(
        1 for previous in operations.values()
        if previous.actor == actor and previous.state == "PENDING"
    ) >= 1:
        raise HTTPException(429)
    operation = _Operation(actor, proposal, current)
    request.app.state.operations[proposal.action_id] = operation
    asyncio.create_task(_execute(request.app, operation))
    return JSONResponse({"action_id": str(proposal.action_id),
                         "worker_id": str(worker_id),
                         "operation": proposal.operation.value,
                         "state": "PENDING"}, status_code=202)


async def _read_action(request: Request) -> Response:
    token, actor = _session(request)
    action_id = _action_id(request)
    operation = request.app.state.operations.get(action_id)
    if operation is not None and operation.actor != actor:
        raise HTTPException(404)
    try:
        view = request.app.state.approval.read_request(token, action_id)
    except Exception:
        if operation is not None and operation.state == "PENDING":
            return JSONResponse({
                "action_id": str(action_id),
                "worker_id": str(operation.proposal.resource_id),
                "operation": operation.proposal.operation.value,
                "state": "PENDING",
            })
        raise
    payload: dict[str, Any] = {
        "action_id": str(view.action_id), "worker_id": str(view.worker_id),
        "operation": view.operation, "state": view.state,
        "expires_at": view.expires_at.isoformat(),
    }
    if operation is None and view.state == "APPROVED":
        payload["state"] = "RESULT_UNCERTAIN"
    elif operation is not None:
        if operation.state in {"FAILED", "RESULT_UNCERTAIN", "COMPLETED"}:
            payload["state"] = operation.state
            if operation.state == "FAILED":
                if view.state == "APPROVED":
                    payload["state"] = "RESULT_UNCERTAIN"
                elif view.state in {"DENIED", "EXPIRED"}:
                    payload["state"] = view.state
            if operation.error:
                payload["error"] = operation.error
            if operation.result is not None:
                payload["result"] = operation.result
                operation.result = None
                operation.state = "RESULT_UNCERTAIN"
    return JSONResponse(payload)


async def _assertion_begin(request: Request) -> Response:
    token, _ = _session(request, mutate=True)
    await _body(request, set())
    challenge_id, options = request.app.state.approval.begin_assertion(token, _action_id(request))
    return JSONResponse({"challenge_id": str(challenge_id),
                         "options": json.loads(options.public_options_json)})


async def _approve(request: Request) -> Response:
    token, _ = _session(request, mutate=True)
    data = await _body(request, {"challenge_id", "response"})
    request.app.state.approval.approve(
        token, _action_id(request), _uuid(data["challenge_id"]),
        json.dumps(data["response"]),
    )
    return JSONResponse({"state": "APPROVED"})


async def _deny(request: Request) -> Response:
    token, _ = _session(request, mutate=True)
    await _body(request, set())
    request.app.state.approval.deny(token, _action_id(request))
    return JSONResponse({"state": "DENIED"})


def create_local_approval_app(
    identity: LocalIdentityService,
    approval: LocalApprovalService,
    action_service: ActionAuthorizationService,
) -> Starlette:
    origin = identity.origin
    if origin != approval.origin or origin != f"http://localhost:{urlsplit(origin).port}":
        raise ValueError("local origin mismatch")
    if isinstance(action_service, ActionAuthorizationService):
        authority = action_service._store
        if (not isinstance(authority, PostgreSQLAuthorizationStore)
            or not authority._require_local_session):
            raise ValueError("local session guard required")
    app = Starlette(routes=[
        Route("/", _index), Route("/app.js", _script),
        Route("/api/enrollment/options", _enrollment_options),
        Route("/api/enrollment/complete", _enroll, methods=["POST"]),
        Route("/api/login/begin", _login_begin, methods=["POST"]),
        Route("/api/login/complete", _login_complete, methods=["POST"]),
        Route("/api/recovery/begin", _recovery_begin, methods=["POST"]),
        Route("/api/recovery/complete", _recovery_complete, methods=["POST"]),
        Route("/api/credentials/add/assertion", _add_key_assertion, methods=["POST"]),
        Route("/api/credentials/add/begin", _add_key_begin, methods=["POST"]),
        Route("/api/credentials/add/complete", _add_key_complete, methods=["POST"]),
        Route("/api/credentials/revoke/assertion", _revoke_key_assertion, methods=["POST"]),
        Route("/api/credentials/revoke", _revoke_key, methods=["POST"]),
        Route("/api/logout", _logout, methods=["POST"]),
        Route("/api/actions", _start_action, methods=["POST"]),
        Route("/api/actions/{action_id}", _read_action),
        Route("/api/actions/{action_id}/assertion", _assertion_begin, methods=["POST"]),
        Route("/api/actions/{action_id}/approve", _approve, methods=["POST"]),
        Route("/api/actions/{action_id}/deny", _deny, methods=["POST"]),
    ])
    app.state.identity = identity
    app.state.approval = approval
    app.state.actions = action_service
    app.state.operations = {}
    app.state.bootstrap = None

    async def boundary(request: Request, call_next):
        try:
            hosts = request.headers.getlist("host")
            if hosts != [urlsplit(origin).netloc]:
                return _failure(403)
            origins = request.headers.getlist("origin")
            if request.method not in {"GET", "HEAD"}:
                if origins != [origin]:
                    return _failure(403)
            elif origins and origins != [origin]:
                return _failure(403)
            response = await call_next(request)
        except HTTPException as error:
            response = _failure(error.status_code)
        except Exception:
            response = _failure(403)
        response.headers["content-security-policy"] = _CSP
        response.headers["cache-control"] = "no-store"
        response.headers["x-content-type-options"] = "nosniff"
        response.headers["referrer-policy"] = "no-referrer"
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=boundary)
    return app
