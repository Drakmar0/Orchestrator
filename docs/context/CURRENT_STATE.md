# Orchestrator: current state

Snapshot verified: 2026-10-07

## Live repository baseline

- Repository: `C:\Users\gocub\Documents\Orchestrator`
- Branch: `main`
- Verified C1b integration commit: `79c9878` (followed by this context update).
- Headline: local passkey approval integrated into `main`.
- Python package version in `pyproject.toml`: `0.1.0` (package metadata is not the milestone status).
- Latest Alembic migration: `0007_v02c1b_local_approval`.

Always recheck these values at task start; this file is a snapshot, not a substitute for Git.

## Milestone reality

| Milestone | State | What that means |
|---|---|---|
| V0.1-A Foundation Kernel | Implemented | Core domain/contracts and initial vertical slice exist. |
| V0.1-B Capability Registry | Implemented | Capability/provider registration and qualification foundations exist. |
| V0.1-C Operational Core | Implemented | Persistence, qualification, readiness, migrations, and failure-injection work were closed. |
| V0.2-A Model Fabric | Implemented | Text-only model/provider representation with conservative privacy and billing boundaries; no tools. |
| V0.2-B Selection and Limits | Implemented | Deterministic eligibility/routing with availability, privacy, quota, and zero-cost defaults. |
| V0.2-C1 Authorization Core | Implemented in core | Verifiable, short-lived, single-use authorization for one local read-only worker-status action, with persistence and audit. |
| V0.2-C1B Local passkey approval | Implemented on `main` for one local read | Loopback WebAuthn/Windows Hello identity, recovery, key management and fresh approval authorize one exact Worker-status read; no installer or remote access. |
| V0.2-C2 Private synchronization | Pending | No durable private task synchronization across devices. |
| V0.2-C3 Paid budget | Pending | No explicit paid-provider budget mechanism; paid/unknown billing remains rejected. |
| Hybrid continuity | Design direction only | No persistent off-PC coordinator, mobile continuation, or automatic recovery service is deployed. |
| Security sentinel and supervised self-improvement | Approved requirement/design | Not implemented or deployed; it must never self-authorize, self-spend, or install generated code. |
| MCP/A2A | Pending | Read-only MCP client comes after authorization/continuity gates; MCP server and A2A are later. |

## What V0.2-C1/C1b does and does not prove

The main branch can represent, persist, serialize, consume, expire, and audit narrowly scoped action grants. C1b adds a local human approval surface with passkey verification for the approved read-only Worker-status path. This is a verified local slice, not a deployable complete assistant.

It does not yet provide:

- general shell, filesystem, browser, or arbitrary tool authorization;
- a cloud coordinator that remains available while the PC is off;
- mobile approval/continuation;
- autonomous self-modification;
- a complete 24/7 security sentinel.

## Separate worktrees and branches

The repository currently has several historical/milestone worktrees. Their presence does not make their content current. In particular:

- `audit/orchestrator-context-consistency` contains an older documentation alignment commit based on V0.2-B and is behind current `main`; do not merge it blindly.
- `feature/v0.2-c1b-passkey-approval` is retained as the implementation worktree after its code was integrated into `main`. Its security-sentinel/autoevolution documents remain requirements/design, not running services.
- Older V0.1/V0.2 worktrees are retained evidence, not the default place for new work.

Before using any worktree, compare it with `main` and verify its purpose and dirty state.

## Known documentation inconsistency

The root `README.md` still describes V0.1-A as in development and is stale relative to live Git. Some older roadmap/plan status lines may also lag implementation. This context layer records the discrepancy but does not silently rewrite those historical documents. Updating them should be a separate, reviewed documentation task.

## Fresh verification for C1b integration

Verification completed on 2026-10-07 after the C1b merge:

- Full suite on merged `main` with temporary real PostgreSQL: **2173 passed**.
- Local Windows Hello registration, login and one exact Worker read were manually exercised before integration. Recovery and key-management HTTP flows passed automated controlled-authenticator tests with real PostgreSQL; their browser ceremonies were not manually retested.
- Alembic has one head: `0007_v02c1b_local_approval`.

## Safest next product step

Define the next private-continuity boundary and off-PC coordinator with explicit privacy, hosting, cost, recovery and authorization decisions before implementing C2 or mobile access. MCP, paid providers, general tools and autonomous update behavior remain later work.

