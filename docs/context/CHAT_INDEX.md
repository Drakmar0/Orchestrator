# Orchestrator: conversation provenance index

Last reviewed: 2026-10-06

## Purpose

ChatGPT and local Codex projects have separate histories. This index lets the local repository retain the useful lineage without moving, cloning, or pasting entire conversations.

The repository context files are the working synthesis. The original conversations remain provenance and can be revisited when an exact decision, attachment, or wording matters.

## Coverage states

- **Reviewed** — relevant turns were inspected and durable decisions were synthesized.
- **Classified** — enough content was inspected to place the conversation, but it is not a canonical technical source.
- **Empty/failed** — no useful project context was present.
- **Pending source** — visible in screenshots or remembered by title, but not available in the current thread inventory; a link/export is needed before extracting decisions.

## ChatGPT project: ORCHESTRATOR

Project identity: `g-p-6ac16b043da88191b00fbc067970103d`

| Conversation | ID | Coverage | Durable use |
|---|---|---|---|
| App QR con AR | `6a741089-a4fc-83e9-90c7-3b2b47ed28a0` | Reviewed | Historical GonzalinniAR consumer workflow, static PWA/QR/AR, and planning/implementation handoffs. Not Orchestrator Core code. |
| Logo GONZALINNI | `6a7a881b-85f8-83e9-8094-2d73240b3b08` | Classified | Product/brand history; preserve approved identity and real assets. Not a core architectural source. |
| Continuar Gonzalinni Experience | `6a98e7f5-5328-83e9-a3b9-b956d437b3c0` | Classified | Gonzalinni product continuation and origin context. |
| Crear QR para logo | `6a829cdc-8a2c-83e9-ba3c-79e3ce015cd8` | Classified | Product requirement that QR output be real and verifiable; not core scope. |
| GonzalinniAR Continuación | `6a7717d0-1c34-83e9-bf70-94f37b175ed7` | Classified | Product continuation; conceptually related, physically separate. |
| Crear logo definitivo | `6a87608c-8568-83e9-ba73-9a359199d8a0` | Classified | Historical design assets/specification; not core scope. |

## Projectless ChatGPT conversations with durable relevance

| Conversation | ID | Coverage | Durable use |
|---|---|---|---|
| GONZALINNI EXPERIENCE | `6a94ea81-4bbc-83e9-abe5-898e67a68f83` | Reviewed | Primary origin of the provider-neutral model fabric, privacy/billing defaults, separation of model output from authorization, and V0.2 sequencing. |
| Organizar Chat Work Codex Proyectos | `6ac0083d-06b8-83e8-b89c-b535f316c7a0` | Reviewed | Establishes the physical separation of Orchestrator, GonzalinniAR, and VitalBody and the no-duplicate/no-move rule. |

## Local Codex conversations

| Conversation | ID | Coverage | Durable use |
|---|---|---|---|
| Orchestrator | `01a090af-145c-7d71-928f-08a8b3dd9c87` | Reviewed for recent milestone history | V0.2-C1 execution history and later passkey, security-sentinel, safe-update, and supervised-autoevolution requirements. Git remains the implementation authority. |
| Configurar Orchestrator | `01a0fe1b-b774-748d-8d03-26cb4185101e` | Empty/failed | Ended at a usage-limit failure; no durable context extracted. |
| Editar Orchestrator | `01a10393-1e40-7326-a166-e18ed1737022` | Empty/failed | No substantive content. |
| Organiza proyectos y entornos | `01a1091c-ab78-7360-b30e-60d54212dfe9` | Reviewed/current | Environment separation, correction of the chat-moving misconception, and approval of this repository context bridge. |

## Sources visible in screenshots but not currently addressable

The titles below appeared in the user's screenshots, but no current conversation record was available to inspect directly:

- `Implementar bloque comercial de Gonz...`
- `Implementa modalidades comerciales`

They appear to be GonzalinniAR Work tasks. Treat them as product implementation history, not Orchestrator Core context, until the user supplies their conversation links or exports. Do not infer technical decisions from their titles alone.

## What was intentionally not copied

- Entire transcripts, screenshots, and generated images.
- Repeated conversational instructions already represented by a current decision.
- Product-specific logo, menu, QR, AR, and commerce details that do not generalize to Orchestrator Core.
- Any VitalBody conversation or file.
- Claims contradicted by live Git.

## How to add future context

When a conversation creates a durable decision:

1. Record its title and ID here.
2. Add or revise the smallest relevant entry in `DECISION_LEDGER.md`.
3. Update `CURRENT_STATE.md` only after implementation is verified.
4. Keep detailed design in a versioned specification under `docs/superpowers/specs/`.
5. Leave the original conversation in its existing ChatGPT/Codex project; do not duplicate it merely to simulate shared memory.

