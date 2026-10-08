# Orchestrator V0.2-C1b Local Passkey Approval Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the existing single local `WORKER_STATUS_READ` grant depend on a fresh, verifiable human passkey approval.

**Architecture:** A loopback-only local web host conducts WebAuthn ceremonies and derives the actor from a server-side session. PostgreSQL owns single-use challenges and pending requests; a `TrustedApprovalPort` adapter supplies one exact `ApprovalProof` to the existing C1 service, which alone issues and consumes grants before reading the Worker. Authentication, approval, grant issuance, and Worker execution remain separate boundaries.

**Tech Stack:** Python 3.14, Pydantic, SQLAlchemy/PostgreSQL/Alembic, pytest; proposed pinned additions `webauthn==3.0.1`, `starlette==1.7.0`, `uvicorn==0.54.0`, and test-only `httpx==0.28.1`. Use native browser WebAuthn APIs and local static assets; no external JavaScript service. Verify package resolution and Windows runtime before retaining these pins. The [WebAuthn project](https://github.com/duo-labs/py_webauthn) exposes maintained server verification; [PyPI](https://pypi.org/project/webauthn/) lists Python >=3.10. [Starlette](https://pypi.org/project/starlette/) and [Uvicorn](https://pypi.org/project/uvicorn/) list Python 3.14 support.

**Spec:** `docs/superpowers/specs/2026-10-05-orchestrator-v0.2-c1b-local-passkey-approval-design.md`.

## Global Constraints

- Only `WORKER_STATUS_READ`, `LOCAL`, one exact `worker_id`; do not add general tools, MCP, sync, mobile, paid providers, camera approval, or an installer.
- Browser/model input never supplies trusted `actor_id`, `session_id`, `ApprovalProof`, or grant. A verified server-side session derives `VerifiedActorContext`.
- Every approval requires a fresh WebAuthn assertion with user verification; validate challenge, credential, actor, session, action, Worker, origin, RP ID, signature, and expiry. Never implement FIDO cryptography by hand.
- Keep `TrustedApprovalPort.confirm(actor, proposal) -> ApprovalProof | None` and the C1 grant lifetime/one-use semantics. No approval, persistence/audit failure, timeout, or restart may read `WorkerRegistry`.
- Store no private key, PIN, biometric, camera image, raw assertion, prompt, Worker response, or secret in PostgreSQL or logs. Only the C1 authorization store writes grants and authorization events.
- Bind the server to `127.0.0.1` only; browser origin and RP ID use `localhost` with the selected local port. Reject other `Host`/`Origin`, cross-site state changes, and LAN exposure. Sessions use opaque cookies with `HttpOnly` and `SameSite=Strict`.
- All durable schema changes follow `0006_v02c_action_grants`; runtime never runs Alembic. Real PostgreSQL tests must prove contention and rollback; do not substitute SQLite.
- Preserve all existing worktrees and `main`. The design branch starts at `eb685d6`, one documentation commit behind current `main`; branch integration is outside this plan and requires separate explicit scope.

## Review Focus

1. A malicious local process sends `Host: attacker.test` or a foreign `Origin`: Task 6 must reject before any challenge or state change.
2. Two valid assertions race for one challenge/request: Task 5 must yield at most one approved request and one proof in real PostgreSQL.
3. The process dies after marking a request approved but before C1 persists its grant: Tasks 5 and 7 must expose uncertainty, never replay or read automatically.
4. Recovery races grant consumption: Task 4 must revoke only still-unused grants atomically with identity/session reset; Task 7 must prove no second read.
5. Browser closes, session expires, clock fails, or PostgreSQL disappears during confirmation: Tasks 5–7 must fail closed, sanitize errors, and leave no Worker read.

---

### Task 1: Verified WebAuthn boundary and package smoke gate

**Files:** Modify `pyproject.toml`; create `src/orchestrator/infrastructure/approval/webauthn_verifier.py`, `src/orchestrator/infrastructure/approval/__init__.py`; test `tests/infrastructure/approval/test_webauthn_verifier.py`.

**Interfaces:** `CeremonyOptions(challenge: bytes, public_options_json: str)`; `VerifiedCredential(credential_id: bytes, public_key: bytes, sign_count: int)`; `VerifiedAssertion(credential_id: bytes, sign_count: int)` as frozen/slotted records. `LocalWebAuthnVerifier.begin_registration(actor_id: UUID, excluded_ids: tuple[bytes, ...], rp_id: str) -> CeremonyOptions`, `verify_registration(response_json: str, challenge: bytes, origin: str, rp_id: str) -> VerifiedCredential`, `begin_authentication(credential_ids: tuple[bytes, ...], rp_id: str) -> CeremonyOptions`, `verify_authentication(response_json: str, challenge: bytes, credential: VerifiedCredential, origin: str, rp_id: str) -> VerifiedAssertion`. Require `user_verification=REQUIRED` for both ceremonies.

- [ ] Add the pinned dependencies in an isolated worktree environment; resolve/import them on Python 3.14 and inspect the chosen `webauthn` API before writing the wrapper. If resolution fails, stop and revise the plan instead of switching verifiers silently.
- [ ] Write RED tests `test_registration_rejects_wrong_origin_rp_and_missing_uv`, `test_authentication_rejects_replay_bad_signature_and_missing_uv`, and `test_verified_records_exclude_raw_assertion`; use the maintained library's test vectors/controlled authenticator, not mocked cryptographic success.
- [ ] Run `python -m pytest tests/infrastructure/approval/test_webauthn_verifier.py -q -p no:cacheprovider --basetemp=.pytest_cache/temp/c1b-webauthn-red`; verify functional absence is the sole RED cause.
- [ ] Implement the four wrapper methods with `generate_*_options` and `verify_*_response`; translate verifier exceptions to one sanitized local approval error and never log raw responses.
- [ ] Run the focused test GREEN and the existing `tests/authorization`; commit only Task 1 files as `feat: verify local passkey ceremonies`.

### Task 2: Durable identity and request schema

**Files:** Create `src/orchestrator/infrastructure/approval/postgresql.py`, `migrations/versions/0007_v02c1b_local_approval.py`; modify `migrations/env.py`, `tests/integration/postgresql/conftest.py`, `tests/infrastructure/operational/postgresql/test_migration_metadata.py`; test `tests/infrastructure/approval/test_postgresql_unit.py`, `tests/integration/postgresql/test_local_approval.py`.

**Interfaces:** `LOCAL_APPROVAL_METADATA` owns six tables: `local_approval_bootstrap` (one-use verifier/expiry), `local_approval_actors` (actor/recovery verifier), `local_approval_credentials` (public key/counter/revocation), `local_approval_sessions` (opaque token digest/CSRF digest/expiry/revocation), `local_approval_challenges` (random challenge, kind, bound IDs, expiry/use), and `local_approval_requests` (`action_id` unique, actor/session/operation/worker, `PENDING|APPROVED|DENIED|EXPIRED`, timestamps, optional `approval_id`). `PostgreSQLLocalApprovalStore(session_factory: Callable[[], Session])` owns short transactions; no runtime migration.

- [ ] Write RED schema/metadata tests for exact migration parent `0006_v02c_action_grants`, one Alembic head, unique challenge/action/credential/token digests, closed operation/status and positive UTC-aware time windows; add a real PostgreSQL fixture at revision `0007_v02c1b_local_approval` without changing older fixtures.
- [ ] Run focused RED without PostgreSQL; implement schema and forward migration, adding metadata to `migrations/env.py`.
- [ ] Run metadata/unit GREEN and real PostgreSQL migration/constraints gate using the existing isolated database fixture; verify old revision fixtures still pass. Do not expose a DSN in output.
- [ ] Commit only Task 2 files as `feat: persist local approval identities and requests`.

### Task 3: Initial enrollment and authenticated sessions

**Files:** Create `src/orchestrator/approval/contracts.py`, `src/orchestrator/approval/identity.py`, `src/orchestrator/approval/__init__.py`; extend `src/orchestrator/infrastructure/approval/postgresql.py`; test `tests/approval/test_identity.py`, `tests/integration/postgresql/test_local_approval.py`.

**Interfaces:** `LocalIdentityService(store: PostgreSQLLocalApprovalStore, verifier: LocalWebAuthnVerifier, clock: Callable[[], datetime], random_bytes: Callable[[int], bytes])`. Methods: `start_first_enrollment() -> tuple[str, UUID, CeremonyOptions]` (one-time code, challenge ID, options), `finish_first_enrollment(code: str, response_json: str, challenge_id: UUID) -> tuple[VerifiedActorContext, str]` (recovery key shown once), `begin_login(credential_id: bytes) -> tuple[UUID, CeremonyOptions]`, `finish_login(challenge_id: UUID, response_json: str) -> tuple[VerifiedActorContext, str, str]` (session token and CSRF token), `resolve_session(token: str) -> VerifiedActorContext | None`, `logout(token: str) -> None`. The store retains only SHA-256 digests of random 24-byte bootstrap/32-byte session tokens and a verifier of a random 32-byte recovery key; compare in constant time. Plan defaults: bootstrap 10 minutes, ceremony 2 minutes, session 15 minutes, five failed bootstrap attempts per code; all times from injected UTC clock.

- [ ] Write RED for missing/reused/expired bootstrap, first actor uniqueness under two concurrent registrations, rejected bad WebAuthn result, fresh login/UV, opaque cookie token lookup, expiry/logout, secret redaction, and a failing clock/database. Assert no `VerifiedActorContext` on any failed path.
- [ ] Run focused RED; implement atomic challenge use plus first-actor insert, session creation/lookup/revocation, and bounded attempts. Bind the newly generated actor ID to the stored registration challenge. Only the trusted local host calls `start_first_enrollment()` at startup and displays its code in the initiating console/window; no HTTP response exposes it. The service consumes only verified records returned by Task 1.
- [ ] Run focused GREEN and real PostgreSQL simultaneous-enrollment/session gates; commit Task 3 files as `feat: enroll local passkey identity and sessions`.

### Task 4: Additional keys and recovery without privilege residue

**Files:** Extend `src/orchestrator/approval/identity.py` and `src/orchestrator/infrastructure/approval/postgresql.py`; test `tests/approval/test_identity.py`, `tests/integration/postgresql/test_local_approval.py`.

**Interfaces:** `begin_sensitive_operation(session_token: str, purpose: str) -> tuple[UUID, CeremonyOptions]` accepts only `ADD_KEY` or `REVOKE_KEY`; `begin_add_credential(session_token: str, fresh_challenge_id: UUID, fresh_assertion_json: str) -> tuple[UUID, CeremonyOptions]`; `finish_add_credential(session_token: str, challenge_id: UUID, response_json: str) -> None`; `revoke_credential(session_token: str, fresh_challenge_id: UUID, fresh_assertion_json: str, credential_id: bytes) -> None`; `begin_recovery(recovery_key: str) -> tuple[UUID, CeremonyOptions]`; `recover_local_actor(recovery_key: str, replacement_response_json: str, challenge_id: UUID) -> str` (rotated recovery key shown once). New key registration/revocation requires a fresh verified assertion for its exact purpose; recovery requires the local interactive boundary and the stored recovery verifier.

- [ ] Write RED for stale session, missing fresh UV, wrong actor/key, last-key revocation (denied outside recovery), lost key, reused recovery key, and two concurrent recoveries. In PostgreSQL real, race recovery against an unused grant and assert credential/session revocation and grant `REVOKED` event commit together; consumed grants remain historical.
- [ ] Run focused RED; implement recovery in one transaction spanning new tables and existing `authorization_grants`/`authorization_events`. Lock target rows and advance event sequence safely; do not call the existing store's separate-transaction `revoke()` inside that transaction.
- [ ] Run focused GREEN plus `tests/integration/postgresql/test_action_authorization.py`; commit Task 4 files as `feat: rotate local passkeys and recover identity`.

### Task 5: Exact pending request and `TrustedApprovalPort`

**Files:** Create `src/orchestrator/approval/requests.py`, `src/orchestrator/infrastructure/approval/port.py`; extend `src/orchestrator/infrastructure/approval/postgresql.py`; test `tests/approval/test_requests.py`, `tests/integration/postgresql/test_local_approval.py`.

**Interfaces:** `LocalPasskeyApprovalPort(store: PostgreSQLLocalApprovalStore, clock: Callable[[], datetime])` exposes `confirm(actor: VerifiedActorContext, proposal: ActionProposal) -> ApprovalProof | None` and `notify(action_id: UUID) -> None`. `LocalApprovalService(store: PostgreSQLLocalApprovalStore, verifier: LocalWebAuthnVerifier, clock: Callable[[], datetime], notifier: Callable[[UUID], None])` exposes `begin_assertion(session_token: str, action_id: UUID) -> tuple[UUID, CeremonyOptions]`, `approve(session_token: str, action_id: UUID, challenge_id: UUID, response_json: str) -> None`, `deny(session_token: str, action_id: UUID) -> None`, and `read_request(session_token: str, action_id: UUID) -> RequestView`. The port persists a 60-second request, waits at most to its deadline outside the UI event loop, and returns one proof only after a verified atomic `PENDING→APPROVED` transition. `RequestView` contains state/action/operation/worker/expiry only, never proof or cookie. The adapter revalidates the actor's session in the store; it does not trust `actor` alone.

- [ ] Write RED for exact actor/session/action/Worker binding, challenge replay, wrong origin/RP/UV, duplicate approval, denial, deadline equality, process interruption, and grant-issuance failure after approval. A request approved but not granted must show uncertainty and must never auto-replay.
- [ ] Run focused RED; implement conditional transition and one-use challenge consumption in one PostgreSQL transaction. Notify only after commit and periodically recheck durable state while waiting, so a lost notification cannot create a false approval or indefinite wait. Process-local signaling is only a wake-up hint.
- [ ] Run focused GREEN and real PostgreSQL two-writer/timeout races; assert exactly one proof and zero Worker reads until C1 grant consumption. Commit Task 5 files as `feat: bind passkey approval to one worker request`.

### Task 6: Loopback interface and host composition

**Files:** Create `src/orchestrator/infrastructure/approval/local_http.py`, `src/orchestrator/infrastructure/approval/host.py`, `src/orchestrator/infrastructure/approval/static/index.html`, `src/orchestrator/infrastructure/approval/static/app.js`; test `tests/infrastructure/approval/test_local_http.py`, `tests/integration/test_local_passkey_worker_status.py`.

**Interfaces:** `create_local_approval_app(identity: LocalIdentityService, approval: LocalApprovalService, action_service: ActionAuthorizationService) -> Starlette`; `run_local_approval_host(app: Starlette, port: int) -> None` binds only `127.0.0.1`. The host creates the exact C1 `ActionProposal` from an authenticated local session and a selected `worker_id`; it never accepts actor/session/grant/proof fields from request JSON. State-changing routes require exact local `Host`/`Origin`, a per-session CSRF header and bounded JSON size (16 KiB). Session cookie is opaque, `HttpOnly`, `SameSite=Strict`; static assets are same-origin with restrictive CSP. Initiation runs the blocking C1 call outside the event loop. Polling is limited to the same session, and a Worker result exists only transiently in memory for that caller.

- [ ] Write RED HTTP tests for missing/foreign `Host` or `Origin`, wrong port, CSRF absence, oversized body, unauthenticated session, another session's request, injected IDs, LAN bind attempt, and a UI that displays exact action/Worker before WebAuthn confirmation. Confirm no CORS or external script source.
- [ ] Run focused RED; implement routes and small static page using browser `navigator.credentials.create/get`, with no network-loaded JS. Keep bootstrap/recovery code out of URLs and logs.
- [ ] Run HTTP GREEN plus local end-to-end worker-read test: verified login + fresh approval produces exactly one four-field view; second use returns `RESULT_UNCERTAIN`; denials and failures never call `WorkerRegistry.get`. Commit Task 6 files as `feat: approve one local worker read with passkey`.

### Task 7: Final security and persistence gate

**Files:** Add targeted cases to `tests/integration/postgresql/test_local_approval.py` and `tests/integration/test_local_passkey_worker_status.py`. Update `docs/context/CURRENT_STATE.md` and `docs/context/DECISION_LEDGER.md` only during a separately approved integration into a branch containing those files.

**Interfaces:** No new production API. Preserve the C1 public surface and migration history.

- [ ] Test malicious/replayed assertions, same action in two sessions, concurrent approve/deny, recovery versus grant consumption, audit/commit failure, browser close, expired request, server restart, unavailable PostgreSQL, and an injected clock failure. For every denial assert no Worker read and no sensitive log/body content.
- [ ] Run focused tests, then `python -m pytest -q -m "not postgres_integration" -p no:cacheprovider --basetemp=.pytest_cache/temp/c1b-final-unit`; run the real PostgreSQL authorization/approval gates with an isolated database and a local masked-credential workflow.
- [ ] Manually verify in a Windows browser with Windows Hello or equivalent, that only loopback is listening, one exact request is shown, interruption never approves, and a second read is denied. If hardware interaction is unavailable, report it as an unpassed release gate, not a pass.
- [ ] Check Alembic has one head, `git diff --check`, changed-file scope, and no secret/raw assertion in persistence/logs. Commit the final tests as `test: verify local passkey approval boundaries`.

## Handoff

This plan needs review before implementation. It is a local C1b approval path, not mobile identity, general tool access, off-PC hosting, the security sentinel, or self-updating. Use this existing feature worktree only after checking its status and comparing its code with current `main`; do not merge/rebase/push without the separately required scope. The default execution method is native task-by-task implementation in this chat, with test-first gates and one whole-branch review, to limit handoff overhead.
