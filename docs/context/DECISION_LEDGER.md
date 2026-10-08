# Orchestrator: decision ledger

Last consolidated: 2026-10-07

This ledger records durable decisions without treating every historical chat statement as current truth.

Status meanings:

- **IMPLEMENTED** — present in the current mainline behavior.
- **APPROVED REQUIREMENT** — user-approved boundary or outcome, not necessarily implemented.
- **APPROVED DESIGN** — design accepted for its stated scope; implementation may be partial.
- **PROPOSED** — direction recorded for later decision.
- **HISTORICAL** — useful origin context, not a current architectural instruction.

## Decisions

### D-001 — Orchestrator is a generic control plane

- Status: **APPROVED REQUIREMENT**
- Decision: Orchestrator Core remains provider-neutral and product-neutral. It coordinates capabilities, policy, authorization, workers, tasks, and audit.
- Consequence: product-specific Gonzalinni or VitalBody behavior does not enter the core by default.
- Sources: project instructions; `PROJECT_ROOT.md`; AI/MCP roadmap.

### D-002 — Selection and authorization are separate

- Status: **IMPLEMENTED**
- Decision: eligibility/routing may choose a candidate, but no model response, provider selection, or worker availability authorizes a state-changing action.
- Consequence: actions require a separate verifiable grant with bounded scope, subject, lifetime, and use.
- Sources: V0.2 roadmap; V0.2-C1 design and implementation.

### D-003 — Privacy and zero cost are conservative defaults

- Status: **IMPLEMENTED**
- Decision: SECRET data goes to no model; PRIVATE stays local; remote providers accept only allowed PUBLIC/INTERNAL data; PAID and UNKNOWN billing are rejected; no silent fallback.
- Consequence: a remote model or nominally available provider is not automatically eligible.
- Sources: `GONZALINNI EXPERIENCE` architecture discussion; V0.2-A/V0.2-B design and code.

### D-004 — V0.2-A is text inference, not tool use

- Status: **IMPLEMENTED**
- Decision: the first model fabric represents text-in/text-out model providers without granting tools or actions.
- Consequence: tool execution must pass through later authorization milestones.
- Sources: V0.2-A design and plan.

### D-005 — V0.2-B routing is deterministic and policy-bound

- Status: **IMPLEMENTED**
- Decision: choose only among eligible providers using declared location, availability, privacy, quota, and billing constraints.
- Consequence: fallback can occur only before content is sent and only to another eligible candidate; it cannot weaken policy.
- Sources: V0.2 roadmap; V0.2-B implementation history.

### D-006 — V0.2-C1 deliberately authorizes one narrow read

- Status: **IMPLEMENTED**
- Decision: the first action authorization covers one local, read-only worker-status operation using a short-lived, single-use grant and audit evidence.
- Consequence: it is evidence for the authorization core, not blanket permission for tools.
- Sources: V0.2-C1 design; commits `46229c9` through `eb685d6`.

### D-007 — Real use requires authenticated human approval

- Status: **IMPLEMENTED** for the local C1 Worker-status read.
- Decision: a local passkey/WebAuthn approval boundary is required before treating approval as production-ready.
- Consequence: C1b now verifies a fresh human passkey assertion for one exact local read, with local identity recovery and key management. This does not authorize general tools, remote/mobile approval, or claim the full product is operational.
- Sources: C1b design; integrated implementation through `79c9878`; 2173 tests on merged `main` with real PostgreSQL and a manual Windows Hello read.

### D-008 — Hybrid continuity needs an off-PC coordinator

- Status: **PROPOSED**
- Decision: true PC/cloud/mobile continuity requires a durable coordinator available independently from the user's PC.
- Consequence: remote model access alone does not create persistent memory or 24/7 operation. Hosting, cost, privacy, and availability need a later explicit decision.
- Sources: hybrid continuity design.

### D-009 — Security sentinel is required before the complete product claim

- Status: **APPROVED REQUIREMENT**
- Decision: the complete product vision includes a 24/7 security sentinel that observes, correlates, alerts, records, and operates outside the PC without inventing local telemetry.
- Consequence: current local code/tests cannot be called the fully operational final product. Sentinel scope, hosting, response policy, and availability tests remain pending.
- Sources: branch commits `1c603cd`, `fad0422`, and `64360b7`.

### D-010 — Self-improvement is supervised

- Status: **APPROVED REQUIREMENT**
- Decision: Orchestrator may detect problems, prepare candidate changes, test them, and record evidence. It may eventually apply only official signed updates covered by a previously approved narrow policy. Major versions, privilege/policy changes, spending, and generated/adapted code require Gonzalo's verifiable approval before installation.
- Consequence: a proposed improvement never grants itself permission.
- Sources: branch commit `f328e45`; hybrid continuity security section.

### D-011 — MCP follows authorization and continuity boundaries

- Status: **PROPOSED**
- Decision: begin with a read-only MCP client only after the authorization foundation; A2A and an MCP server come later.
- Consequence: do not add broad MCP execution merely to imitate another platform's integration surface.
- Sources: AI/MCP roadmap; hybrid continuity design.

### D-012 — Gonzalinni is related by history, not by repository ownership

- Status: **APPROVED REQUIREMENT**
- Decision: Gonzalinni/GonzalinniAR conversations are product-discovery and consumer context for Orchestrator, while the product repository remains at `C:\Users\gocub\Documents\Projects\GonzalinniAR`.
- Consequence: no physical repository fusion and no product-specific core coupling.
- Sources: project organization conversation; Gonzalinni historical chats.

### D-013 — VitalBody remains completely isolated

- Status: **APPROVED REQUIREMENT**
- Decision: VitalBody IA and its continuity/history remain at `C:\Users\gocub\Documents\VitalBodyIA` and are excluded from Orchestrator context.
- Consequence: no cross-reading, copying, or shared repository unless the user explicitly requests a scoped integration.
- Sources: project organization conversation and project instructions.

### D-014 — Chat history is provenance, not runtime memory or authority

- Status: **APPROVED REQUIREMENT**
- Decision: uppercase ChatGPT project conversations remain in ChatGPT; the lowercase local Codex project uses repository context files and live code as its durable bridge.
- Consequence: chats do not need to be moved or duplicated. Durable decisions are synthesized here, and raw history remains referenced in `CHAT_INDEX.md`.
- Sources: current environment-organization task; official ChatGPT/Codex project behavior.

### D-015 — Destructive and history-changing operations require explicit scope

- Status: **APPROVED REQUIREMENT**
- Decision: do not delete/move files or perform merge, push, rebase, amend, squash, reset, or clean operations without the required explicit approval.
- Consequence: context consolidation is documentation-only and preserves every existing chat, branch, worktree, and repository.
- Sources: user instructions; repository workflow rules.

## Updating this ledger

Add or revise an entry only when there is a durable decision. Preserve the old decision when it explains history; mark it superseded and link to the replacement instead of erasing it. Implementation evidence must be verified from live Git and tests before changing a status to **IMPLEMENTED**.

