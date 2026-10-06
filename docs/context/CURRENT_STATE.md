# Orchestrator: current state

Snapshot verified: 2026-10-06

## Live repository baseline

- Repository: `C:\Users\gocub\Documents\Orchestrator`
- Branch: `main`
- Verified HEAD: `eb685d60905b49b5a6315064fe42ab30eed3f283`
- `origin/main` was at the same commit when this context was consolidated.
- Headline: `fix: enforce grant lifetime and audit missing actor`
- Python package version in `pyproject.toml`: `0.1.0` (package metadata is not the milestone status).
- Latest Alembic migration: `0006_v02c_action_grants`.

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
| V0.2-C1B Local passkey approval | Designed on a separate branch | Design exists on `feature/v0.2-c1b-passkey-approval`; it is not integrated into `main` and is not a production approval UI. |
| V0.2-C2 Private synchronization | Pending | No durable private task synchronization across devices. |
| V0.2-C3 Paid budget | Pending | No explicit paid-provider budget mechanism; paid/unknown billing remains rejected. |
| Hybrid continuity | Design direction only | No persistent off-PC coordinator, mobile continuation, or automatic recovery service is deployed. |
| Security sentinel and supervised self-improvement | Requirement/design on a separate branch | Not implemented or deployed; it must never self-authorize, self-spend, or install generated code. |
| MCP/A2A | Pending | Read-only MCP client comes after authorization/continuity gates; MCP server and A2A are later. |

## What V0.2-C1 does and does not prove

The main branch can represent, persist, serialize, consume, expire, and audit narrowly scoped action grants. It can authorize the approved local read-only worker-status path.

It does not yet provide:

- an authenticated human approval surface suitable for real production use;
- general shell, filesystem, browser, or arbitrary tool authorization;
- a cloud coordinator that remains available while the PC is off;
- mobile approval/continuation;
- autonomous self-modification;
- a complete 24/7 security sentinel.

## Separate worktrees and branches

The repository currently has several historical/milestone worktrees. Their presence does not make their content current. In particular:

- `audit/orchestrator-context-consistency` contains an older documentation alignment commit based on V0.2-B and is behind current `main`; do not merge it blindly.
- `feature/v0.2-c1b-passkey-approval` contains the passkey boundary and the later security-sentinel/autoevolution documentation. Those are approved requirements/design work, but they are not integrated implementation.
- Older V0.1/V0.2 worktrees are retained evidence, not the default place for new work.

Before using any worktree, compare it with `main` and verify its purpose and dirty state.

## Known documentation inconsistency

The root `README.md` still describes V0.1-A as in development and is stale relative to live Git. Some older roadmap/plan status lines may also lag implementation. This context layer records the discrepancy but does not silently rewrite those historical documents. Updating them should be a separate, reviewed documentation task.

## Fresh verification for this consolidation

Verification completed on 2026-10-06:

- Context structure, canonical specification references, and implemented-vs-designed distinctions: passed.
- `git diff --check`: passed.
- Non-PostgreSQL regression suite: **2051 passed, 67 deselected** in 12.23 seconds using a fresh worktree-local pytest base directory.
- PostgreSQL integration suite: not required for documentation-only changes; the last historical claim must not replace a fresh database run when persistence behavior changes.

## Safest next product step

First reconcile and approve the V0.2-C1B passkey/security design against current `main`. Then implement the authenticated local approval boundary with tests before expanding authorization, hybrid continuity, MCP, paid providers, or autonomous update behavior.

