# Orchestrator V0.1-C — Operational Core Design

## Estado

Esta especificación define la arquitectura aprobada de V0.1-C. Su base es V0.1-B en `70ab5e4`. V0.1-B queda congelada y conserva la autoridad de bootstrap local.

## Objetivo

V0.1-C convierte los hechos observados por el runtime local en capacidad operacional comprobada y permite alcanzar `SystemState.READY` sólo después de una verificación persistida, reproducible y auditable.

El flujo es:

```text
V0.1-B Bootstrap Persistence
Identity + Worker continuity
        ↓
V0.1-C Operational Persistence (PostgreSQL)
        ↓
Capability Registry
        ↓
Qualification Engine
        ↓
OperationalReadinessVerifier
        ↓
OperationalReadinessReport
        ↓
ReadyGate
        ↓
ReadyTransitionRecord
        ↓
FoundationRuntime.transition_to(READY)
```

La frontera semántica es obligatoria:

```text
OBSERVED != QUALIFIED != READY != AUTHORIZED != EXECUTED
```

`READY` expresa únicamente que el runtime actual satisface el perfil operacional vigente. No concede autorización para usar herramientas, ejecutar acciones, acceder a sistemas externos ni actuar de forma autónoma.

## Alcance

V0.1-C se divide en cinco componentes:

- C1 — Persistence Fabric;
- C2 — Capability Registry;
- C3 — Qualification Engine;
- C4 — Integrated Operational Verification;
- C5 — READY Gate.

Cada componente tiene contratos y puertos propios. El dominio no importa SQLAlchemy, Psycopg ni adaptadores concretos. Todos los contratos nuevos heredan de `ContractModel`, prohíben campos extra y son profundamente inmutables: usan escalares, enums, UUID, `datetime` y tuples de contratos inmutables. No contienen `dict`, `list`, `set`, `object`, `Any`, funciones ejecutables, adaptadores ni modelos ORM.

Todos los timestamps contractuales y persistidos son timezone-aware con offset UTC. PostgreSQL usa `TIMESTAMPTZ`. Las factories inyectadas generan IDs y tiempo; no se dispersa `uuid4()` ni lectura directa del reloj dentro del dominio.

## Compatibilidad con V0.1-A y V0.1-B

Se conservan sin cambiar significado:

- `Identity`, `IdentitySnapshot`, `SecurityContext` y `Worker`;
- `WorkerRegistry` y su autoridad sobre enrollment y continuidad local;
- `CapabilityObservation` y `CapabilityState`, que siguen describiendo discovery;
- `HealthState`, `HealthRegistry` y las reglas de health de V0.1-B;
- `Event`, `EventBus.publish()` y `EventBus.publish_tracked()`;
- `LocalRuntime` y `LocalRuntimeSnapshot` como producto del bootstrap local.

V0.1-C añade contratos operacionales separados. `CapabilityRecordStatus` no sustituye ni amplía `CapabilityState`; una capa de ingestión transforma `CapabilityObservation` en estado operacional. `FoundationRuntime` continúa como único owner de `SystemState`. Su tabla se extiende sólo con:

```text
INITIALIZING -> READY
```

Las demás transiciones, los estados terminales y los no-op al mismo estado conservan la semántica de V0.1-B. `ReadyGate` exige `INITIALIZING`; invocarlo desde `READY` también falla la precondición.

Los eventos nuevos reutilizan el contrato existente aunque `Event.payload` y `Event.provenance` todavía admitan mappings mutables. Los producers de V0.1-C sólo publican payloads escalares nuevos y no guardan esos mappings en contratos operacionales.

## C1 — Persistence Fabric

### Dos autoridades de persistencia

Bootstrap persistence y operational persistence son autoridades distintas.

La persistencia local atómica de V0.1-B continúa siendo autoridad para:

- continuidad de System Identity;
- continuidad de Worker Identity;
- estado crítico necesario para iniciar el runtime.

V0.1-C no migra ni duplica esa autoridad en PostgreSQL. PostgreSQL puede referenciar `system_identity_id` y `worker_id`, pero no los crea, repara ni resuelve.

PostgreSQL es autoridad para:

- estado actual del Capability Registry;
- historial de capability assessments;
- qualification runs y probe results;
- observaciones operacionales;
- readiness reports, checks y evidence;
- decisiones del Ready Gate;
- ready transition records;
- incidentes y registros de auditoría operacionales.

Esta separación evita que el runtime necesite la base operacional para descubrir las identidades requeridas para conectarse a ella.

### Stack y fronteras

El stack es PostgreSQL, SQLAlchemy 2.x, Psycopg 3 y Alembic. La dirección de dependencias es:

```text
Domain contracts -> repository/UoW ports <- mappers <- SQLAlchemy models <- PostgreSQL
```

Los adaptadores convierten explícitamente entre contratos y modelos ORM. No exponen sesiones, rows ni modelos ORM al dominio. El runtime no contiene SQL disperso.

PostgreSQL es requisito productivo para `READY`. Un fallo de conexión, incompatibilidad de schema o fallo de integridad produce un blocker de readiness. No existe fallback productivo a SQLite. Las pruebas unitarias pueden usar fakes in-memory; las pruebas contractuales de persistencia usan PostgreSQL real. Docker sólo facilita desarrollo y no es requisito del runtime: el DSN se configura independientemente.

### OperationalUnitOfWork

`OperationalUnitOfWork` queda limitado a V0.1-C. Expone repositorios operacionales y estas operaciones:

```python
class OperationalUnitOfWork(Protocol):
    capabilities: CapabilityRepository
    qualifications: QualificationRepository
    readiness: ReadinessRepository
    ready_gate: ReadyGateRepository
    audit: OperationalAuditRepository

    def __enter__(self) -> Self: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def __exit__(self, exc_type, exc, traceback) -> None: ...
```

Cada instancia posee una sola transacción. Salir sin `commit()` o con una excepción hace rollback. Un commit fallido también hace rollback y propaga un error tipado de persistencia. No se comparte una instancia entre ejecuciones concurrentes.

### Schema y migrations

Alembic es la única autoridad de versión del schema. El startup y readiness nunca ejecutan migraciones. `SchemaCompatibilityPolicy` contiene inicialmente sólo `EXACT_REVISION`: la revisión presente en PostgreSQL debe igualar exactamente la revisión requerida por el build. Tabla ausente, múltiples heads, revisión desconocida o mismatch producen `NOT_READY`.

La comparación de schema es de sólo lectura. Las migraciones se ejecutan como operación administrativa explícita fuera del flujo de readiness.

### SecretReference y configuración

`SecretReference` es un contrato mínimo:

```text
SecretReference
  provider: str
  key: str
```

`provider` identifica el mecanismo configurado y `key` el nombre opaco del secreto. El contrato no contiene el valor. La configuración de PostgreSQL separa un target sin credenciales de la referencia al secreto. Passwords y DSN completos con credenciales no se guardan en repo, configuración committed, eventos, evidence ni logs.

La evidence de base de datos puede contener identificador sanitizado del target, resultado de conexión y revisión de schema. Nunca contiene password, URI completa con secretos ni texto arbitrario del driver.

### Concurrencia e integridad

Los repositorios de estado actual usan `revision: int` positiva para optimistic concurrency. Toda actualización declara `expected_revision`; cero filas actualizadas produce `OptimisticConcurrencyError` y nunca sobrescribe silenciosamente otro cambio.

Los historiales, decisiones y resultados son append-only. Los repositorios rechazan IDs duplicados con contenido diferente. Un retry con el mismo ID y contenido canónico puede ser idempotente.

## C2 — Capability Registry

### Identidad y estado

Los IDs de capability son estables y provider-neutral. El perfil inicial usa:

```text
runtime.python
vcs.git
shell.powershell
storage.local
os.windows
runtime.node
runtime.npm
editor.vscode
container.docker
```

Un path ejecutable identifica un provider, nunca la capability. Una capability puede tener varios providers, pero cada `CapabilityRecord` representa un par `(worker_id, capability_id, provider_reference)`.

`CapabilityRecordStatus` contiene exactamente:

- `OBSERVED`;
- `QUALIFICATION_PENDING`;
- `QUALIFIED`;
- `DEGRADED`;
- `UNAVAILABLE`;
- `REVOKED`.

No contiene `AUTHORIZED`. `REVOKED` significa revocación explícita de eligibility para qualification, no revocación de autorización de ejecución.

### EvidenceEntry

`EvidenceEntry` es el único contrato de evidence nuevo compartido por C2-C5:

```text
EvidenceEntry
  source: str
  key: str
  normalized_value: str | int | float | bool | None
  output_digest: str | None
  diagnostic_excerpt: str | None
  observed_at: datetime
  provenance: tuple[ProvenanceEntry, ...]
```

`output_digest`, cuando existe, usa `sha256:<64 lowercase hex>`. `diagnostic_excerpt` es opcional, acotado por policy y sanitizado antes de construir el contrato. Raw stdout/stderr no se persiste por defecto. La evidence se deduplica por igualdad exacta, se ordena por su JSON canónico y se serializa de forma estable. No contiene secretos.

### CapabilityRecord

```text
CapabilityRecord
  capability_id: str
  worker_id: UUID
  status: CapabilityRecordStatus
  provider_reference: str
  provider_fingerprint: str
  observed_at: datetime
  qualified_at: datetime | None
  valid_until: datetime | None
  qualification_profile_version: str | None
  dependency_fingerprint: str | None
  worker_fingerprint: str
  evidence: tuple[EvidenceEntry, ...]
  failure_code: CapabilityFailureCode | None
  revision: int
  provenance: tuple[ProvenanceEntry, ...]
```

Invariantes:

- `revision >= 1`;
- `QUALIFIED` exige `qualified_at`, `valid_until` y profile version;
- `valid_until > qualified_at`;
- estados distintos de `QUALIFIED` tienen `qualified_at`, `valid_until` y profile version en `None`;
- `REVOKED`, `DEGRADED` y `UNAVAILABLE` exigen `failure_code`;
- `provider_reference` es una referencia normalizada y no incluye secretos.

El registro ingiere observaciones sin elevarlas a `QUALIFIED`. El estado actual cambia reemplazando el contrato completo bajo optimistic concurrency.

### CapabilityAssessment

```text
CapabilityAssessment
  assessment_id: UUID
  qualification_run_id: UUID
  capability_id: str
  worker_id: UUID
  provider_reference: str
  profile_version: str
  previous_status: CapabilityRecordStatus
  resulting_status: CapabilityRecordStatus
  assessed_at: datetime
  valid_until: datetime | None
  probe_result_ids: tuple[UUID, ...]
  failure_code: CapabilityFailureCode | None
  evidence: tuple[EvidenceEntry, ...]
  provenance: tuple[ProvenanceEntry, ...]
```

Assessments son append-only y nunca se actualizan ni eliminan para representar el estado actual.

`CapabilityFailureCode` mantiene la taxonomía del registry separada de los probes y contiene `OBSERVATION_UNAVAILABLE`, `QUALIFICATION_FAILED`, `QUALIFICATION_DEGRADED` y `ELIGIBILITY_REVOKED`. El assessment conserva los `ProbeResult` que explican el detalle técnico; no copia arbitrariamente un código de probe al estado actual.

### OperationalProfile

Requiredness vive en un perfil, no en `CapabilityRecord`:

```text
OperationalCapabilityRequirement
  capability_id: str
  requirement: RequirementLevel
  qualification_profile_version: str

OperationalProfile
  profile_id: str
  profile_version: str
  requirements: tuple[OperationalCapabilityRequirement, ...]
```

`RequirementLevel` contiene `REQUIRED` y `OPTIONAL`. No se repite un capability ID. El perfil inicial es `x13-windows-local-v0.1-c`, con versión `1`.

Required:

- `runtime.python`;
- `vcs.git`;
- `shell.powershell`;
- `storage.local`;
- `os.windows`.

Optional:

- `runtime.node`;
- `runtime.npm`;
- `editor.vscode`;
- `container.docker`.

El engine consume el perfil y no hardcodea Windows como requisito universal.

### Revocación y freshness

La requalification automática nunca cambia `REVOKED`. `clear_revocation()` es una operación explícita y auditada que sólo permite:

```text
REVOKED -> OBSERVED
```

Después puede ocurrir `OBSERVED -> QUALIFICATION_PENDING -> QUALIFIED`. No existe transición directa `REVOKED -> QUALIFIED`.

No se añade `STALE` al enum. `is_qualification_fresh(record, profile, now)` devuelve true sólo si:

- el record está `QUALIFIED`;
- `now < valid_until`;
- la versión del profile coincide;
- `provider_fingerprint` coincide con el provider actual;
- `dependency_fingerprint` coincide con sus dependencias actuales;
- el Worker fingerprint usado por el assessment sigue siendo el vigente.

La consulta no muta el record. Un valor expirado deja de contar para readiness aunque el estado persistido siga siendo `QUALIFIED`.

## C3 — Qualification Engine

### Responsabilidad

Qualification demuestra que una capability funciona bajo probes aprobados, reproducibles y no destructivos. El engine selecciona un `QualificationProfile`, obtiene un claim, ejecuta probes a través del runner, aplica una policy determinista y persiste run, results, assessment y record actual en una UoW.

No crea autorización ni ejecuta tareas del usuario.

Cada ejecución se representa mediante:

```text
QualificationRun
  qualification_run_id: UUID
  capability_id: str
  worker_id: UUID
  provider_reference: str
  profile_version: str
  status: QualificationRunStatus
  started_at: datetime
  completed_at: datetime | None
  lease_expires_at: datetime
  probe_result_ids: tuple[UUID, ...]
  failure_code: CapabilityFailureCode | None
```

`QualificationRunStatus` contiene `CLAIMED`, `RUNNING`, `COMPLETED`, `FAILED` y `ABANDONED`. `CLAIMED` y `RUNNING` no tienen `completed_at`; los estados terminales sí. Un run terminal no vuelve a estado activo.

### QualificationProfile y ProbeDefinition

```text
QualificationProfile
  capability_id: str
  profile_version: str
  required_probe_ids: tuple[str, ...]
  optional_probe_ids: tuple[str, ...]
  ttl_seconds: int
  dependency_requirements: tuple[str, ...]
  operational_thresholds: tuple[ThresholdEntry, ...]
  provider_constraints: tuple[ProviderConstraint, ...]

ProbeDefinition
  probe_id: str
  capability_id: str
  probe_type: ProbeType
  safety_class: ProbeSafetyClass
  command_id: str | None
  timeout_seconds: int
  max_output_chars: int
  working_directory_policy: str
  environment_policy: str
```

`ttl_seconds > 0`; required y optional no se solapan ni contienen duplicados. `ProbeDefinition` es declarativa: no contiene funciones, comandos libres ni objetos ejecutables. `command_id` referencia una entrada allowlisted del adaptador.

`ThresholdEntry` y `ProviderConstraint` son pares tipados de `key` y valor escalar. Las claves admitidas son validadas por el perfil concreto; claves desconocidas fallan configuración.

`ProbeType` contiene exactamente:

- `PRESENCE`;
- `VERSION`;
- `READ_ONLY_OPERATION`;
- `RESOURCE_CHECK`;
- `DEPENDENCY_CHECK`;
- `EPHEMERAL_SELF_CLEANING_PROBE`;
- `TRANSACTION_ROLLBACK_PROBE`.

`ProbeSafetyClass` contiene:

- `SAFE_READ_ONLY`;
- `LOCAL_OBSERVATION`;
- `EXTERNAL_READ_ONLY`;
- `SANDBOXED_LOCAL_MUTATION`;
- `TRANSACTION_ROLLBACK_PROBE`.

La configuración rechaza combinaciones incompatibles. Los dos probe types con mutación controlada exigen su safety class homóloga.

### SafeProbeRunner

El runner está separado del registry y aplica:

- allowlist por `command_id`;
- argumentos como secuencia, nunca texto de shell arbitrario;
- `shell=False`, sin elevación y sin fallback automático a `cmd.exe /c`;
- timeout obligatorio y output acotado;
- working directory controlado;
- environment construido por policy;
- una invocación de probe a la vez por runner.

V0.1-C no afirma un límite de child processes impuesto por el sistema operativo. Prefiere paths absolutos resueltos por discovery.

`MinimalProbeEnvironmentPolicy` no hereda `os.environ` completo. En Windows sólo puede copiar, cuando el probe lo declara necesario, `PATH`, `SYSTEMROOT`, `WINDIR`, `TEMP`, `TMP` y `PATHEXT`. El adaptador rechaza tokens, API keys, credenciales y variables no allowlisted.

Un provider `.CMD` presente que no pueda invocarse con el runner seguro produce `PASS` en presence y `UNSUPPORTED` en version. No se convierte automáticamente en `FAIL`; la policy del profile decide el assessment.

### Mutaciones controladas

`storage.local` verifica directorio de datos accesible, lectura, create/read/delete de un archivo temporal generado por el probe, cleanup y espacio libre mínimo. Sólo opera dentro del directorio propio de Orchestrator y nunca acepta un path arbitrario o documentos del usuario. El cleanup se intenta incluso tras fallo y su resultado queda en evidence.

El probe de integridad PostgreSQL inicia una transacción, usa un sentinel controlado en un namespace dedicado y siempre hace rollback. Nunca modifica business data permanente. Un rollback no confirmado es `ERROR` y bloquea readiness.

### ProbeResult y códigos

```text
ProbeResult
  probe_result_id: UUID
  probe_id: str
  capability_id: str
  worker_id: UUID
  provider_reference: str
  started_at: datetime
  completed_at: datetime
  outcome: ProbeOutcome
  normalized_value: str | int | float | bool | None
  failure_code: ProbeFailureCode | None
  evidence: tuple[EvidenceEntry, ...]
```

`completed_at >= started_at`. `PASS` exige `failure_code=None`; cualquier otro outcome exige un failure code.

`ProbeOutcome` contiene `PASS`, `FAIL`, `UNSUPPORTED`, `TIMEOUT` y `ERROR`.

`ProbeFailureCode` contiene inicialmente:

- `EXECUTABLE_NOT_FOUND`;
- `VERSION_UNAVAILABLE`;
- `DEPENDENCY_MISSING`;
- `TIMEOUT`;
- `OUTPUT_LIMIT_EXCEEDED`;
- `UNSUPPORTED_PLATFORM`;
- `PERMISSION_DENIED`;
- `INVALID_OUTPUT`;
- `PROBE_EXECUTION_FAILED`;
- `RESOURCE_INSUFFICIENT`.

Decisiones nunca dependen del texto de una excepción. Discovery failure, probe failure, readiness failure y gate denial conservan enums separados.

### Policy determinista

`DeterministicQualificationPolicy` produce el mismo resultado para el mismo profile, provider/dependency fingerprints y conjunto canónico de results.

- todos los required probes deben ser `PASS` para `QUALIFIED`;
- required `FAIL`, `TIMEOUT` o `ERROR` produce `DEGRADED` o `UNAVAILABLE` según el failure code explícito del profile;
- required `UNSUPPORTED` sólo permite `QUALIFIED` cuando el profile marca ese probe como satisfacible mediante una alternativa required que pasó; de otro modo produce `DEGRADED`;
- fallos optional producen `DEGRADED` sólo si el profile lo declara; en caso contrario preservan `QUALIFIED` y quedan en evidence;
- un record `REVOKED` permanece `REVOKED` sin ejecutar probes.

El engine persiste primero `QUALIFICATION_PENDING`, después el run y results, el assessment append-only y finalmente el record resultante en una transacción. Si la transacción falla no queda una qualification parcial visible.

### Requalification y lease

Triggers válidos:

- expiración TTL;
- cambio de versión o path del provider;
- cambio material del Worker fingerprint;
- cambio de dependencia;
- solicitud explícita;
- estado previo `DEGRADED`.

No se requalifica por cada request. El repositorio adquiere un claim por `(worker_id, capability_id, provider_reference)` usando row locking, `qualification_run_id` y `lease_expires_at`. Un claim vigente impide un segundo run. Un claim vencido puede reemplazarse atómicamente; el run anterior queda registrado como abandonado y no puede publicar un assessment posterior.

## C4 — Integrated Operational Verification

### OperationalReadinessVerifier

El verifier lee estado, ejecuta checks aprobados, recoge evidence y construye/persiste un report. No transiciona a `READY`, qualifica capabilities, repara la base, ejecuta migraciones, eleva trust, autoriza ni hace self-heal.

```text
VERIFY != REPAIR
```

Una evaluación obtiene un claim PostgreSQL para `(system_identity_id, worker_id)` con `readiness_run_id` y `lease_expires_at`. Sólo una evaluación vigente opera sobre ese par. Un lease vencido se recupera como en qualification, sin reutilizar resultados incompletos.

### ReadinessCheck

```text
ReadinessCheck
  check_id: str
  status: ReadinessCheckStatus
  requirement: RequirementLevel
  evaluated_at: datetime
  failure_code: ReadinessFailureCode | None
  evidence: tuple[EvidenceEntry, ...]
```

`ReadinessCheckStatus` contiene `PASS`, `FAIL` y `WARNING`. `PASS` exige `failure_code=None`; `FAIL` y `WARNING` exigen un código. El campo se llama `requirement`, no severity.

Los check IDs obligatorios son:

- `identity`;
- `security`;
- `worker_continuity`;
- `database_connectivity`;
- `database_schema`;
- `persistence_integrity`;
- `required_capabilities`;
- `qualification_freshness`;
- `worker_health`;
- `event_pipeline`;
- `configuration_integrity`.

`ReadinessFailureCode` contiene exactamente:

- `IDENTITY_INVALID`;
- `SECURITY_INTEGRITY_FAILED`;
- `WORKER_CONTINUITY_FAILED`;
- `DATABASE_UNREACHABLE`;
- `SCHEMA_INCOMPATIBLE`;
- `PERSISTENCE_INTEGRITY_FAILED`;
- `REQUIRED_CAPABILITY_NOT_QUALIFIED`;
- `QUALIFICATION_EXPIRED`;
- `WORKER_HEALTH_DEGRADED`;
- `EVENT_PIPELINE_FAILED`;
- `CONFIGURATION_INVALID`;
- `CHECK_EXECUTION_FAILED`.

Los once primeros valores son la taxonomía baseline aprobada. `CHECK_EXECUTION_FAILED` clasifica exclusivamente una excepción inesperada del adaptador de un check; no reemplaza un código específico cuando la causa fue identificada.

### OperationalReadinessPolicy

```text
OperationalReadinessPolicy
  policy_version: str
  required_check_ids: tuple[str, ...]
  accepted_health_states: tuple[HealthState, ...]
  schema_compatibility_policy: SchemaCompatibilityPolicy
  report_ttl_seconds: int
  qualification_freshness_required: bool
  thresholds: tuple[ThresholdEntry, ...]
  compatible_profiles: tuple[ProfileReference, ...]
  require_audit_subscriber: bool
```

`report_ttl_seconds > 0`. `ProfileReference` contiene `profile_id` y `profile_version`. El policy inicial exige los once check IDs fijados, acepta `HEALTHY` y `WARNING`, usa `EXACT_REVISION`, exige qualification fresh y no requiere subscriber de auditoría; por eso cero subscribers no bloquea por sí mismo. IDs, thresholds o profiles desconocidos fallan configuración sin defaults silenciosos.

### OperationalReadinessReport

```text
OperationalReadinessReport
  report_id: UUID
  system_identity_id: UUID
  worker_id: UUID
  evaluation_started_at: datetime
  evaluation_completed_at: datetime
  policy_version: str
  operational_profile_id: str
  operational_profile_version: str
  overall_status: OperationalReadinessStatus
  valid_until: datetime
  checks: tuple[ReadinessCheck, ...]
  blockers: tuple[str, ...]
  warnings: tuple[str, ...]
  evidence: tuple[EvidenceEntry, ...]
```

`OperationalReadinessStatus` contiene `READY_ELIGIBLE`, `READY_WITH_WARNINGS` y `NOT_READY`. `valid_until > evaluation_completed_at >= evaluation_started_at`. Checks se ordenan por `check_id`; blockers y warnings contienen check IDs únicos ordenados.

La policy calcula:

- cualquier required `FAIL` -> `NOT_READY` y su ID en blockers;
- sin blockers y al menos un `WARNING` -> `READY_WITH_WARNINGS`;
- todos los checks efectivos en `PASS` -> `READY_ELIGIBLE`.

Un report es vigente sólo mientras `now < valid_until` y sus policy/profile versions coinciden con las activas. Consultarlo no lo modifica.

### Semántica de checks

- **identity:** exige System Identity existente, continuidad válida y snapshot consistente; nunca genera una identidad.
- **security:** exige `identity_integrity=True`, trust distinto de `REVOKED` y ausencia de fallo crítico de seguridad. Un trust level alto no es requisito.
- **worker_continuity:** exige exactamente un Worker coherente y valida worker ID, Worker identity ID, system identity ID y evidence de continuidad.
- **database_connectivity:** abre conexión real, inicia transacción, ejecuta lectura y cierra limpiamente. Un puerto TCP abierto no basta.
- **database_schema:** aplica `EXACT_REVISION`; nunca migra.
- **persistence_integrity:** verifica repositories/UoW mediante lectura o probe con rollback, sin business data permanente.
- **required_capabilities:** exige que cada requirement `REQUIRED` tenga un record `QUALIFIED` para un provider válido.
- **qualification_freshness:** exige freshness efectiva de cada capability required.
- **worker_health:** `HEALTHY` y `WARNING` pasan; `DEGRADED` o `CRITICAL` bloquean. `RECOVERING` bloquea en V0.1-C porque aún no representa estabilidad operacional.
- **event_pipeline:** publica un evento de readiness seguro mediante `publish_tracked`; cero subscribers es entrega técnicamente válida según V0.1-B, pero la configuración puede exigir un subscriber de auditoría. Failure o entrega parcial bloquean.
- **configuration_integrity:** valida configuración completa, profile IDs/versions, DSN sanitizado, secret reference y allowlists.

Problemas de capabilities optional producen warnings y no blockers globales. Cualquier exception inesperada de un check se convierte en `FAIL/CHECK_EXECUTION_FAILED`, sin persistir texto arbitrario de la excepción.

## C5 — READY Gate

### Responsabilidad y precondiciones

`ReadyGate` es el único componente de V0.1-C que solicita `FoundationRuntime.transition_to(SystemState.READY)`. Consume un report ya existente; no vuelve a ejecutar checks ni qualification.

Antes de consumir IDs, leer reloj, abrir UoW, publicar eventos o cambiar estado, valida que `foundation_runtime.state is INITIALIZING`. Cualquier otro estado produce `RuntimeError` sin efectos.

También valida que el report:

- pertenece al System Identity y Worker actuales;
- coincide con policy y operational profile activos;
- está vigente con `now < valid_until`;
- tiene `READY_ELIGIBLE` o `READY_WITH_WARNINGS` para conceder.

Un report inválido, stale o `NOT_READY` se deniega; no se recalcula dentro del gate.

### Contratos del gate

```text
ReadyGateDecision
  decision_id: UUID
  report_id: UUID
  system_identity_id: UUID
  worker_id: UUID
  outcome: ReadyGateOutcome
  decided_at: datetime
  policy_version: str
  operational_profile_id: str
  operational_profile_version: str
  reason_codes: tuple[GateDenialCode, ...]
  evidence_reference: str
  provenance: tuple[ProvenanceEntry, ...]

ReadyTransitionRecord
  transition_id: UUID
  decision_id: UUID
  report_id: UUID
  from_state: SystemState
  to_state: SystemState
  status: ReadyTransitionStatus
  created_at: datetime
  updated_at: datetime
  failure_code: ReadyTransitionFailureCode | None
  revision: int
  provenance: tuple[ProvenanceEntry, ...]
```

`ReadyGateOutcome` contiene `GRANTED` y `DENIED`. `GateDenialCode` contiene `REPORT_EXPIRED`, `REPORT_IDENTITY_MISMATCH`, `REPORT_WORKER_MISMATCH`, `POLICY_VERSION_MISMATCH`, `REPORT_NOT_READY` e `INVALID_RUNTIME_STATE`.

`ReadyTransitionStatus` contiene `PENDING`, `APPLIED`, `FAILED` y `ABANDONED`. `ReadyTransitionFailureCode` contiene `GRANTED_EVENT_PUBLICATION_FAILED`, `STATE_TRANSITION_FAILED` y `PENDING_FROM_PREVIOUS_BOOT`.

Una decisión `GRANTED` tiene `reason_codes=()`. Una decisión `DENIED` exige al menos un reason code, ordenado y sin duplicados. `evidence_reference` usa `sha256:<64 lowercase hex>` y referencia el report persistido sin duplicar su evidence. `INVALID_RUNTIME_STATE` queda reservado en la taxonomía para auditoría externa; el método público del gate trata ese caso como misuse de API y lanza `RuntimeError` antes de crear una decisión o cualquier otro efecto. Un transition record sólo representa `INITIALIZING -> READY`, comienza `PENDING`, usa optimistic concurrency y es append-only salvo sus campos status, updated time, failure code y revision.

### Eventos y causalidad

Los eventos son:

- `ready_gate.evaluated`;
- `ready_gate.granted`;
- `ready_gate.denied`;
- `runtime.ready`.

Usan source `orchestrator.runtime.ready_gate`, priority 100, clock e ID factories inyectadas y el patrón de correlation/causation de `LocalRuntime`. Payloads exactos:

```text
ready_gate.evaluated
  decision_id: str
  report_id: str
  outcome: str

ready_gate.granted | ready_gate.denied
  decision_id: str
  report_id: str
  worker_id: str
  reason_code: str | None

runtime.ready
  decision_id: str
  transition_id: str
  worker_id: str
  operational_profile_id: str
```

No incluyen evidence completa, snapshots, exceptions, DSN ni secretos. Cero subscribers es publicación exitosa conforme al EventBus actual. Entrega parcial es fallo.

### Flujo DENIED

El orden exacto es:

1. validar precondición `INITIALIZING`;
2. leer una vez el reloj y evaluar el report;
3. en una UoW persistir `ReadyGateDecision(DENIED)` y commit;
4. publicar `ready_gate.evaluated`;
5. publicar `ready_gate.denied`;
6. mantener `INITIALIZING`.

El gate no decide `DEGRADED`, `LOCKED` ni `FAILED`. Un fallo de persistencia impide publicar eventos y se propaga. Un fallo de publicación se registra como incidente operacional en una nueva UoW cuando sea posible, se propaga y no cambia el estado.

### Flujo GRANTED

El orden exacto es:

1. validar precondición `INITIALIZING`;
2. leer una vez el reloj y evaluar el report existente;
3. en una misma UoW persistir `ReadyGateDecision(GRANTED)` y `ReadyTransitionRecord(PENDING)`, y commit;
4. publicar `ready_gate.evaluated`;
5. publicar `ready_gate.granted`;
6. si ambas publicaciones fueron correctas, llamar `foundation_runtime.transition_to(READY)`;
7. en una UoW actualizar el transition record a `APPLIED`;
8. publicar `runtime.ready`.

Si `ready_gate.evaluated` o `ready_gate.granted` falla, no se solicita `READY`; el transition record cambia a `FAILED/GRANTED_EVENT_PUBLICATION_FAILED`, el runtime permanece `INITIALIZING` y se persiste un incidente. Si la transición falla, el record cambia a `FAILED/STATE_TRANSITION_FAILED` y se propaga.

Una vez aplicado `READY`, no se revierte por un fallo posterior. Si actualizar `APPLIED` falla, el estado permanece `READY`, se intenta persistir un incidente y el error se propaga; el record `PENDING` será reconciliado en el siguiente boot. Si `runtime.ready` falla, el estado continúa `READY`, el record continúa `APPLIED` y se registra el incidente sin transicionar a `FAILED`.

### Reconciliación

`ReadyTransitionReconciler` corre durante un nuevo boot antes de una evaluación nueva. Todo record `PENDING` de un boot anterior cambia a `ABANDONED/PENDING_FROM_PREVIOUS_BOOT` bajo optimistic concurrency. Nunca aplica `READY` automáticamente ni reutiliza el report previo. Un `PENDING` del boot actual pertenece exclusivamente al gate que lo creó.

Cada boot comienza su ciclo operacional desde `INITIALIZING`, verifica PostgreSQL, freshness y readiness, y ejecuta nuevamente el gate. `READY` es propiedad del estado actual, no un certificado perpetuo.

## Puertos principales

Los puertos mínimos son:

- `CapabilityRepository`: get/list/upsert con expected revision y clear revocation;
- `QualificationRepository`: claims, runs, results y assessments append-only;
- `ReadinessRepository`: claims, reports y checks append-only;
- `ReadyGateRepository`: decisions append-only y transition records versionados;
- `OperationalAuditRepository`: incidentes sanitizados append-only;
- `OperationalUnitOfWorkFactory`: una UoW nueva por operación;
- `ProbeRunner`: ejecución exclusiva de `ProbeDefinition` aprobadas;
- `SchemaRevisionReader`: lectura de revisión Alembic;
- `SecretResolver`: resolución tardía de `SecretReference`, fuera de contratos y evidence.

Las interfaces devuelven contratos de dominio. Las implementaciones PostgreSQL deben cumplir los mismos contract tests que los fakes, más pruebas reales de transacción, locking, lease, rollback y optimistic concurrency.

## Orden de integración

V0.1-C se integra en este orden:

1. contratos operacionales, validación UTC e inmutabilidad profunda;
2. configuración segura, mappers, schema Alembic, repositories y UoW;
3. ingestión de observations y Capability Registry;
4. SafeProbeRunner, profiles, qualification policy y engine;
5. verifier y reports de readiness;
6. ReadyGate, records, eventos y reconciler;
7. wiring productivo e integración PostgreSQL real;
8. Two-Boot READY Test y failure injection.

No se habilita la transición a `READY` antes de disponer del gate completo y sus pruebas.

## Estrategia de verificación

### Contratos y unit tests

- deep immutability, campos extra prohibidos y UTC estricto;
- invariantes de records, assessments, results, reports y transitions;
- separación de observed, qualified, ready y authorization;
- policy determinista con resultados canónicos;
- freshness sin mutación implícita;
- revocation recovery explícita;
- requiredness sólo desde OperationalProfile;
- validación de profiles, probes, environment y evidence sanitizada;
- precondición del gate sin consumo de IDs/reloj ni efectos;
- tabla de transición con única adición `INITIALIZING -> READY`.

### Contract tests PostgreSQL

- migrations desde base vacía hasta revisión exacta;
- mismatch sin auto-migrate;
- rollback de UoW;
- historial append-only;
- optimistic concurrency;
- row claim y recuperación de lease vencido;
- idempotencia por ID y rechazo de contenido divergente;
- transaction rollback probe sin business data persistente;
- ausencia de secretos en errores, events, logs y evidence.

SQLite no satisface esta puerta.

### Integración operacional

- ingestión de observations reales del Worker local;
- qualification de capabilities required y comportamiento optional;
- `.CMD` presence PASS/version UNSUPPORTED sin shell;
- PostgreSQL requerido aun cuando Docker esté ausente;
- readiness `READY_ELIGIBLE`, `READY_WITH_WARNINGS` y `NOT_READY`;
- gate granted/denied, fallos de publicación y fallos de persistencia;
- reconciliación de PENDING sin aplicar READY;
- concurrency de qualification y readiness.

### Two-Boot READY Test

Boot 1 debe ejecutar:

```text
INITIALIZING -> bootstrap local -> operational persistence
-> qualification -> readiness -> gate -> READY
```

Boot 2 reutiliza identidades bootstrap y estado operacional histórico, pero no hereda `READY`. Debe repetir bootstrap, reconciliar PENDING, verificar PostgreSQL y schema, evaluar freshness, producir un report nuevo y pasar nuevamente por el gate antes de alcanzar `READY`.

### Failure injection

Se cubren como mínimo:

- PostgreSQL no disponible;
- secret reference no resoluble sin filtrar secretos;
- schema incorrecto;
- fallo de commit y rollback;
- optimistic concurrency conflict;
- lease abandonado;
- probe timeout y output limit;
- permission denied en `storage.local`;
- cleanup failure;
- rollback PostgreSQL no confirmado;
- capability required unavailable, revoked o expired;
- health blocking;
- event delivery zero, parcial y fallida según policy;
- report stale o de identidad/profile distinto;
- crash después de `PENDING` y antes de `READY`;
- fallo de `runtime.ready` después de `APPLIED`.

## Privacidad y seguridad

Los probes sólo observan o mutan recursos expresamente aprobados. No leen documentos personales, navegadores, cookies, portapapeles, credenciales, claves privadas ni variables de entorno no allowlisted. No elevan privilegios, no ejecutan texto arbitrario y no construyen un Execution Fabric.

Errores externos se traducen a enums estables. Los detalles diagnósticos permitidos se acotan, sanitizan y digieren antes de entrar en contratos. El resolver de secretos entrega credenciales directamente al adaptador de conexión y nunca al dominio.

## Fuera de alcance

V0.1-C no incluye:

- cognitive memory o planner;
- routing de modelos o providers de IA;
- agent execution, MCP o A2A;
- GUI, voice o computer control;
- ejecución autónoma;
- sistema de authorization;
- self-modification o autonomous recovery;
- Workers distribuidos;
- aprovisionamiento remoto de PostgreSQL;
- vault completo de credenciales;
- packaging `.exe` o installer.

## Puerta de cierre V0.1-C

V0.1-C se considera completa sólo cuando evidencia conjuntamente:

- PostgreSQL real, migrations y schema exacto;
- ports/adapters, mappers y Operational UoW;
- Capability Registry con historia, revisions y revocation explícita;
- Qualification Engine determinista y probes seguros;
- qualification vigente de todas las capabilities required del perfil;
- OperationalReadinessVerifier y report persistido;
- ReadyGate con decision y transition records;
- transición única `INITIALIZING -> READY`;
- auditoría y eventos sanitizados;
- integration tests PostgreSQL;
- Two-Boot READY Test;
- matriz de failure injection;
- árbol Git limpio.

Durante toda la milestone se mantiene:

```text
READY != AUTHORIZED != EXECUTED
```
