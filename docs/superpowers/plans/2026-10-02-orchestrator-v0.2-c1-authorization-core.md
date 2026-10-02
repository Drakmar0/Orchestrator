# Orchestrator V0.2-C1 Action Authorization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Exigir una aprobación explícita, verificable y de un solo uso antes de consultar localmente el estado de un Worker.

**Architecture:** Contratos cerrados separan propuesta, actor autenticado, prueba del canal confiable y grant. Un almacén PostgreSQL consume el grant y registra la decisión en una sola transacción antes de que el servicio consulte `WorkerRegistry`; si cualquier límite falla, no hay lectura.

**Tech Stack:** Python 3.14, Pydantic, SQLAlchemy, PostgreSQL/Alembic y pytest del proyecto. Ninguna dependencia nueva ni interfaz de aprobación de producción.

**Spec:** `docs/superpowers/specs/2026-10-02-orchestrator-v0.2-c1-authorization-core-design.md`; conserva las fronteras de `2026-09-29-orchestrator-ai-mcp-roadmap-design.md`.

## Global Constraints

- Sólo `WORKER_STATUS_READ` sobre un `worker_id` exacto y `LOCAL`; sin wildcard, shell, MCP, sincronización privada, gasto ni ejecución general.
- El host, no la salida del modelo, aporta `VerifiedActorContext`. El servicio llama directamente a `TrustedApprovalPort`; no recibe una prueba desde el proponente.
- Prueba UTC no futura de hasta 60 segundos; grant de un uso con expiración máxima de diez minutos desde su emisión; `now >= expires_at` deniega.
- Consumo y evento `AUTHORIZED` son atómicos y durables antes de `WorkerRegistry.get`. Una falla de persistencia o auditoría impide la lectura.
- El servicio no implementa una aprobación automática ni presenta el doble de pruebas como identidad humana productiva; el adaptador autenticado real requiere diseño posterior.
- El resultado contiene sólo `worker_id`, `status`, `health` y `observed_at`. Auditoría sin prompt, salida, fingerprint, credencial, imagen de cámara ni prueba cruda.
- No tocar las revisiones previas; Alembic conserva una sola cabeza. Mantener los 2005 tests no-PostgreSQL y 63 marcados como línea base, ajustando el conteo sólo por pruebas nuevas.

## Review Focus

1. Prueba de aprobación de otro actor/sesión/acción/recurso o envejecida: Task 2 y Task 4 deben denegar antes de emitir grant.
2. Vencimiento exactamente igual a `now` y revocación antes de consumo: Task 3 debe denegar sin lectura.
3. Dos consumidores concurrentes del mismo grant: Task 3 debe autorizar exactamente uno en PostgreSQL real.
4. Auditoría/commit fallidos: Task 3 y Task 4 deben fallar cerrado, sin llamar `WorkerRegistry.get`.
5. Reintento después de `AUTHORIZED` y caída antes de la lectura: Task 4 debe exponer resultado incierto y no releer con el mismo `action_id`.

---

### Task 1: Contratos y puertos cerrados

**Files:**
- Create: `src/orchestrator/authorization/contracts.py`
- Create: `src/orchestrator/authorization/ports.py`
- Create: `src/orchestrator/authorization/__init__.py`
- Test: `tests/authorization/test_contracts.py`

**Interfaces:** `ActionOperation.WORKER_STATUS_READ`; `ActionLocality.LOCAL`; `AuthorizationEventKind` (`GRANTED`, `DENIED`, `AUTHORIZED`, `REVOKED`, `READ_FAILED`); `AuthorizationErrorCode` (exactamente `APPROVAL_DENIED`, `GRANT_DENIED`, `AUDIT_FAILURE`, `READ_FAILURE`, `RESULT_UNCERTAIN`) y `AuthorizationReason` (exactamente `NO_APPROVAL`, `PROOF_INVALID`, `GRANT_NOT_FOUND`, `SCOPE_MISMATCH`, `EXPIRED`, `REVOKED`, `CONSUMED`, `WORKER_NOT_FOUND`, `WORKER_READ_FAILED`). Modelos `VerifiedActorContext(actor_id, session_id)`, `ActionProposal(action_id, operation, resource_id, locality)`, `ApprovalProof(approval_id, actor_id, session_id, action_id, operation, resource_id, occurred_at)`, `ActionGrant(grant_id, approval_id, actor_id, session_id, action_id, operation, resource_id, locality, issued_at, expires_at, consumed_at, revoked_at)`, `WorkerStatusView(worker_id, status, health, observed_at)` y `AuthorizationEvent(action_id, sequence, kind, occurred_at, grant_id?, reason?)` y `AuthorizationDecision(authorized, reason?)`; una decisión autorizada no lleva motivo y una denegada sí. Puerto `TrustedApprovalPort.confirm(actor, proposal) -> ApprovalProof | None`. Puerto `AuthorizationStorePort` con `issue(grant) -> None`, `consume(grant_id, actor, proposal, now) -> AuthorizationDecision`, `revoke(grant_id, actor, now) -> bool`, `record_denied(proposal: ActionProposal, actor: VerifiedActorContext | None, now: datetime, reason: AuthorizationReason) -> None` y `record_read_failed(action_id, now) -> None`.

- [ ] Crear `.venv` ignorado en este worktree e instalar `.[dev]`; escribir RED para contratos congelados, extra-forbid, enums exactos, IDs y timestamps UTC, expiración posterior a emisión, estado consumido/revocado excluyente y vista sin campos sensibles.
- [ ] Ejecutar `python -m pytest tests/authorization/test_contracts.py -q -p no:cacheprovider`; RED sólo por símbolos ausentes.
- [ ] Implementar contratos con `ContractModel` y protocolos tipados; `AuthorizationError` expone sólo código y mensaje estable.
- [ ] Repetir prueba enfocada; GREEN sin cambiar contratos V0.1/V0.2-A/B.
- [ ] Commit exclusivo de Task 1: `feat: define scoped action authorization contracts`.

### Task 2: Reglas puras de aprobación

**Files:**
- Create: `src/orchestrator/authorization/policy.py`
- Test: `tests/authorization/test_policy.py`

**Interfaces:** `validate_approval(actor: VerifiedActorContext, proposal: ActionProposal, proof: ApprovalProof, now: datetime) -> None` y `make_grant(grant_id: UUID, actor: VerifiedActorContext, proposal: ActionProposal, proof: ApprovalProof, now: datetime) -> ActionGrant`. Usa sólo Task 1 y reloj inyectado.

- [ ] Escribir RED para coincidencia exacta de actor/sesión/acción/operación/recurso, prueba no futura y edad máxima de 60 segundos (igualdad aceptada; mayor denegada), `now` UTC y expiración `now + 10 min`. Cubrir `LOCAL` y operación cerrada.
- [ ] Ejecutar RED enfocado; implementar validación pura sin leer sistema ni aceptar un `approved=True` del llamador.
- [ ] Ejecutar GREEN y pruebas de Task 1.
- [ ] Commit exclusivo: `feat: validate short-lived action approvals`.

### Task 3: Almacén durable y consumo serializado

**Files:**
- Create: `migrations/versions/0006_v02c_action_grants.py`
- Create: `src/orchestrator/infrastructure/authorization/postgresql.py`
- Modify: `migrations/env.py` para incluir la metadata de las dos tablas
- Test: `tests/infrastructure/authorization/test_postgresql_unit.py`
- Test: `tests/integration/postgresql/test_action_authorization.py`
- Modify: `tests/integration/postgresql/conftest.py` para añadir fixture aislada en revisión 0006
- Modify: `tests/infrastructure/operational/postgresql/test_migration_metadata.py` sólo para fijar la nueva cabeza.

**Interfaces:** `PostgreSQLAuthorizationStore(session_factory: Callable[[], Session])` y `AUTHORIZATION_METADATA` implementan exactamente `AuthorizationStorePort`. Tablas `authorization_grants` y `authorization_events`; grant tiene `grant_id` PK, `approval_id` y `action_id` únicos, actor/sesión/operación/recurso/ubicación, `issued_at`, `expires_at`, `consumed_at`, `revoked_at`. Evento usa PK `(action_id, sequence)`, hora, tipo, grant opcional y motivo cerrado. Restricciones SQL de operación/ubicación, tiempos y exclusión consumo/revocación. Revisión nueva depende de `0005_v02b_model_routes`.

- [ ] Escribir RED con dobles para `issue`, `consume`, `revoke`, denegación pre-grant y fallo terminal; exigir transacción única para consumo + `AUTHORIZED`, `SELECT FOR UPDATE`, no contenido sensible y errores sanitizados. Añadir pruebas reales de migración, duplicados, vencimiento exacto y dos consumidores concurrentes (uno solo autorizado).
- [ ] Ejecutar RED enfocado sin PostgreSQL y colección de tests marcados; corregir sólo defectos mecánicos de prueba.
- [ ] Implementar migración y adaptador. `consume` bloquea la fila, compara todos los campos, fecha y revocación, consume una vez y escribe evento antes de commit; devuelve motivo cerrado en denegación. Los eventos por acción avanzan de secuencia bajo bloqueo; `record_denied` sin grant usa secuencia 0. No reintentos de commit ni conexión creada en contratos.
- [ ] Ejecutar tests enfocados, metadatos/Alembic y PostgreSQL real con credencial por cuadro local enmascarado; comprobar una sola cabeza y limpieza de bases temporales.
- [ ] Commit exclusivo: `feat: persist and serialize action grants`.

### Task 4: Servicio y lectura mínima integrada

**Files:**
- Create: `src/orchestrator/authorization/service.py`
- Test: `tests/authorization/test_service.py`
- Test: `tests/integration/test_local_worker_authorization.py`

**Interfaces:** `ActionAuthorizationService(approval: TrustedApprovalPort, store: AuthorizationStorePort, workers: WorkerRegistry, clock: Callable[[], datetime], new_uuid: Callable[[], UUID])` con `request_grant(actor, proposal) -> UUID`, `revoke_grant(actor, grant_id) -> bool` y `read_worker_status(actor, proposal, grant_id) -> WorkerStatusView`. `request_grant` llama al puerto confiable, valida con Task 2 y persiste antes de devolver ID. `read_worker_status` consume con Task 3 antes de llamar una vez a `workers.get(proposal.resource_id)`.

- [ ] Escribir RED: sin actor verificado, reloj fallido o sin prueba no hay lectura; prueba falsa/desajustada no crea grant; éxito entrega sólo cuatro campos; grant errado/vencido/revocado/consumido o almacenamiento fallido no toca WorkerRegistry; `CONSUMED` devuelve `RESULT_UNCERTAIN` y no reintenta; Worker ausente/error produce `READ_FAILED` sanitizado; mismo `action_id` nunca relee; caída tras consumo no provoca repetición.
- [ ] Ejecutar RED enfocado; implementar sólo composición, sin interfaz de aprobación por defecto, reloj global, canal móvil ni nueva acción.
- [ ] Ejecutar GREEN enfocado e integración con `LocalWorkerRegistry` y puerto de aprobación de prueba; comprobar que el archivo de Worker no se modifica.
- [ ] Ejecutar suite completa `-m "not postgres_integration"`, gate PostgreSQL de Task 3, `git diff --check`, una cabeza Alembic y revisión de datos sensibles/superficie pública.
- [ ] Commit exclusivo: `feat: authorize one local worker status read`.

## Handoff

Este plan termina con un núcleo local comprobable, no con permiso humano de producción. El adaptador de aprobación autenticada, la sincronización `PRIVATE`, el presupuesto `PAID` y el coordinador remoto requieren sus propios diseños y gates. Ejecutar Task 1–4 en este worktree después de la revisión de Gonzalo; no publicar ni integrar sin verificar el resultado final.