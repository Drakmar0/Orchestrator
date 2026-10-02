# Orchestrator V0.2-B Model Routing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Elegir un único modelo de texto elegible antes de enviar contenido, favoreciendo el PC local disponible y respetando privacidad, cuota y gasto automático cero.

**Architecture:** Un selector puro consume candidatos configurados con sus capacidades, límites de ubicación del paso y observaciones recientes de disponibilidad; un servicio registra la decisión de forma durable y llama una sola vez a `ModelInvocationService`. Los límites del paso y la disponibilidad proceden de entradas confiables del Control Plane; V0.2-B no implementa todavía el coordinador nube/PC ni interpreta la cámara.

**Tech Stack:** Python 3.14, Pydantic 2.13.5, SQLAlchemy 2, PostgreSQL/Alembic, pytest 9.1.1. Sin SDK adicional de proveedor.

**Spec:** `docs/superpowers/specs/2026-10-01-orchestrator-hybrid-continuity-design.md` (secciones «Relación con la selección de modelos» y «Secuencia de entregas»), `docs/superpowers/specs/2026-09-29-orchestrator-ai-mcp-roadmap-design.md` (paso 2) y la frontera existente de V0.2-A.

## Global Constraints

- Sólo texto/inferencia: ninguna herramienta, shell, GUI, MCP, cámara, acción ni sincronización privada en esta fase.
- `LOCAL` requiere un Worker local disponible; `REMOTE` requiere `PUBLIC` y `FREE` configurado. `PRIVATE`/`INTERNAL` sólo local verificado; `SECRET` nunca entra en un modelo.
- `PAID` y `UNKNOWN` no son candidatos. Nunca activar facturación, crear cuenta, cambiar de plan ni enviar contenido a un remoto no confirmado como no facturable por el operador.
- La procedencia móvil de una indicación no obliga a usar nube: si el PC está disponible, la selección local sigue siendo preferida.
- La observación de disponibilidad y cuota no procede del texto del modelo ni de `ModelRequest`; las entrega un puerto de infraestructura inyectado. Una observación ausente o vencida no prueba disponibilidad.
- Las capacidades requeridas y localidades permitidas del paso proceden del Control Plane, no del prompt ni de la salida del modelo. Un modelo que carece de una capacidad requerida o está fuera de la ubicación permitida no es elegible.
- `remaining_free_requests=0` excluye ese destino; `None` significa cuota desconocida, no cero ni infinito. Un remoto `FREE` exige además una confirmación no facturable vigente entregada por infraestructura confiable, no un booleano en `ModelRequest`. Puede intentarse con cuota desconocida, sin afirmar que queda cuota ni hacer fallback después de enviarlo.
- Una decisión queda auditada antes de llamar a V0.2-A. Si falla la auditoría no se envía contenido. Después del primer `STARTED`/`prepare`/`generate`, un error o timeout termina la invocación sin retry ni fallback.
- Un fallo del puerto de disponibilidad o del reloj se traduce a un error público sanitizado y no inicia ningún proveedor; ningún texto de excepción externa se propaga al usuario.
- Cada intento de inferencia tiene un `request_id` nuevo; la continuidad de una tarea conserva otra identidad estable en la fase híbrida posterior.

## Review Focus

1. Observación de disponibilidad vencida o ausente: el selector no la trata como `available`; Task 2 lo prueba.
2. Indicación enviada desde el celular con PC disponible: no cambia a remoto por el origen de la interfaz; Task 2 lo prueba sin usar el origen como entrada de política.
3. Cuota gratuita agotada frente a candidato `PAID`: se excluyen ambos y no se abre conexión; Task 2 lo prueba.
4. Error de auditoría antes de invocar: bloquea `prepare`, secretos y red; Task 4 lo prueba.
5. Timeout después de iniciar la opción elegida: una sola invocación y ningún fallback; Task 4 lo prueba.

---

### Task 1: Contratos y puertos de selección

**Files:**
- Create: `src/orchestrator/model_fabric/routing_contracts.py`
- Create: `src/orchestrator/model_fabric/routing_ports.py`
- Test: `tests/model_fabric/test_routing_contracts.py`

**Interfaces:**
- Consumes: `ModelRequest`, `ModelSelection`, `ModelDescriptor`, `ModelErrorCode` de V0.2-A.
- Produces: `ConfiguredModelCandidate(selection: ModelSelection, capability_ids: tuple[str, ...])`; `RoutingConstraints(required_capability_ids: tuple[str, ...], allowed_localities: tuple[ModelLocality, ...])`; `CandidateAvailability(selection: ModelSelection, available: bool, observed_at: datetime, expires_at: datetime, remaining_free_requests: int | None = None, nonbillable_verified_until: datetime | None = None)`; `RouteReason` (`LOCAL_SELECTED`, `REMOTE_FREE_SELECTED`, `PRIVACY_DENIED`, `BILLING_DENIED`, `LOCATION_DENIED`, `CAPABILITY_UNAVAILABLE`, `UNAVAILABLE`, `QUOTA_EXHAUSTED`, `CONFIG_INVALID`); `ModelRouteDecision(request_id: UUID, selection: ModelSelection | None, reason: RouteReason)`; `ModelRouteRecord(request_id: UUID, occurred_at: datetime, data_classification: DataClassification, selection: ModelSelection | None, reason: RouteReason)`; `ModelAvailabilityPort.snapshot(selections: tuple[ModelSelection, ...]) -> Mapping[ModelSelection, CandidateAvailability]`; `ModelRouteAuditPort.append(record: ModelRouteRecord) -> None`.

- [ ] **Step 1: Write RED tests** for frozen/extra-forbid contracts, nonempty unique capability IDs and allowed localities, UTC-aware observations and optional nonbillable confirmation, `expires_at > observed_at`, nonnegative optional quota, exact enums, selection present iff reason is `LOCAL_SELECTED`/`REMOTE_FREE_SELECTED`, and records without messages/output/credentials. The `selection` inside each availability value must equal its mapping key when consumed.
- [ ] **Step 2: Run RED:** `.\.venv\Scripts\python.exe -m pytest tests\model_fabric\test_routing_contracts.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\v02b-contracts-red`; expect collection-safe missing-module failures via lazy imports.
- [ ] **Step 3: Implement** the exact contracts/ports above; use `ContractModel` for immutable values and no implicit clock.
- [ ] **Step 4: Run GREEN** with a fresh `--basetemp`; expect all focused tests pass.
- [ ] **Step 5: Commit** only these three files: `feat: define model routing contracts`.

### Task 2: Selección pura y determinista

**Files:**
- Create: `src/orchestrator/model_fabric/routing_policy.py`
- Test: `tests/model_fabric/test_routing_policy.py`

**Interfaces:**
- Consumes: Task 1 contracts and V0.2-A `enforce_policy(request, descriptor)`.
- Produces: `choose_model(request: ModelRequest, ordered: tuple[ConfiguredModelCandidate, ...], descriptors: Mapping[ModelSelection, ModelDescriptor], availability: Mapping[ModelSelection, CandidateAvailability], constraints: RoutingConstraints, now: datetime) -> ModelRouteDecision`.

- [ ] **Step 1: Write RED tests** for: local chosen over an earlier-listed free remote when both are eligible; local chosen regardless of whether the caller UI is móvil (the policy has no UI-origin argument); a local-only step excludes an otherwise eligible remote; a required capability absent from a candidate excludes it; `PUBLIC` uses a configured `REMOTE/FREE` when local unavailable and `nonbillable_verified_until > now`; expired/absent confirmation excludes remote; `PRIVATE` with a configured but unavailable local yields `UNAVAILABLE`, while only remote options yield `PRIVACY_DENIED`; `SECRET` always `PRIVACY_DENIED`; paid/unknown never selected; missing/stale availability excluded; zero free quota excluded; quota `None` remains unknown rather than zero; equal-locality order follows `ordered`; duplicate/unknown selection yields `CONFIG_INVALID`; no provider call occurs in this pure module.
- [ ] **Step 2: Run RED** on `tests\model_fabric\test_routing_policy.py`; expect missing function/module, not invalid fixtures.
- [ ] **Step 3: Implement** `choose_model` as a pure filter followed by local-first stable ordering. Require UTC `now` and `observed_at <= now < expires_at`; remote eligibility additionally requires `nonbillable_verified_until > now`. Require all capability IDs and permitted locality before evaluating availability; use the existing V0.2-A policy for every candidate. When none qualifies, derive a deterministic reason in this precedence: `CONFIG_INVALID` for duplicate/unknown registry entries; `PRIVACY_DENIED` for `SECRET` or classification-only rejection; `LOCATION_DENIED` when all otherwise policy-eligible candidates violate the trusted location constraint; `CAPABILITY_UNAVAILABLE` when all otherwise eligible candidates lack a required capability; `BILLING_DENIED` for billing-only rejection; `QUOTA_EXHAUSTED` when all otherwise eligible available free candidates have zero quota; otherwise `UNAVAILABLE`. Never infer a new locality from a UI channel.
- [ ] **Step 4: Run GREEN** for focused policy tests; then run `tests\model_fabric\test_policy.py` to preserve V0.2-A denials.
- [ ] **Step 5: Commit** these two files: `feat: select eligible text model before dispatch`.

### Task 3: Auditoría durable de la decisión

**Files:**
- Create: `src/orchestrator/infrastructure/model_fabric/routing_audit_postgresql.py`
- Create: `migrations/versions/0005_v02b_model_routes.py`
- Test: `tests/infrastructure/model_fabric/test_routing_audit_postgresql.py`
- Test: `tests/integration/postgresql/test_model_route_audit.py`

**Interfaces:**
- Consumes: `ModelRouteRecord` and `ModelRouteAuditPort` from Task 1.
- Produces: `PostgreSQLModelRouteAudit(session_factory: Callable[[], Session]).append(record: ModelRouteRecord) -> None` and `model_route_records` table.

- [ ] **Step 1: Write RED unit tests** pinning one committed append-only INSERT, rollback/close on failure, sanitized `AUDIT_FAILURE`, unique `request_id`, and a table with only `request_id`, `occurred_at`, classification, optional provider/model IDs, and reason—never prompt, output, endpoint, secret, or camera data. The table enforces selection-present iff reason is `LOCAL_SELECTED`/`REMOTE_FREE_SELECTED`. Write marked PostgreSQL tests for persistence, duplicate-ID rejection and migration chain `0004_v02a_model_invocations → 0005_v02b_model_routes`.
- [ ] **Step 2: Run RED** on unit tests; collection must remain sound. Real PostgreSQL tests stay marked and run only with `ORCHESTRATOR_TEST_POSTGRES_DSN`.
- [ ] **Step 3: Implement** the table, Alembic revision and adapter. Use one short transaction per record, no transaction across model inference, and no catch that converts duplicate requests into a retry.
- [ ] **Step 4: Run GREEN** on unit tests and metadata/Alembic head; run the marked real gate when configured and report honestly if unavailable.
- [ ] **Step 5: Commit** exactly the four Task 3 files: `feat: persist model routing decisions`.

### Task 4: Dispatch una sola vez por la opción elegida

**Files:**
- Create: `src/orchestrator/model_fabric/routing_service.py`
- Test: `tests/model_fabric/test_routing_service.py`
- Test: `tests/integration/test_model_routing.py`

**Interfaces:**
- Consumes: Task 1 ports/contracts, Task 2 `choose_model`, Task 3 audit, and existing `ModelInvocationService.invoke(request, selection)` / `ModelProviderPort` / `ModelAuditPort`.
- Produces: `ModelRoutingService(registry: Mapping[ModelSelection, tuple[ModelDescriptor, ModelProviderPort]], ordered: tuple[ConfiguredModelCandidate, ...], availability: ModelAvailabilityPort, route_audit: ModelRouteAuditPort, invocation_audit: ModelAuditPort, clock: Callable[[], datetime]).invoke(request: ModelRequest, constraints: RoutingConstraints) -> ModelResponse`. It constructs one V0.2-A `ModelInvocationService` from the same registry; there is no second registry to drift. The caller obtains `constraints` from trusted task policy, never from model output.

- [ ] **Step 1: Write RED tests** for snapshot once before any send, route record append before invocation, exactly one effective selection, trusted local-only and capability constraints enforced, no-eligible record then typed error with zero provider calls, route-audit failure blocking invoke, duplicate request ID blocking a second invocation, stale/invalid registry fail-closed, availability/clock exceptions sanitized without provider calls, and timeout/QUOTA from the chosen provider not calling a second provider. Simulate a mobile-origin caller without making origin part of the routing policy. Ensure neither route record nor error contains prompt, response, DSN or credentials.
- [ ] **Step 2: Run RED** on both Task 4 files; expect missing service, no collection errors.
- [ ] **Step 3: Implement** the service with one availability snapshot and one `choose_model` decision. Append `ModelRouteRecord` before calling V0.2-A. Map `CONFIG_INVALID` to `DESTINATION_NOT_CONFIGURED`, `QUOTA_EXHAUSTED` to `QUOTA`, `UNAVAILABLE`/`CAPABILITY_UNAVAILABLE` to `UNAVAILABLE`, `LOCATION_DENIED`/`PRIVACY_DENIED` to `PRIVACY_DENIED`, and `BILLING_DENIED` to `BILLING_DENIED`; map snapshot/clock failures to sanitized `UNAVAILABLE`, and route-audit failures to sanitized `AUDIT_FAILURE`; never catch an invocation failure to select again. The startup registry, not `ModelRequest` or model output, supplies candidates and ordering.
- [ ] **Step 4: Run GREEN** on focused and integration tests. Then run `.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider --basetemp=.pytest_cache\temp\v02b-full`; require the existing V0.1/V0.2-A suite to remain green. Run `git diff --check` and confirm Alembic has one head.
- [ ] **Step 5: Commit** only Task 4 files: `feat: route one eligible model invocation`.

## Scope and handoff

This plan implements only V0.2-B. It does not claim the PC can be off while Orchestrator remains online: the durable coordinator, phone interface, Worker heartbeat, camera presence factor, and safe task suspension/reconnection from the approved hybrid spec require separate post-authorization plans. Until those exist, availability is supplied by a trusted test/bootstrap adapter and no production cloud deployment is enabled. The later hybrid plan must prove the same task/conversation ID across devices and resume under renewed authorization.
