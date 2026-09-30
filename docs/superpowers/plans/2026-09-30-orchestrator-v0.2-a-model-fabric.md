# Orchestrator V0.2-A Model Fabric Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ejecutar una solicitud de texto con un modelo local o remoto explícitamente elegido, con controles previos de privacidad y cobro y auditoría duradera sin contenido sensible.

**Architecture:** Un núcleo inmutable define contratos, política y un servicio que invoca un solo puerto de proveedor. Adaptadores separados implementan Ollama local supervisado y Chat Completions remoto; un puerto de auditoría escribe hechos append-only en transacciones breves de PostgreSQL. El transporte usa `http.client`/`ssl` de la biblioteca estándar de Python 3.14, por lo que no añade dependencia HTTP ni SDK de proveedor.

**Tech Stack:** Python `>=3.14,<3.15`, Pydantic `2.13.5`, SQLAlchemy `>=2.0,<3.0`, Psycopg `>=3.0,<4.0`, Alembic `>=1.0,<2.0`, pytest `9.1.1`, biblioteca estándar `http.client`/`ssl`/`subprocess`.

**Spec:** `docs/superpowers/specs/2026-09-30-orchestrator-v0.2-a-model-fabric-design.md` (rama `feature/v0.2-a-model-fabric`, commit de diseño `7bf85c8`). Leerla completa antes de implementar.

## Global Constraints

- Trabajar sólo en `feature/v0.2-a-model-fabric`; comprobar HEAD, estado y refs protegidas antes de cada tarea. No tocar V0.1-C, `main` ni V0.1-B durante la implementación.
- V0.2-A es texto no streaming. No añadir herramientas, shell, GUI, MCP, agente, routing, fallback, reintentos automáticos, instalación de Ollama ni descarga de modelos.
- Selección explícita por llamada; un fallo termina la invocación. `PRIVATE`/`INTERNAL` sólo local verificado, `SECRET` siempre denegado, remoto sólo `PUBLIC` y modalidad `FREE`; `PAID`/`UNKNOWN` siempre denegados antes de red/secretos.
- El adaptador remoto real permanece deshabilitado hasta que Gonzalo elija endpoint gratuito y confirme que su cuenta no puede generar cargos. Las pruebas remotas usan dobles; ninguna tarea activa facturación ni crea cuentas.
- El endpoint es configuración de infraestructura, nunca texto del modelo ni campo de la solicitud. Local sólo `127.0.0.1`; remoto sólo HTTPS, sin credenciales embebidas, query ni redirecciones.
- Nunca persistir/loguear prompt, salida, secreto, cabeceras, cuerpo HTTP, URL con parámetros o excepción externa. Uso/costo ausentes son desconocidos, no cero.
- Cada tarea: RED genuino, GREEN mínimo, regresión apropiada, `git diff --check`, commit propio. No usar SQLite para afirmar comportamiento PostgreSQL real.

## Review Focus

1. Un `request_id` repetido no debe invocar de nuevo al proveedor: Task 3 fija conflicto del primer hecho antes de red.
2. Un Ollama existente en loopback no equivale al proceso supervisado: Task 5 fija rechazo antes de enviar mensajes.
3. Respuestas HTTP sobredimensionadas, comprimidas o redirigidas no deben revelar ni procesar contenido: Task 4 fija esos límites.
4. Un proveedor que devuelve texto junto con `tool_calls` no debe aceptar el texto ni ejecutar herramientas: Tasks 5 y 6 fijan rechazo total.
5. Si falla la escritura final de auditoría después de inferir, no debe repetirse la llamada ni entregarse su salida: Task 3 fija una sola llamada y error de auditoría.

---

### Task 1: Contratos, puertos y política pura

**Files:**
- Create: `src/orchestrator/model_fabric/contracts.py`, `ports.py`, `policy.py`, `__init__.py`
- Test: `tests/model_fabric/test_contracts.py`, `test_policy.py`

**Interfaces:**
- Produce: `ModelMessage(role: ModelRole, content: str)`, `ModelRequest(request_id: UUID, messages: tuple[ModelMessage, ...], data_classification: DataClassification, temperature: float | None = None, max_output_tokens: int | None = None)`, `ModelSelection(provider_id: str, model_id: str)`, `ModelDescriptor(provider_id, model_id, locality, billing_mode, version)`; all frozen Pydantic contracts.
- Produce: `ModelResponse(request_id, selection, output_text, finish_reason, reported_version, usage, cost)`, `ModelUsage(input_tokens: int | None, output_tokens: int | None, total_tokens: int | None)`, `CostEstimate(source, amount: Decimal | None, currency: str | None)`, `ModelInvocationRecord(request_id, sequence, status, occurred_at, selection, locality, data_classification, reported_version, error_code, usage, cost)` and `ModelInvocationError(code: ModelErrorCode)`; `ModelErrorCode` has `DESTINATION_NOT_CONFIGURED`, `UNAVAILABLE`, `TIMEOUT`, `AUTHENTICATION`, `QUOTA`, `REQUEST_REJECTED`, `INVALID_RESPONSE`, `PROVIDER_FAILURE`, `PRIVACY_DENIED`, `BILLING_DENIED`, `AUDIT_FAILURE`.
- Produce: `ModelProviderPort.prepare() -> None`, `ModelProviderPort.generate(request: ModelRequest) -> ModelResponse`; `ModelAuditPort.append(record: ModelInvocationRecord) -> None`; `enforce_policy(request: ModelRequest, descriptor: ModelDescriptor) -> None`.

- [ ] **Step 1: Write failing tests.** Validate nonempty text/messages/IDs, required classification, no tools/credential/endpoint fields, positive token limit, UTC timestamps, usage/cost unknown semantics and sanitized closed errors. Policy matrix: `PUBLIC` local/remote FREE; `INTERNAL`/`PRIVATE` local only; `SECRET` none; remote PAID/UNKNOWN and LOCAL billing mismatch denied. Test that a local descriptor cannot itself prove server locality.
- [ ] **Step 2: Run RED.** ` .\.venv\Scripts\python.exe -m pytest tests\model_fabric\test_contracts.py tests\model_fabric\test_policy.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\v02a-contracts-red`; expected failures from missing V0.2-A modules, collection otherwise sound.
- [ ] **Step 3: Implement contracts and policy.** Roles `SYSTEM/USER/ASSISTANT`; classifications `PUBLIC/INTERNAL/PRIVATE/SECRET`; localities `LOCAL/REMOTE`; billing `LOCAL/FREE/PAID/UNKNOWN`; costs `PROVIDER_REPORTED/CONFIGURED_PRICE/NOT_AVAILABLE`. `ModelInvocationRecord` has `(request_id, sequence)` where sequence 0 is `DENIED` or `STARTED`, sequence 1 is `SUCCEEDED` or `FAILED`; include sanitized code, UTC occurred_at, selection/locality/classification/version, optional usage/cost only. Reject invalid combinations.
- [ ] **Step 4: Run GREEN and contract regression.** Same focused command with fresh `--basetemp`; then `tests\contracts tests\operational\contracts`; all pass.
- [ ] **Step 5: Review diff and commit.** Only Task 1 files, `git diff --check`; `feat: define model fabric contracts and policy`.

### Task 2: Append-only PostgreSQL audit

**Files:**
- Create: `src/orchestrator/infrastructure/model_fabric/audit_postgresql.py`, `migrations/versions/0004_v02a_model_invocations.py`
- Modify: `src/orchestrator/infrastructure/operational/postgresql/models.py` only if sharing its declarative metadata is necessary; otherwise keep a separate table metadata owned by this adapter; `tests/infrastructure/operational/postgresql/test_migration_metadata.py`; `tests/integration/postgresql/conftest.py`.
- Test: `tests/infrastructure/model_fabric/test_audit_postgresql.py`, `tests/integration/postgresql/test_model_invocation_audit.py`

**Interfaces:**
- Consumes: `ModelAuditPort.append(record: ModelInvocationRecord) -> None` and Task 1 record.
- Produces: `PostgreSQLModelAudit(session_factory: Callable[[], Session]).append(record) -> None`; it owns one short transaction per fact and exposes no session/engine publicly.

- [ ] **Step 1: Write RED tests.** Assert one insert/commit per fact; `(request_id, sequence)` unique, original immutable, divergent/duplicate retry fails closed; no content columns; start survives terminal failure; DENIED is one fact. Verify Alembic chain `0003_v01c_operational_healthcheck -> 0004_v02a_model_invocations` and no edits to older migrations. Existing V0.1-C fixture must explicitly upgrade to `0003_v01c_operational_healthcheck` rather than `head`, so its exact-revision readiness tests retain their contract; create a separate V0.2-A fixture upgrading to `head`. Update only the repository-wide Alembic-head assertion from 3/0003 to 4/0004. Mark live rollback/durability tests `postgres_integration`.
- [ ] **Step 2: Run RED.** Focused unit/metadata tests with fresh basetemp; expected missing adapter/revision. Run marked tests only when local PostgreSQL gate is configured.
- [ ] **Step 3: Implement one table `model_invocation_records`.** PK `(request_id, sequence)`; closed status/code and constraints for sequence/status; UTC occurred_at, IDs/locality/classification/version, optional counters/cost source/amount/currency; no prompt/output/secret/HTTP columns. Insert only; commit before returning; map DB exceptions to sanitized `AUDIT_FAILURE`. Do not hold a transaction across network execution.
- [ ] **Step 4: Run GREEN.** Focused tests, Alembic single-head check, existing V0.1-C exact-revision PostgreSQL tests on the pinned fixture, and V0.2-A live PostgreSQL marked test if configured. Confirm rollback does not remove already committed start. Document that V0.2-A deployment config must name revision `0004_v02a_model_invocations`; do not silently relax `EXACT_REVISION`.
- [ ] **Step 5: Review diff and commit.** `git diff --check`; `feat: persist model invocation facts`.

### Task 3: One-shot invocation service

**Files:**
- Create: `src/orchestrator/model_fabric/service.py`
- Test: `tests/model_fabric/test_service.py`

**Interfaces:**
- Consumes: Tasks 1–2 ports and contracts; `clock: Callable[[], datetime]`; immutable registry `Mapping[ModelSelection, tuple[ModelDescriptor, ModelProviderPort]]` supplied by infrastructure.
- Produces: `ModelInvocationService(registry, audit, clock).invoke(request: ModelRequest, selection: ModelSelection) -> ModelResponse`.

- [ ] **Step 1: Write RED tests.** For missing selection and policy denial append only `DENIED`, with zero prepare/generate/secret/network calls. For admitted request append committed `STARTED` before `prepare`/`generate`, then `SUCCEEDED` or sanitized `FAILED`; no transaction spanning provider call. Duplicate request_id/start conflict blocks provider. Initial audit failure blocks provider; terminal failure masks output with `AUDIT_FAILURE` and no retry. One provider chosen, one generate call, no fallback; a response with different request_id or effective selection is `INVALID_RESPONSE`; no interpretation of response as command.
- [ ] **Step 2: Run RED.** Focused service tests, fresh basetemp; expected missing service.
- [ ] **Step 3: Implement service with exact ordering.** Lookup descriptor, enforce policy, append sequence 0; only then call `prepare()` and `generate()` once, append sequence 1, return response. On provider error, append FAILED; on any audit error, raise sanitized `AUDIT_FAILURE`. `prepare()` for local is the separate supervised-server proof; a descriptor Boolean is never accepted as proof.
- [ ] **Step 4: Run GREEN.** Focused tests and `tests\model_fabric`; all pass.
- [ ] **Step 5: Review diff and commit.** `git diff --check`; `feat: invoke one selected model with durable audit`.

### Task 4: Bounded HTTP transport

**Files:**
- Create: `src/orchestrator/infrastructure/model_fabric/http_transport.py`
- Test: `tests/infrastructure/model_fabric/test_http_transport.py`

**Interfaces:**
- Produces: `HttpResponse(status_code: int, body: bytes)`, `BoundedHttpTransport.get(endpoint: str, headers: Mapping[str, str], timeout_seconds: float, max_response_bytes: int) -> HttpResponse` for Ollama `/api/tags`, and `.post_json(endpoint: str, headers: Mapping[str, str], payload: Mapping[str, object], timeout_seconds: float, max_response_bytes: int) -> HttpResponse`. Infra-only types never appear in Task 1 contracts.

- [ ] **Step 1: Write RED tests.** Local endpoint exactly `http://127.0.0.1:<port>` and remote `https://<host>` after adapter-specific validation; reject userinfo/query/fragment, invalid scheme and nonpositive limits. No proxy/environment inheritance, no redirects, no compressed bodies; read at most `max_response_bytes + 1` and reject oversize. Timeout/TLS/connection failures become sanitized typed errors with no URL/body/header leakage.
- [ ] **Step 2: Run RED.** Focused transport tests with loopback stub server and fake TLS connection, fresh basetemp.
- [ ] **Step 3: Implement using Python 3.14 stdlib.** `http.client` direct connections and default validating `ssl` context, finite connect/read timeout, `Accept-Encoding: identity`; never follow 3xx. Do not log payload or raw errors. No new runtime dependency.
- [ ] **Step 4: Run GREEN.** Focused tests including oversized and redirect mutation cases.
- [ ] **Step 5: Review diff and commit.** `git diff --check`; `feat: add bounded model HTTP transport`.

### Task 5: Supervised local Ollama adapter

**Files:**
- Create: `src/orchestrator/infrastructure/model_fabric/ollama_runtime.py`, `ollama_provider.py`
- Test: `tests/infrastructure/model_fabric/test_ollama_runtime.py`, `test_ollama_provider.py`

**Interfaces:**
- Consumes: Tasks 1 and 4. Produces: `ManagedOllamaRuntime(executable: Path, port: int, transport: BoundedHttpTransport).start()`, `.verify_installed(model_id: str)`, `.stop()`; `OllamaTextProvider(runtime, model_id, transport).prepare()/generate(request)` implementing Task 1 port.

- [ ] **Step 1: Write RED tests.** Managed child must bind loopback, set `OLLAMA_NO_CLOUD=1`, remove `OLLAMA_DEBUG_LOG_REQUESTS`, and be alive; existing/foreign server or failed child must be rejected. Reject `:cloud` identifier and model absent from supervised `/api/tags`, with zero prompt transmission and no model pull. `/api/chat` uses `stream:false`; normalize text/usage/version, reject tool calls, non-text and malformed output, map timeout/5xx safely. Verify start/stop do not install or download anything.
- [ ] **Step 2: Run RED.** Focused runtime/provider tests with fake process and HTTP transport; no actual Ollama installation required.
- [ ] **Step 3: Implement supervised runtime and provider.** `prepare()` verifies managed process and exact installed model before any message-bearing request. `generate()` only sends Task 1 messages/parameters. No acceptance of a pre-existing unsupervised Ollama socket; no auto-pull, cloud or response-driven tool invocation.
- [ ] **Step 4: Run GREEN.** Focused tests and one optional local smoke test only if Gonzalo separately chooses an installed local model; absence is reported as unverified, never silently skipped as a pass.
- [ ] **Step 5: Review diff and commit.** `git diff --check`; `feat: add supervised local Ollama text provider`.

### Task 6: Remote FREE adapter and V0.2-A gate

**Files:**
- Create: `src/orchestrator/infrastructure/model_fabric/remote_chat_provider.py`
- Test: `tests/infrastructure/model_fabric/test_remote_chat_provider.py`, `tests/integration/test_model_fabric.py`
- Modify: `pyproject.toml` only if tests demonstrate a genuine missing standard-library capability; any new dependency requires a separate compatibility review, not an opportunistic version guess.

**Interfaces:**
- Consumes: Tasks 1, 3, 4 and existing `SecretResolver.resolve(reference: SecretReference) -> str`.
- Produces: `RemoteChatTextProvider(endpoint, model_id, credential_reference, secret_resolver, transport).prepare()/generate(request)`; only infrastructure holds endpoint/reference/token.

- [ ] **Step 1: Write RED tests.** Remote `PUBLIC/FREE` with HTTP double maps Chat Completions text, finish reason, optional usage/version. Secret resolves only after Task 3 policy/audit start. 401/403, 429, 5xx, timeout, malformed/oversized/nontext/tool-call payloads map to closed sanitized errors; no raw exception/body/URL/headers. No redirect/fallback/retry. With missing cost data source is `NOT_AVAILABLE` and amount/currency absent. A live endpoint is never contacted in CI.
- [ ] **Step 2: Run RED.** Focused adapter/integration tests with fresh basetemp; expected missing adapter.
- [ ] **Step 3: Implement exact Chat Completions text subset.** Infra config only; HTTPS URL validated before resolution; no real endpoint enabled by default. Do not include tool schemas or execution path. Reject a response containing `tool_calls` even if it also contains text.
- [ ] **Step 4: Run final gates.** Focused V0.2-A tests; all non-PostgreSQL tests (`-m "not postgres_integration"`); marked real PostgreSQL migration/audit gate when configured; `git diff --check`; source scan for MCP, shell, GUI, routing, fallback, provider SDK and sensitive logs. State clearly which optional live provider gates were not run.
- [ ] **Step 5: Review diff and commit.** Stage only Task 6 files; `feat: add explicit remote text provider`; verify clean tree, commit ancestry and unchanged `main`/V0.1-B. Then request one whole-branch review before any merge/publication.

## Execution note

Follow the user's existing quota-aware workflow: bounded coding/testing can use a free local agent if available; keep architecture, boundary review, final integration and any material correction in Work/Codex. No agent or model switch may activate usage-based billing. Implementation starts only after Gonzalo reviews this plan.
