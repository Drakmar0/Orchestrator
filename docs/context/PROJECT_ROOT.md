# Orchestrator: project root

Last consolidated: 2026-10-06

## Root idea

Orchestrator is a **provider-neutral, local-first control plane** that turns an intent into a controlled execution:

```text
user intent
  -> required capability
  -> eligible provider/worker
  -> privacy and cost policy
  -> verifiable authorization
  -> execution
  -> durable evidence and audit
```

Its purpose is not merely to call an AI model. Its purpose is to maintain user control while coordinating models, local tools, workers, tasks, and eventually local/cloud continuity.

The durable product promise is:

- the same task can eventually continue across PC, cloud coordination, and mobile access;
- private work stays local unless an explicit policy allows otherwise;
- no model or retrieved text can grant itself permission;
- every consequential action has a bounded authorization and an audit trail;
- availability, presence, authorization, model selection, and execution remain separate concepts.

## Architecture layers

### 1. Intent and task state

Represents the user's task, ordered instructions, checkpoints, results, and resumable state. Today most continuity is supplied by repository documents and task history. A durable runtime coordinator that survives an offline PC is still future work.

### 2. Capability and provider fabric

Describes what a model or worker can do, where it runs, what privacy classes it accepts, its availability, and its billing class. A provider is eligible only when it satisfies the declared constraints.

### 3. Policy and authorization

Separates selection from permission. Policy can reject an option before any network call. An action that changes state requires a verifiable, narrow, short-lived authorization; a model's proposal is never sufficient.

### 4. Workers and execution

Workers perform bounded local or remote actions. Their availability is temporary and must not be confused with permission. Current V0.2-C1 work authorizes one local read-only worker-status action; general tool execution is not implemented.

### 5. Evidence, audit, and recovery

Records decisions, grants, use, outcomes, and failures. Future hybrid continuity and the security sentinel require durable, queryable records and safe recovery paths.

## Current product boundary

Orchestrator Core owns only generic orchestration capabilities:

- provider/model capability records;
- privacy and zero-cost-by-default policy;
- deterministic routing and eligibility;
- worker identity and status;
- verifiable authorization grants;
- audit evidence;
- future task continuity, MCP integration, and supervised security monitoring.

It does **not** own a restaurant brand, menu, QR artwork, AR catalog, health application, or another product's business rules.

## Relationship with Gonzalinni and GonzalinniAR

Gonzalinni conversations helped expose real needs: continuity, multiple AI providers, QR/AR workflows, controlled local execution, and handoffs between planning and implementation. That history is valuable as product discovery.

The physical boundary remains strict:

- Orchestrator repository: `C:\Users\gocub\Documents\Orchestrator`
- GonzalinniAR repository: `C:\Users\gocub\Documents\Projects\GonzalinniAR`

GonzalinniAR may later consume Orchestrator through a stable generic interface. The repositories are not merged, and product-specific code does not enter Orchestrator Core by default.

## VitalBody isolation

VitalBody IA is unrelated to the Orchestrator/Gonzalinni lineage and remains isolated at:

`C:\Users\gocub\Documents\VitalBodyIA`

Its conversations, continuity file, health-domain details, reference-analysis material, and code must not be used as Orchestrator context unless the user explicitly requests a narrowly scoped integration.

## Local and cloud meaning

"Local + cloud" is an architectural target, not a switch that is already complete:

- **Local today:** repository, database-backed core, tests, local providers/workers, and Codex tasks operating on the checked-out code.
- **Cloud today:** remote model providers can be represented and selected only under the implemented eligibility rules. This does not create persistent task continuity.
- **Future hybrid:** an independently available coordinator stores task state and coordinates local/cloud workers while preserving explicit authorization, privacy, cost, and audit boundaries.

The persistent coordinator, mobile access, private synchronization, budgeted paid providers, and off-PC security sentinel are not yet deployed.

## Canonical design sources

- `docs/superpowers/specs/2026-09-29-orchestrator-ai-mcp-roadmap-design.md`
- `docs/superpowers/specs/2026-09-30-orchestrator-v0.2-a-model-fabric-design.md`
- `docs/superpowers/specs/2026-10-01-orchestrator-hybrid-continuity-design.md`
- `docs/superpowers/specs/2026-10-02-orchestrator-v0.2-c1-authorization-core-design.md`

Use `CURRENT_STATE.md` to distinguish implemented behavior from approved design and future direction.

