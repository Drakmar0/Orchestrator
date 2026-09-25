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

V0.1-C se divide en seis componentes:

- C1 — Persistence Fabric;
- C2 — Capability Registry;
- C3 — Qualification Engine;
- C4 — Integrated Operational Verification;
- C5 — READY Gate;
- C6 — Operational Audit.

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

V0.1-C añade contratos operacionales separados. `CapabilityRecordStatus` no sustituye ni amplía `CapabilityState`; una capa de ingestión consume el `LocalRuntimeSnapshot` completo y transforma sus hechos en estado operacional. `FoundationRuntime` continúa como único owner de `SystemState`. Su tabla se extiende sólo con:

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
- readiness reports con su evidence y checks asociados explícitamente;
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

Cada instancia pertenece exclusivamente al estado operacional PostgreSQL y coordina exactamente los cinco repositorios anteriores: todos comparten una sola `Session` de SQLAlchemy y una sola transacción de base de datos. El commit es explícito:

```text
with uow:
    ...
    uow.commit()
```

Salir del contexto sin `commit()` hace rollback; una excepción antes del commit hace rollback; un commit fallido hace rollback y propaga un `OperationalPersistenceError` sanitizado. La UoW no expone `Session` ni `Connection` en contratos de dominio o de aplicación: los adaptadores retienen la sesión en infraestructura. No se comparte una instancia entre ejecuciones concurrentes.

La UoW operacional no incluye bootstrap persistence, `WorkerRegistry`, la autoridad de identidad de sistema, `SchemaRevisionReader`, `ProbeRunner`, `SecretResolver`, ejecución de comandos, migraciones Alembic, efectos externos ni transacciones distribuidas.

Invariante: una transacción operacional PostgreSQL coordina atómicamente sólo mutaciones de persistencia operacional. No convierte en participantes transaccionales a sistemas externos ni a otras autoridades de persistencia.

### Schema y migrations

Alembic es la única autoridad de versión del schema. El startup y readiness nunca ejecutan migraciones. `SchemaCompatibilityPolicy` contiene inicialmente sólo `EXACT_REVISION`: la revisión presente en PostgreSQL debe igualar exactamente la revisión requerida por el build. Tabla ausente, múltiples heads, revisión desconocida o mismatch producen `NOT_READY`.

La comparación de schema es de sólo lectura. Las migraciones se ejecutan como operación administrativa explícita fuera del flujo de readiness.

`SchemaRevisionReader.current_revision() -> tuple[str, ...]` observa todos los heads de Alembic sin decidir compatibilidad. Una tabla `alembic_version` existente sin filas devuelve `()`; un head devuelve una tupla singleton; múltiples heads se devuelven completos y en orden lexicográfico ascendente, sin deduplicación silenciosa, selección preferida ni codificación delimitada. Una tabla ausente o un fallo de conexión, driver, query o lectura eleva `OperationalPersistenceError` con un mensaje estable y sanitizado. `schema_is_compatible()` conserva la autoridad de política y, para `EXACT_REVISION`, acepta únicamente `current == (required,)`. El lector no migra ni repara el schema.

### SecretReference y configuración

`SecretReference` es un contrato mínimo:

```text
SecretReference
  provider: str
  key: str
```

`provider` identifica el mecanismo configurado y `key` el nombre opaco del secreto. El contrato no contiene el valor. La configuración de PostgreSQL separa un target sin credenciales de la referencia al secreto. Passwords y DSN completos con credenciales no se guardan en repo, configuración committed, eventos, evidence ni logs.

`SecretReference`, `PostgreSQLConfig` y `OperationalConfig` declaran localmente `model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)`: la inmutabilidad profunda y el rechazo de campos extra se heredan de `ContractModel`, que no se modifica, y `hide_input_in_errors=True` garantiza que la representación textual del `ValidationError` no exponga el input rechazado (nunca `input_value=`, `input_type=`, el target rechazado ni ningún valor de secreto).

El `ValidationError` crudo de Pydantic es internal-only. La construcción directa de estos modelos puede elevarlo, pero ningún límite público lo emite, registra, persiste ni lo coloca en eventos o evidence: `str(exc)` y `exc.errors()` no son superficies públicas, de log ni de error. Cuando se necesita información estructurada para mapear a un error público sanitizado, se usa `exc.errors(include_input=False, include_context=False)`, que no contiene el input ni el contexto arbitrario, y se traduce a los errores tipados sanitizados existentes (p. ej. `ConfigurationError`, `SecretResolutionError`).

La `key` de `SecretReference` es un nombre opaco (p. ej. `TEST_DB_PASSWORD`): no es un valor secreto y puede aparecer en la serialización de la configuración. El valor resuelto del secreto nunca entra en `SecretReference`, `PostgreSQLConfig`, `OperationalConfig`, `model_dump()` ni `model_dump_json()`, y nunca aparece en errores, logs ni evidence. El target de PostgreSQL permanece libre de credenciales: nunca user-info (usuario o contraseña) ni parámetros de query con material de contraseña.

La evidence de base de datos puede contener identificador sanitizado del target, resultado de conexión y revisión de schema. Nunca contiene password, URI completa con secretos ni texto arbitrario del driver.

### Concurrencia e integridad

Los repositorios versionados usan `revision: int` positiva para optimistic concurrency. El optimistic locking aplica sólo donde el contrato público committed expone `expected_revision` — `CapabilityRepository.put(..., expected_revision=...)` y `ReadyGateRepository.put_transition(..., expected_revision=...)` — y no se añade a métodos de repositorios cuyo contrato no lo declara. El `UPDATE` se condiciona por la revisión persistida: conceptualmente `UPDATE ... SET ..., revision = revision + 1 WHERE ... AND revision = expected_revision`. Exactamente una fila coincidente es éxito; cero filas produce `OptimisticConcurrencyError`. Nunca hay sobrescritura silenciosa ni protección basada sólo en un SELECT-compare en Python. Una mutación válida avanza `revision` exactamente en uno y la persistencia impide saltos arbitrarios de revisión controlados por el llamador. No se crea una taxonomía de excepciones de concurrencia nueva y el repositorio no reintenta automáticamente tras `OptimisticConcurrencyError`: la relectura y la replanificación pertenecen a capas superiores. El bloqueo pesimista de fila y la verificación optimista de revisión son complementarios, no sustitutos.

Invariante: una mutación versionada sólo puede aplicar sobre exactamente la revisión persistida que el llamador declara haber observado.

Los tres mecanismos de persistencia permanecen distintos y no se colapsan en un comportamiento genérico:

```text
APPEND-ONLY RECORD → evidencia histórica inmutable
VERSIONED RECORD   → expected_revision + optimistic locking
CLAIMED RECORD     → lease + row lock + validación de finalización
```

### Claims y leases

`QualificationRepository` y `ReadinessRepository` comparten el mismo modelo conceptual de claim. `claim(...)` es la adquisición atómica de una propiedad temporal: crea o adquiere el claim cuando está permitido, rechaza un claim vivo incompatible con `ClaimUnavailableError` y no depende de una secuencia SELECT-then-INSERT en Python, propensa a carreras. La duración del lease es policy de la capa de servicio: el repositorio recibe `started_at` y `lease_expires_at` como valores explícitos y no decide internamente `now + 120 seconds` ni depende de un reloj de sistema implícito para la validez del lease.

La selección del `QualificationProfile` pertenece al `QualificationEngine`. Por ello, `QualificationRepository.claim(key, run_id, profile_version, started_at, lease_expires_at)` recibe `profile_version` explícitamente y persiste exactamente ese valor en el nuevo `QualificationRun`; no lo deriva de `CapabilityKey`, `CapabilityRecord`, un catálogo, una constante ni un default, y no lo normaliza ni sustituye. `CapabilityRecord.qualification_profile_version` puede ser legítimamente `None` antes de la qualification. La selección del profile, la persistencia del claim y el estado actual de la capability son responsabilidades distintas.

`started_at` es tanto el timestamp inicial del nuevo claim como el instante autoritativo de evaluación durante su adquisición. Si el claim incompatible existente cumple `existing.lease_expires_at > started_at`, sigue vivo y `claim(...)` produce `ClaimUnavailableError`. Si cumple `existing.lease_expires_at <= started_at`, está vencido: el repositorio puede reemplazarlo atómicamente, marca el record superseded como `ABANDONED` y adquiere el nuevo claim. `claim(...)` no usa `datetime.now()`, `utcnow()`, `CURRENT_TIMESTAMP` ni otra fuente temporal oculta para decidir vigencia.

`require_owned_live_run_for_update(..., now)` y `require_owned_live_claim_for_update(..., now)` localizan el record reclamado exacto, adquieren el row lock necesario, verifican existencia, estado activo vigente y lease vivo en el `now` suministrado, y lo devuelven sólo si sigue siendo legítimamente finalizable. Nunca renuevan, extienden, reviven, reasignan ni recuperan silenciosamente.

`complete(...)` opera sobre un claim ya validado para update, completa dentro de la misma transacción, no readquiere propiedad y admite sólo una finalización concurrente legítima.

V0.1-C no incorpora heartbeat, renewal de lease, extensión, reclaim general, reconciliación automática ni una API standalone de abandono de claims expirados. Cuando el diseño committed define que `claim()` reemplaza atómicamente un lease vencido y marca el record superseded como `ABANDONED` (C3, C4), ese reemplazo permanece como parte de la operación atómica de claim; no se introduce ninguna API general de abandono ni reconciliación.

Invariante: un claim concede el derecho temporal a intentar la finalización; la finalización sólo se acepta mientras el claim permanece vivo y válido dentro de la transacción que ejecuta la actualización.

### Registros append-only e idempotencia

Los registros de evidencia histórica son append-only: `OperationalAuditRecord`, `CapabilityAssessment`, `ProbeResult`, `ReadyGateDecision` y todo otro record vigente cuyo contrato de repositorio expone sólo semántica append/add. La escritura es sólo `INSERT`: un identificador nuevo se inserta; el mismo identificador con contenido canónico idéntico es un éxito idempotente sin segundo insert, update, mutación ni reemplazo; el mismo identificador con contenido canónico divergente produce `AppendOnlyConflictError`. Un retry idempotente nunca reescribe la fila persistida.

No existe update, delete, replace, merge ni upsert para evidencia append-only: la única escritura es `INSERT` y el éxito idempotente de un retry no muta la fila existente. Los primary keys y unique constraints de la base son el mecanismo autoritativo de integridad concurrente; no se confía sólo en un SELECT previo al INSERT. Tras una colisión de unicidad el repositorio puede distinguir duplicado idéntico de divergente, pero nunca muta la fila existente. Los fallos de persistencia y de constraints se traducen a la taxonomía estable existente sin exponer SQL crudo, excepciones de driver, DSN, credenciales ni parámetros sensibles.

Los inserts append-only participan en la transacción de la `OperationalUnitOfWork` que los rodea y no auto-commitean de forma independiente. Una operación atómica típica es la mutación de un `CapabilityRecord` junto con el append de su `CapabilityAssessment` y de un `OperationalAuditRecord`: si la transacción falla, todo hace rollback. Los repositorios no publican eventos externos directamente y V0.1-C no añade comportamiento de cleanup, retención, purge ni archive.

`OperationalAuditRepository.query(...)` permanece de sólo lectura y conserva la semántica aprobada: los filtros se combinan con AND y el orden es determinista — `occurred_at ASC`, `audit_id ASC`. `ReadyGateDecision` es evidencia histórica inmutable; `ReadyTransitionRecord` es distinto: record versionado con optimistic locking.

Invariante: un record append-only representa evidencia histórica. Una vez persistido, el repositorio no puede reinterpretarlo ni reescribirlo; el éxito idempotente de un retry con contenido idéntico no lo autoriza.

### Dominio ↔ ORM

Los contratos operacionales permanecen independientes de SQLAlchemy y los contratos de dominio no se convierten en modelos ORM. Existe una representación de persistencia separada en infraestructura y la dirección es `contratos de dominio → ports → adaptadores PostgreSQL → mappers explícitos → representación ORM → PostgreSQL`. Los repositorios aceptan y devuelven sólo objetos de dominio. No se filtran `Row`, entidades ORM, `Mapped(...)`, `Session`, `Connection`, `_sa_instance_state` ni proxies lazy fuera de infraestructura. Los mappers son funciones o clases explícitas, pequeñas y deterministas, consistentes con el estilo existente de repositorios; V0.1-C no construye un framework genérico de mappers.

El mapping preserva la semántica exacta del dominio para UUID, enums, revisiones, timestamps, tuples, valores nullable y no nullable, campos de claim y lease, e identificadores de correlación. Los tuples contractuales siguen siendo tuples al devolverse; los enums se reconstruyen como valores de enum del dominio, nunca como strings sueltos; la semántica timezone-aware de los datetimes no se degrada silenciosamente. La lógica de mapping no decide expiración de claim, compatibilidad, autorización, renewal de lease ni policy de optimistic locking: eso pertenece a la lógica de repositorio y de servicio.

Un fallo de mapping de datos persistidos a un contrato de dominio válido produce un `OperationalPersistenceError` sanitizado; nunca se exponen `ValueError`, `KeyError` ni `TypeError` crudos de infraestructura. Los objetos de dominio devueltos están completamente materializados: no existe SQL lazy posterior cuando el código de dominio o de aplicación los accede.

Invariante: la persistencia puede cambiar su representación interna sin cambiar los contratos operacionales, siempre que la semántica del dominio se preserve exactamente.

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

Un path ejecutable identifica un provider, nunca la capability. Una capability puede tener varios providers, pero cada `CapabilityRecord` representa la terna `(worker_id, capability_id, provider_reference)`.

`CapabilityRecordStatus` contiene exactamente:

- `OBSERVED`;
- `QUALIFICATION_PENDING`;
- `QUALIFIED`;
- `DEGRADED`;
- `UNAVAILABLE`;
- `REVOKED`.

No contiene `AUTHORIZED`. `REVOKED` significa revocación explícita de eligibility para qualification, no revocación de autorización de ejecución.

### Ingestión desde V0.1-B

`CapabilityObservationIngestor` consume un `LocalRuntimeSnapshot` completo. `LocalRuntimeSnapshot.capabilities` conserva el resumen histórico de V0.1-B, pero no es la única autoridad de identidad de providers: V0.1-B consolida Node.js y npm en `javascript_runtime` y esa vista ya no permite separarlos. V0.1-C usa los `RuntimeObservation` originales para evitar pérdida de información y no modifica ningún contrato de V0.1-B.

El mapping exacto es:

```text
RuntimeObservation.name  CapabilityRecord.capability_id
Python                   runtime.python
Git                      vcs.git
PowerShell               shell.powershell
Node.js                   runtime.node
npm                       runtime.npm
VS Code                   editor.vscode
Docker                    container.docker

EnvironmentSnapshot      os.windows
bootstrap state directory storage.local
```

Para runtimes, cada observación produce su propio record y provider. `available=True` con versión produce `OBSERVED`; `available=True` sin versión produce `DEGRADED/OBSERVATION_INCOMPLETE`; `available=False` produce `UNAVAILABLE/OBSERVATION_UNAVAILABLE`. Node.js y npm nunca se vuelven a consolidar dentro del registry.

`os.windows` queda `OBSERVED` sólo cuando `EnvironmentSnapshot.os_name`, normalizado sin distinguir mayúsculas, es `Windows`; cualquier otro valor produce `UNAVAILABLE/OBSERVATION_UNAVAILABLE`. `storage.local` queda inicialmente `OBSERVED` cuando el bootstrap local terminó y su directorio de estado configurado fue usado por la persistencia de continuidad; esto sólo observa el provider. El probe posterior de qualification demuestra create/read/delete, cleanup y espacio libre.

Un provider runtime presente usa un `provider_reference` `sha256:` derivado del nombre y path normalizados; su `provider_fingerprint` incorpora además versión y arquitectura. Así un cambio de versión conserva la identidad del provider y dispara requalification, mientras un cambio de path crea una nueva identidad de provider. Un runtime ausente usa una referencia lógica estable `runtime:<normalized-name>:unavailable` y `provider_fingerprint=None`. El provider de `storage.local` usa un digest del path canónico, nunca el path personal en texto. Evidence conserva provenance y hechos sanitizados sin exponer paths personales completos.

La ingestión sólo puede asignar como estado nuevo `OBSERVED`, `DEGRADED` o `UNAVAILABLE` bajo optimistic concurrency. Puede refrescar campos factuales de un record `QUALIFIED` preservando su estado cuando la qualification continúa vigente. Nunca produce `QUALIFICATION_PENDING`, `QUALIFIED` o `REVOKED`, nunca limpia una revocación y nunca ejecuta probes.

Al combinar una observación con estado ya persistido:

- un record `REVOKED` se preserva completo y nunca se recupera ni se refresca implícitamente;
- un record con claim `QUALIFICATION_PENDING` vigente no es sobrescrito por ingestión;
- un record `QUALIFIED` conserva qualification cuando provider, dependency y Worker fingerprints siguen vigentes; actualiza `observed_at`, evidence y revision;
- si cualquiera de esos fingerprints cambió, el record deja de ser efectivamente fresh, adopta el estado observado correspondiente y limpia los campos de qualification;
- cuando un provider previamente conocido deja de aparecer en el conjunto completo de runtimes, su record cambia a `UNAVAILABLE/OBSERVATION_UNAVAILABLE`;
- un provider nuevo crea un record independiente, sin borrar el historial del provider anterior.

Readiness sólo considera providers presentes en el conjunto de observación actual. Un record histórico `QUALIFIED` cuyo provider ya no está presente nunca satisface una capability required.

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
  provider_fingerprint: str | None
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
- `QUALIFIED` exige `provider_fingerprint`, `qualified_at`, `valid_until` y profile version;
- `valid_until > qualified_at`;
- estados distintos de `QUALIFIED` tienen `qualified_at`, `valid_until` y profile version en `None`;
- `provider_fingerprint=None` sólo es válido cuando `status=UNAVAILABLE`; todos los demás estados, incluidos `OBSERVED` y `REVOKED`, exigen fingerprint no nulo;
- `REVOKED`, `DEGRADED` y `UNAVAILABLE` exigen `failure_code`;
- `provider_reference` es una referencia normalizada y no incluye secretos.

El registro ingiere observaciones sin elevarlas a `QUALIFIED`. El estado actual cambia reemplazando el contrato completo bajo optimistic concurrency.

### CapabilityRegistry

`CapabilityObservationIngestor` conserva la autoridad para interpretar el snapshot, combinar hechos técnicos con el estado suministrado y producir candidatos `CapabilityRecord` canónicos. `CapabilityRegistry` recibe esos candidatos; no consume snapshots crudos, no reinterpreta evidence y no modifica al ingestor. El registry aporta lookup durable, protección defensiva de estados, validación de revision, selección `add`/`put` y una única frontera transaccional mediante `OperationalUnitOfWork`.

La API exacta es:

```python
class CapabilityRegistry:
    def __init__(
        self,
        uow_factory: Callable[[], OperationalUnitOfWork],
        system_identity_id: UUID,
        clock: Callable[[], datetime],
        uuid_factory: Callable[[], UUID],
    ) -> None: ...

    def ingest(
        self,
        observations: tuple[CapabilityRecord, ...],
    ) -> tuple[CapabilityRecord, ...]: ...

    def get_current(
        self,
        key: CapabilityKey,
    ) -> CapabilityRecord | None: ...

    def list_current(
        self,
        worker_id: UUID,
    ) -> tuple[CapabilityRecord, ...]: ...

    def revoke(
        self,
        key: CapabilityKey,
        *,
        correlation_id: UUID,
        causation_id: UUID | None = None,
    ) -> CapabilityRecord: ...

    def clear_revocation(
        self,
        key: CapabilityKey,
        *,
        correlation_id: UUID,
        causation_id: UUID | None = None,
    ) -> CapabilityRecord: ...
```

No hay identidad global oculta, lecturas directas de reloj, generación directa de UUID ni acceso a repositorios fuera de la UoW. `InvalidCapabilityTransition(RuntimeError)` e `InvalidCapabilityCandidate(RuntimeError)` pertenecen al módulo de servicio `capability_registry.py`; no heredan de `OperationalPersistenceError` y exponen mensajes estables controlados por el proyecto.

`ingest()` ordena candidatos por `worker_id.bytes`, `capability_id`, `provider_reference` y usa una sola UoW. Para una clave ausente acepta exclusivamente candidatos `OBSERVED`, `DEGRADED` o `UNAVAILABLE` con `revision == 1` y los persiste sin coerción mediante `add()`. Un candidato nuevo `QUALIFIED`, `QUALIFICATION_PENDING` o `REVOKED` es inválido. Para una clave durable `REVOKED` o `QUALIFICATION_PENDING`, preserva completo el record durable sin `put` ni incremento de revision.

Para los demás records, la igualdad canónica compara todos los campos salvo `revision`. Contenido igual exige `candidate.revision == current.revision` y es no-op; una revision distinta produce `InvalidCapabilityCandidate("unchanged capability candidate revision does not match durable revision")`. Contenido cambiado exige `candidate.revision == current.revision + 1`; en otro caso produce `InvalidCapabilityCandidate("changed capability candidate revision does not follow durable revision")`. Una clave nueva con revision distinta de 1 produce `InvalidCapabilityCandidate("new capability candidate requires revision 1")`. Un candidato cambiado válido se escribe con `put(candidate, expected_revision=current.revision)`; el repositorio conserva la autoridad durable sobre CAS y el incremento exacto de revision.

Una llamada con mutaciones hace exactamente un commit después del batch completo. Un batch enteramente no-op puede salir sin commit. Ningún error permite commit parcial ni retry automático. `OptimisticConcurrencyError` se propaga y los errores persistentes conservan su forma sanitizada. `get_current()` y `list_current()` no mutan ni hacen commit; la lista se ordena por `capability_id`, `provider_reference`.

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

`CapabilityFailureCode` mantiene la taxonomía del registry separada de los probes y contiene `OBSERVATION_INCOMPLETE`, `OBSERVATION_UNAVAILABLE`, `QUALIFICATION_FAILED`, `QUALIFICATION_DEGRADED` y `ELIGIBILITY_REVOKED`. El assessment conserva los `ProbeResult` que explican el detalle técnico; no copia arbitrariamente un código de probe al estado actual.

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

`RequirementLevel` contiene `REQUIRED` y `OPTIONAL`. No se repite un capability ID. El perfil inicial es `worker.windows.local`, con versión `1`; el nombre expresa el alcance operacional y no queda ligado al hardware X13.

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

La requalification automática nunca cambia `REVOKED`. `revoke()` permite la transición administrativa desde `OBSERVED`, `QUALIFICATION_PENDING`, `QUALIFIED`, `DEGRADED` o `UNAVAILABLE` hacia `REVOKED`. El caso `UNAVAILABLE` sólo puede revocarse cuando `provider_fingerprint is not None`; si es `None`, falla antes de `put`, audit o commit con `InvalidCapabilityTransition("revoke requires a capability with a provider fingerprint")`. No se sintetiza ni se infiere un fingerprint. Repetir `revoke()` sobre `REVOKED` es éxito idempotente sin escritura, audit ni commit.

Una revocación real preserva la clave, provider reference y fingerprint, Worker fingerprint, `observed_at`, evidence y provenance. Establece `status=REVOKED`, `failure_code=ELIGIBILITY_REVOKED`, y limpia `qualified_at`, `valid_until`, `qualification_profile_version` y `dependency_fingerprint`. No fabrica una nueva observación: `observed_at` no cambia. El historial de qualification permanece en assessments y runs append-only.

`clear_revocation()` es una operación explícita y auditada que sólo permite:

```text
REVOKED -> OBSERVED
```

Para cualquier otro estado falla antes de `put`, audit o commit con `InvalidCapabilityTransition("clear_revocation requires REVOKED capability")`. El record resultante preserva los hechos técnicos de la revocación, mantiene `observed_at`, establece `status=OBSERVED` y `failure_code=None`, y mantiene en `None` `qualified_at`, `valid_until`, `qualification_profile_version` y `dependency_fingerprint`. Todo `REVOKED` creado por el registry tiene fingerprint no nulo, por lo que el `OBSERVED` resultante satisface el contrato existente.

La revocación inicial usa `capability.revoked` / `CAPABILITY_REVOKED`; la limpieza usa `capability.revocation.cleared` / `CAPABILITY_REVOCATION_CLEARED`. Ambos audit records llevan `capability_id`, dejan `report_id`, `decision_id` y `transition_id` en `None`, usan `evidence_reference=None` y comparten la misma UoW que el cambio de capability. El orden es `require_for_update`, validación, `put(expected_revision=current.revision)`, `audit.append(record)`, commit. Una falla de audit o commit revierte ambos efectos; no existe retry automático.

Los métodos reciben `correlation_id` obligatorio y `causation_id` opcional. El audit conserva `OperationalAuditRecord.causation_id: UUID`: si el caller omite causation se usa exactamente `correlation_id`; nunca se construye un audit con causation nula. Cada transición real consume una sola lectura de `clock()` y un `audit_id` de `uuid_factory()`. La provenance exacta es `(ProvenanceEntry(key="source", value="orchestrator.capability_registry.revoke"),)` para revoke y `(ProvenanceEntry(key="source", value="orchestrator.capability_registry.clear_revocation"),)` para clear. El Capability Registry conserva la autoridad del estado; el audit record sólo registra el hecho.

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

Qualification demuestra que una capability funciona bajo probes aprobados, reproducibles y no destructivos. El engine selecciona un `QualificationProfile`, obtiene un claim, ejecuta probes a través del runner, aplica una policy determinista y persiste run, results, assessment y record actual mediante UoWs breves con ownership verificado.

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
  revision: int
```

`QualificationRunStatus` contiene `CLAIMED`, `RUNNING`, `COMPLETED`, `FAILED` y `ABANDONED`. `CLAIMED` y `RUNNING` no tienen `completed_at`; los estados terminales sí. V0.1-C conserva `RUNNING` en el contrato, pero Task 22 no lo produce: el lease `CLAIMED` representa la propiedad durante la ejecución externa. El ciclo durable implementado es `CLAIMED -> COMPLETED` para resultados normales, `CLAIMED -> FAILED` para una excepción interna de ejecución y `CLAIMED -> ABANDONED` exclusivamente cuando un `claim()` posterior reemplaza atómicamente un claim vencido. `fail()` también acepta un run `RUNNING` durable por compatibilidad del contrato, aunque Task 22 no crea esa transición. `revision >= 1`; cada mutación válida avanza `revision` exactamente en uno bajo control transaccional del repositorio. `claim()` crea o reemplaza el run, `require(run_id)` ofrece la lectura inicial no bloqueante, `require_owned_live_run_for_update(..., now)` valida propiedad y vigencia bajo row lock, y `complete(...)` o `fail(...)` terminalizan en esa misma transacción. No existe una operación general de cambio de estado, renovación, heartbeat, reclaim ni abandono explícito. Un run terminal no vuelve a estado activo.

La extensión estrecha del repositorio es:

```python
def require(self, run_id: UUID) -> QualificationRun: ...

def fail(
    self,
    run: QualificationRun,
    completed_at: datetime,
) -> QualificationRun: ...
```

`require()` no bloquea ni muta. `fail()` sólo se usa después de que la misma UoW obtuvo el run exacto owned/live con row lock; acepta `CLAIMED` o `RUNNING`, fija `FAILED` y el `completed_at` recibido, conserva identidad/profile/lease y no hace commit ni retry.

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
  optional_failure_effect: OptionalFailureEffect

ProbeDefinition
  probe_id: str
  capability_id: str
  probe_type: ProbeType
  safety_class: ProbeSafetyClass
  command_id: str | None
  timeout_seconds: int
  max_output_bytes: int
  working_directory_policy: str
  environment_policy: str
```

`ttl_seconds > 0`; required y optional no se solapan ni contienen duplicados. `OptionalFailureEffect` contiene `IGNORE` y `DEGRADE`. `ProbeDefinition` es declarativa: no contiene funciones, comandos libres ni objetos ejecutables. `command_id` referencia una entrada allowlisted del adaptador.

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

### ProfileCatalog inicial

Task 15 expone exactamente `ProfileCatalog`, `ProfileCatalogLookupError`, `InvalidProfileCatalog` y `create_initial_profile_catalog()`. No existe un singleton público `INITIAL_PROFILE_CATALOG` y `ProfileCatalog()` no crea silenciosamente el catálogo inicial. Cada llamada a `create_initial_profile_catalog()` construye y valida una instancia nueva, estructuralmente equivalente a las demás.

`ProfileCatalog` es un `dataclass(frozen=True, slots=True)` con colecciones públicas `operational_profiles`, `qualification_profiles` y `probes`, todas tuples. Puede mantener índices privados de sólo lectura, pero no expone `dict` o `list`, no conserva un backing mutable externo y no ofrece setters ni APIs `register`, `add`, `update`, `remove`, `replace` o `clear`. Sólo contiene contratos declarativos: nunca callables ejecutables, implementaciones de probes, comandos dinámicos, decisiones del engine ni comportamiento del runner.

La superficie de lookup es exacta y no admite fallback, latest, fuzzy matching ni normalización silenciosa:

```python
def operational(self, profile_id: str, version: str) -> OperationalProfile: ...
def qualification(self, capability_id: str, version: str) -> QualificationProfile: ...
def probe(self, probe_id: str) -> ProbeDefinition: ...
```

Un lookup ausente lanza `ProfileCatalogLookupError(LookupError)` con uno de estos mensajes exactos, sin enumerar el contenido del catálogo ni exponer comandos, paths, environment o secretos:

- `unknown operational profile: <profile_id>@<version>`;
- `unknown qualification profile: <capability_id>@<version>`;
- `unknown probe: <probe_id>`.

La construcción valida el grafo completo y lanza `InvalidProfileCatalog(ValueError)` con mensajes exactos:

- `duplicate probe: <probe_id>`;
- `duplicate qualification profile: <capability_id>@<version>`;
- `duplicate operational profile: <profile_id>@<version>`;
- `unknown probe reference: <probe_id>`;
- `unknown dependency capability: <capability_id>`;
- `unknown qualification requirement: <capability_id>@<version>`;
- `probe capability mismatch: <probe_id>: expected <expected>, got <actual>`;
- `duplicate probe reference: <probe_id>`;
- `duplicate operational requirement: <capability_id>`.

La validación exige unicidad de `probe_id`, `(capability_id, profile_version)` y `(profile_id, profile_version)`; verifica que cada probe required/optional exista y pertenezca a la capability del `QualificationProfile`; rechaza una referencia repetida o presente en ambos conjuntos; exige que cada dependencia tenga al menos un qualification profile; y resuelve cada requirement operacional a exactamente un qualification profile. Una capability no puede repetirse entre requirements required y optional.

El único `OperationalProfile` inicial es `worker.windows.local@1`. Sus cinco requirements required son `runtime.python`, `vcs.git`, `shell.powershell`, `storage.local` y `os.windows`; sus cuatro requirements optional son `runtime.node`, `runtime.npm`, `editor.vscode` y `container.docker`. Todos referencian qualification profile version `"1"`.

### Profiles y policy values iniciales

No existe un TTL global de qualification. Cada `QualificationProfile` fija su propio `ttl_seconds`:

| Capability | TTL (seconds) | Required probes | Optional probes | Dependencies | OptionalFailureEffect |
|---|---:|---|---|---|---|
| `runtime.python` | 86400 | `runtime.python.presence`, `runtime.python.version`, `runtime.python.runtime_smoke` | ninguno | ninguna | `DEGRADE` sin uso inicial |
| `vcs.git` | 86400 | `vcs.git.presence`, `vcs.git.version` | ninguno | ninguna | `DEGRADE` sin uso inicial |
| `shell.powershell` | 86400 | `shell.powershell.presence`, `shell.powershell.version` | ninguno | ninguna | `DEGRADE` sin uso inicial |
| `storage.local` | 300 | `storage.local.resource_check`, `storage.local.self_cleaning_write` | ninguno | ninguna | `DEGRADE` sin uso inicial |
| `os.windows` | 86400 | `os.windows.local_observation` | ninguno | ninguna | `DEGRADE` sin uso inicial |
| `runtime.node` | 3600 | `runtime.node.presence`, `runtime.node.version` | ninguno | ninguna | `DEGRADE` sin uso inicial |
| `runtime.npm` | 3600 | `runtime.npm.presence`, `runtime.npm.version` | ninguno | `runtime.node` | `DEGRADE` sin uso inicial |
| `editor.vscode` | 3600 | `editor.vscode.presence`, `editor.vscode.version` | ninguno | ninguna | `DEGRADE` sin uso inicial |
| `container.docker` | 3600 | `container.docker.presence`, `container.docker.cli_version` | ninguno | ninguna | `DEGRADE` sin uso inicial |

Los nueve profiles iniciales usan `optional_failure_effect=DEGRADE`, `optional_probe_ids=()` y `provider_constraints=()`. `IGNORE` permanece en el enum sólo para perfiles futuros. `runtime.npm` declara exactamente `dependency_requirements=("runtime.node",)`; todos los demás declaran `()`. Esa string sólo identifica la capability: el `QualificationEngine` verifica que esté `QUALIFIED`, fresh y en el mismo Worker, sin DSL dentro del catálogo.

El único threshold inicial pertenece a `storage.local@1` y es `ThresholdEntry(key="storage.local.minimum_free_bytes", value=104857600)`. Todos los demás profiles usan `operational_thresholds=()`.

La matriz inicial contiene exactamente estos dieciocho probes. Los valores de policy son literales cerrados porque los campos committed son `str`: `NO_WORKDIR`, `EPHEMERAL_TEMP`, `SANITIZED_MINIMAL` y `NOT_APPLICABLE`. Todo probe que usa runner declara `command_id == probe_id`; los probes internos usan `None`. Todos tienen `timeout_seconds=5` y `max_output_bytes=4096`.

| Probe ID | Capability | ProbeType | ProbeSafetyClass | command_id | working directory | environment |
|---|---|---|---|---|---|---|
| `runtime.python.presence` | `runtime.python` | `PRESENCE` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `runtime.python.version` | `runtime.python` | `VERSION` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `runtime.python.runtime_smoke` | `runtime.python` | `READ_ONLY_OPERATION` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `vcs.git.presence` | `vcs.git` | `PRESENCE` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `vcs.git.version` | `vcs.git` | `VERSION` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `shell.powershell.presence` | `shell.powershell` | `PRESENCE` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `shell.powershell.version` | `shell.powershell` | `VERSION` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `storage.local.resource_check` | `storage.local` | `RESOURCE_CHECK` | `SAFE_READ_ONLY` | `None` | `NOT_APPLICABLE` | `NOT_APPLICABLE` |
| `storage.local.self_cleaning_write` | `storage.local` | `EPHEMERAL_SELF_CLEANING_PROBE` | `SANDBOXED_LOCAL_MUTATION` | mismo probe ID | `EPHEMERAL_TEMP` | `SANITIZED_MINIMAL` |
| `os.windows.local_observation` | `os.windows` | `READ_ONLY_OPERATION` | `LOCAL_OBSERVATION` | `None` | `NOT_APPLICABLE` | `NOT_APPLICABLE` |
| `runtime.node.presence` | `runtime.node` | `PRESENCE` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `runtime.node.version` | `runtime.node` | `VERSION` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `runtime.npm.presence` | `runtime.npm` | `PRESENCE` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `runtime.npm.version` | `runtime.npm` | `VERSION` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `editor.vscode.presence` | `editor.vscode` | `PRESENCE` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `editor.vscode.version` | `editor.vscode` | `VERSION` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `container.docker.presence` | `container.docker` | `PRESENCE` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `container.docker.cli_version` | `container.docker` | `VERSION` | `SAFE_READ_ONLY` | mismo probe ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |

`runtime.python.runtime_smoke` es fijo, predefinido y allowlisted; sólo prueba ejecución local no destructiva del intérprete y nunca acepta código o comandos generados dinámicamente. `os.windows.local_observation` puede usar observación o API aprobada sin subprocess. `container.docker.cli_version` comprueba únicamente el CLI con semántica equivalente a `docker --version`: no requiere daemon, conexión a Docker Engine, Docker Desktop activo ni Docker como requisito global de READY.

`ProfileCatalog` posee definiciones declarativas, IDs de dependencias, thresholds y constraints. `QualificationEngine` posee evaluación de dependencia qualified/fresh/same-Worker, sequencing y decisiones. `SafeProbeRunner` posee la allowlist y ejecución read-only con `shell=False`, timeout y output bounding; el adapter de Task 18 posee exclusivamente la mutación efímera y su cleanup. El catálogo nunca ejecuta probes.

Los límites iniciales viven en profiles/policies, no en engines ni runners:

- lease de qualification: 120 seconds;
- lease de readiness: 120 seconds;
- timeout estándar de command probes: 5 seconds;
- captura cruda máxima de `SafeProbeRunner`: 4096 bytes antes de decoding;
- `diagnostic_excerpt`: máximo 512 characters después de safe decoding y redaction;
- `storage.local.minimum_free_bytes`: 104857600 bytes, exactamente 100 MiB.

### SafeProbeRunner

Task 17 separa el handle de provider, la frontera concreta de subprocess y la construcción de resultados. No descubre providers, no reconstruye paths desde `provider_reference`, no evalúa qualification y no ejecuta probes internos, de recursos o de mutación. Un `command_id` identifica una acción para su executor propietario; no concede por sí solo propiedad a `SafeProbeRunner`.

`src/orchestrator/operational/contracts/providers.py` expone exactamente `ProviderKind` y `ProviderHandle`:

```python
class ProviderKind(StrEnum):
    EXECUTABLE = "executable"
    CMD_WRAPPER = "cmd_wrapper"


@dataclass(frozen=True, slots=True)
class ProviderHandle:
    worker_id: UUID
    provider_reference: str
    executable_path: Path
    provider_kind: ProviderKind
```

`ProviderHandle` exige `type(worker_id) is UUID`, `type(provider_reference) is str`, referencia no vacía, `isinstance(executable_path, Path)`, path absoluto sin un componente literal `..`, y `type(provider_kind) is ProviderKind`. Los mensajes exactos son `provider worker_id must be UUID`, `provider_reference must be str`, `provider_reference must be non-empty`, `provider executable_path must be Path`, `provider executable_path must be absolute`, `provider executable_path must not contain parent traversal` y `provider_kind must be ProviderKind`. Su construcción no recorta referencias, normaliza paths, resuelve symlinks ni consulta el filesystem.

La extensión se compara case-insensitively. `EXECUTABLE` acepta cualquier suffix salvo `.cmd` y `.bat`; `CMD_WRAPPER` acepta sólo `.cmd`. Toda combinación incoherente falla antes de clock, UUID o ejecución con `ProbeConfigurationError("provider kind does not match executable extension")`. Los wrappers `.bat` quedan fuera de V0.1-C.

`src/orchestrator/infrastructure/operational/probes.py` expone exactamente `SubprocessExecutor`, `SubprocessResult`, `BoundedSubprocessExecutor`, `ProbeOutputLimitExceeded`, `ProbeExecutionError` y `SafeProbeRunner`. Su API de runner es:

```python
class SafeProbeRunner:
    def __init__(
        self,
        executor: SubprocessExecutor,
        clock: Callable[[], datetime],
        uuid_factory: Callable[[], UUID],
    ) -> None: ...

    def run(
        self,
        definition: ProbeDefinition,
        provider: ProviderHandle,
        environment: tuple[EnvironmentEntry, ...],
    ) -> ProbeResult: ...
```

Las tres dependencias carecen de default. Cada instancia crea exactamente un `threading.Lock`, no un `RLock`; el lock no se inyecta y no existen registries dinámicos de comandos o parsers. Dos runners pueden ejecutar concurrentemente, pero cada runner serializa desde la validación estructural hasta el resultado completo o la salida por excepción.

El runner posee una allowlist privada, estática e inmutable con la forma completa de los quince probes siguientes. Todos fijan `timeout_seconds=5`, `max_output_bytes=4096`, `working_directory_policy="NO_WORKDIR"` y `environment_policy="SANITIZED_MINIMAL"`:

| Probe ID | capability_id | ProbeType | ProbeSafetyClass |
|---|---|---|---|
| `runtime.python.presence` | `runtime.python` | `PRESENCE` | `SAFE_READ_ONLY` |
| `runtime.python.version` | `runtime.python` | `VERSION` | `SAFE_READ_ONLY` |
| `runtime.python.runtime_smoke` | `runtime.python` | `READ_ONLY_OPERATION` | `SAFE_READ_ONLY` |
| `vcs.git.presence` | `vcs.git` | `PRESENCE` | `SAFE_READ_ONLY` |
| `vcs.git.version` | `vcs.git` | `VERSION` | `SAFE_READ_ONLY` |
| `shell.powershell.presence` | `shell.powershell` | `PRESENCE` | `SAFE_READ_ONLY` |
| `shell.powershell.version` | `shell.powershell` | `VERSION` | `SAFE_READ_ONLY` |
| `runtime.node.presence` | `runtime.node` | `PRESENCE` | `SAFE_READ_ONLY` |
| `runtime.node.version` | `runtime.node` | `VERSION` | `SAFE_READ_ONLY` |
| `runtime.npm.presence` | `runtime.npm` | `PRESENCE` | `SAFE_READ_ONLY` |
| `runtime.npm.version` | `runtime.npm` | `VERSION` | `SAFE_READ_ONLY` |
| `editor.vscode.presence` | `editor.vscode` | `PRESENCE` | `SAFE_READ_ONLY` |
| `editor.vscode.version` | `editor.vscode` | `VERSION` | `SAFE_READ_ONLY` |
| `container.docker.presence` | `container.docker` | `PRESENCE` | `SAFE_READ_ONLY` |
| `container.docker.cli_version` | `container.docker` | `VERSION` | `SAFE_READ_ONLY` |

En cada entrada `command_id == probe_id`. Antes de clock, UUID o executor, el runner exige igualdad exacta de los nueve campos de `ProbeDefinition`. La precedencia es: container de environment exactamente `tuple`; cada elemento exactamente `EnvironmentEntry`; ownership; `command_id` presente; ID conocido; igualdad `command_id/probe_id`; forma completa allowlisted; coherencia del provider; compatibilidad CMD; y, sólo para subprocess, environment seguro. Los mensajes son `probe environment must be tuple`, `probe environment entry must be EnvironmentEntry`, `probe is not owned by safe probe runner: <probe_id>`, `safe probe runner command_id is required: <probe_id>`, `unknown safe probe command_id: <command_id>`, `safe probe command_id mismatch: <probe_id>`, `safe probe definition mismatch: <probe_id>` y `safe probe command does not support CMD provider: <probe_id>`.

Presence y version sobre un `.cmd` válido no consumen un environment de subprocess: validan sólo la forma estructural del tuple. Un probe con subprocess exige nombres contenidos en `WINDOWS_PROBE_ENVIRONMENT`, escritura canónica, unicidad case-insensitive y orden de esa allowlist. Falla con `probe environment variable not allowed: <CANONICAL_NAME>`, `probe environment variable name is not canonical: <ORIGINAL_NAME>`, `duplicate probe environment variable: <CANONICAL_NAME>` o `probe environment variables are not in canonical order`. Sólo después crea un `dict[str, str]` fresco; nunca lo mezcla con `os.environ`, lo cachea o lo expone.

Presence devuelve `PASS`, `failure_code=None`, `normalized_value=provider_reference`, sin digest ni subprocess, para `EXECUTABLE` y `CMD_WRAPPER`. Un `CMD_WRAPPER` válido devuelve `UNSUPPORTED/VERSION_UNAVAILABLE` para version, con diagnóstico fijo `provider wrapper version cannot be queried safely`; nunca usa `cmd.exe /c`, `COMSPEC` o `shell=True`. Un CMD para Python smoke falla por configuración antes de clocks.

Los únicos argv ejecutables son:

| Probe | argv después del path absoluto del provider |
|---|---|
| Python version | `("--version",)` |
| Python smoke | `("-I", "-c", "import sys; print(sys.version_info.major); print('ORCHESTRATOR_PROBE_OK')")` |
| Git version | `("--version",)` |
| PowerShell version | `("-NoLogo", "-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.ToString()")` |
| Node version | `("--version",)` |
| npm version | `("--version",)` |
| VS Code version | `("--version",)` |
| Docker CLI version | `("--version",)` |

`SubprocessResult` es `@dataclass(frozen=True, slots=True)` con `returncode: int`, `stdout: bytes` y `stderr: bytes`; usa comprobaciones `type(...) is ...`, por lo que rechaza `bool`, `bytearray` y `memoryview` con mensajes exactos. El runner exige `type(result) is SubprocessResult`; un mock, proxy o subclass produce `ProbeExecutionError("subprocess executor returned invalid result")`.

`SubprocessExecutor.run` recibe sólo kwargs `argv`, `cwd`, `env`, `timeout_seconds` y `max_output_bytes`. `BoundedSubprocessExecutor` recibe `popen_factory=subprocess.Popen` y `monotonic=time.monotonic`; fija chunks de 4096 bytes, poll de 0.01 seconds y grace de terminación de 0.5 seconds. `timeout_seconds <= 0` y `max_output_bytes <= 0` producen respectivamente `ValueError("timeout_seconds must be greater than zero")` y `ValueError("max_output_bytes must be greater than zero")`. Lanza con sequence argv, `shell=False`, `stdin=DEVNULL`, pipes binarias, `cwd=None` y el mapping mínimo. Dos reader threads drenan stdout/stderr simultáneamente. El collector sincronizado nunca retiene más que el máximo combinado; exactamente `max_output_bytes` está permitido, el primer chunk que lo excedería se descarta y el payload transitorio queda acotado a `max_output_bytes + 8192` bytes, sin contar overhead de objetos.

Los readers capturan sólo `Exception` y señalizan al thread principal. El monitor usa `monotonic()`, deadline `start + timeout_seconds` y poll de 0.01 seconds. La precedencia en una misma iteración es output limit, reader failure, timeout y completion. En cualquiera de las tres primeras vías el executor hace `terminate`, `wait(timeout=0.5)`, `kill` si sigue vivo, `wait()` final, une ambos readers y cierra stdout/stderr. La completion normal también espera, une readers y cierra ambos pipes. Output limit levanta `ProbeOutputLimitExceeded("probe output limit exceeded")`; reader failure descarta todo output y levanta `ProbeExecutionError("subprocess output capture failed")`; timeout crea un `subprocess.TimeoutExpired(cmd="safe-probe", timeout=timeout_seconds, output=None, stderr=None)`. Fallos de cleanup preservan el error primario; sin error primario se convierten en `ProbeExecutionError("subprocess cleanup failed")`. Pipes ausentes producen `ProbeExecutionError("subprocess executor pipes unavailable")` después del cleanup exigido.

El runner clasifica por tipo, nunca por texto: `FileNotFoundError` → `ERROR/EXECUTABLE_NOT_FOUND`; `PermissionError` → `ERROR/PERMISSION_DENIED`; `TimeoutExpired` → `TIMEOUT/TIMEOUT`; `ProbeOutputLimitExceeded` → `ERROR/OUTPUT_LIMIT_EXCEEDED`; otras `Exception` → `ERROR/PROBE_EXECUTION_FAILED`; `ProbeExecutionError` se propaga. No captura `BaseException`. También vuelve a comprobar defensivamente el límite y, si el executor devuelve exceso, levanta `ProbeExecutionError("subprocess executor violated output limit contract")` sin truncar, parsear ni producir evidence.

El digest de output completo y acotado usa exactamente `b"stdout\0" + stdout + b"\0stderr\0" + stderr` y formato `sha256:<lowercase-hex>`. Sólo después se decodifica UTF-8 con `errors="replace"`. Un returncode distinto de cero, incluido uno negativo, se clasifica como `FAIL/PROBE_EXECUTION_FAILED` antes del parser y conserva digest. Los parsers usan líneas `splitlines()` recortadas individualmente:

- Python: exactamente una línea no vacía entre stdout seguido de stderr, regex `^Python ([0-9]+(?:\.[0-9]+){1,3}(?:[A-Za-z0-9.+-]*)?)$`.
- Git: stderr vacío y una línea stdout, regex `^git version ([0-9]+(?:\.[0-9A-Za-z-]+)+)$`.
- PowerShell: stderr vacío y una línea stdout, regex `^([0-9]+(?:\.[0-9]+){1,3})$`.
- Node: stderr vacío y una línea stdout, regex `^v([0-9]+(?:\.[0-9]+){1,3}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$`.
- npm: stderr vacío y una línea stdout, regex `^([0-9]+(?:\.[0-9]+){1,3}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$`.
- VS Code: stderr vacío, al menos una línea stdout y la primera con el regex de npm; las posteriores se ignoran.
- Docker: stderr vacío y una línea stdout, regex `^Docker version ([0-9]+(?:\.[0-9]+){1,3}(?:[-+][0-9A-Za-z.-]+)?),(?:\s+.*)?$`.
- Python smoke: stderr vacío y exactamente dos líneas stdout; la primera `^[0-9]+$` y la segunda `ORCHESTRATOR_PROBE_OK`.

Un parser inválido devuelve `FAIL/INVALID_OUTPUT`. El diagnostic de una falla con output completo usa stderr no vacío o, en su defecto, stdout; sustituye CR/LF/TAB, colapsa whitespace y toma 512 caracteres. Los resultados sin output usan mensajes fijos y nunca exception text, path, argv, env, cwd, traceback, credenciales o DSN. PASS no contiene diagnostic. El digest existe para PASS por subprocess, returncode no cero e INVALID_OUTPUT; es `None` para presence, CMD unsupported y excepciones de ejecución.

Tras toda validación, el orden es `started_at=clock()`, `probe_result_id=uuid_factory()`, resolución/ejecución/clasificación, `completed_at=clock()`, evidence y result. Todo resultado usa exactamente dos clocks y un UUID. Un clock regresivo levanta `ProbeExecutionError("probe clock moved backwards")`. Malformed result, límite defensivo o invariant failure posterior al executor no llaman el segundo clock ni construyen evidence.

Cada resultado crea exactamente un `EvidenceEntry` con `source="safe_probe_runner"`, `key=probe_id`, el mismo normalized value, digest/diagnostic según la matriz, `observed_at=completed_at` y provenance `(ProvenanceEntry(key="source", value="orchestrator.safe_probe_runner"),)`. El runner no retiene output, `SubprocessResult`, mapping mutable ni historial.

Task 17 rechaza `storage.local.self_cleaning_write`, `storage.local.resource_check` y `os.windows.local_observation` como no propios. Task 18 posee exclusivamente la mutación temporal, cwd efímero, verificación y cleanup de `storage.local.self_cleaning_write`. V0.1-C no afirma un límite de child processes impuesto por el sistema operativo.

### Minimal probe environment policy

Task 16 es propietaria de `src/orchestrator/operational/probe_environment.py`. Su superficie pública contiene exactamente `EnvironmentEntry`, `ProbeConfigurationError`, `MinimalProbeEnvironmentPolicy` y `WINDOWS_PROBE_ENVIRONMENT`; no expone conversores a mappings mutables.

`EnvironmentEntry` es un `dataclass(frozen=True, slots=True)` con los campos exactos `name: str` y `value: str`. Un `name` que no sea `str` produce `TypeError("environment entry name must be str")`; un `value` que no sea `str` produce `TypeError("environment entry value must be str")`; un nombre vacío produce `ValueError("environment entry name must be non-empty")`. Un valor vacío es válido y se conserva. El tipo no normaliza, recorta, valida contra la allowlist ni consulta el environment global.

`ProbeConfigurationError` deriva de `ValueError` y es el único error de configuración propio de esta policy. La allowlist Windows, que también fija la escritura y el orden canónicos, es exactamente:

```python
WINDOWS_PROBE_ENVIRONMENT: tuple[str, ...] = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "PATHEXT",
)
```

La API de construcción es exacta:

```python
class MinimalProbeEnvironmentPolicy:
    def build(
        self,
        host: Mapping[str, str],
        required_names: tuple[str, ...],
    ) -> tuple[EnvironmentEntry, ...]: ...
```

La única fuente de valores es el mapping `host` inyectado. `build()` nunca lee ni hereda `os.environ`, `os.getenv()`, `os.environ.copy()` o un equivalente global. Una petición vacía devuelve `()` sin copiar variables ni evaluar colisiones irrelevantes.

Cada nombre solicitado se canonicaliza únicamente mediante `name.upper()`: no se recorta, reemplaza ni fuzzy-matchea. Duplicados después de esa canonicalización se colapsan en una sola petición. Un nombre canonicalizado fuera de la allowlist falla con `ProbeConfigurationError("probe environment variable not allowed: <CANONICAL_NAME>")`.

Las claves de `host` se comparan mediante `host_key.upper()` sólo contra nombres allowlisted solicitados. Si ninguna coincide, falla con `ProbeConfigurationError("required probe environment variable missing: <CANONICAL_NAME>")`. Si más de una clave coincide, incluso con valores iguales, falla con `ProbeConfigurationError("ambiguous probe environment variable: <CANONICAL_NAME>")`. Colisiones de variables no solicitadas no afectan el resultado. Un valor `""` cuenta como presente y se preserva.

La salida contiene únicamente variables solicitadas, allowlisted y presentes sin ambigüedad. Los nombres se escriben con la forma canónica de `WINDOWS_PROBE_ENVIRONMENT` y la tuple sigue siempre el orden de esa allowlist, independientemente del orden de `required_names` o de iteración de `host`. La tuple y sus entradas son inmutables.

Task 16 termina en `tuple[EnvironmentEntry, ...]`. Task 17 convierte privadamente esa tuple en un `dict[str, str]` nuevo inmediatamente antes de cada invocación de subprocess; nunca lo mezcla con `os.environ`, no lo reutiliza entre invocaciones y no lo almacena en el catálogo ni en la policy.

Un provider `.CMD` presente que no pueda invocarse con el runner seguro produce `PASS` en presence y `UNSUPPORTED` en version. Un profile que admita qualification por presencia declara el probe de version como optional; un probe required nunca queda satisfecho por `UNSUPPORTED`.

### Mutaciones controladas

`storage.local` verifica el application data directory, accesibilidad, espacio libre mínimo de 104857600 bytes, create/read-back/delete de un archivo temporal generado por el probe y confirmación del cleanup. Sólo opera dentro del directorio propio de Orchestrator y nunca acepta un path arbitrario o documentos del usuario. El cleanup se intenta incluso tras fallo y su resultado queda en evidence.

#### Integridad transaccional PostgreSQL

El probe de integridad PostgreSQL usa exclusivamente la relación durable de infraestructura `orchestrator_healthcheck.integrity_sentinels`. Una nueva migración forward crea primero el schema `orchestrator_healthcheck` y después la tabla de dos columnas `sentinel_id UUID NOT NULL PRIMARY KEY` y `sentinel_value UUID NOT NULL`; su downgrade elimina primero la tabla y después el schema. No existen columnas, índices, constraints o relaciones adicionales. La migración es `0003_v01c_operational_healthcheck`, desciende de `0002_v01c_readiness_claim_locks` y no modifica revisiones committed anteriores.

La relación no representa una entidad de dominio y no tiene clase ORM mapeada. Se declara como una `Table` de SQLAlchemy Core con `schema="orchestrator_healthcheck"` dentro del `Base.metadata` canónico y participa en la verificación de drift de metadata/migraciones. Las diez tablas operacionales originales permanecen intactas; `readiness_claim_locks` y esta healthcheck son dos relaciones adicionales de infraestructura, de modo que el metadata canónico pasa a contener doce relaciones en total. El role que ejecuta la migración es propietario de la relación. La credencial de runtime necesita únicamente `USAGE` sobre el schema y `SELECT`/`INSERT` sobre la tabla; no requiere `UPDATE`, `DELETE`, `TRUNCATE`, `CREATE`, `DROP` ni `ALTER`. V0.1-C no inventa nombres de roles ni emite `GRANT` para identidades desconocidas.

La API es `PostgreSQLIntegrityProbe(connection_factory, clock, uuid_factory).run(*, worker_id, provider_reference) -> ProbeResult`. `connection_factory: Callable[[], Connection]`, `clock: Callable[[], datetime]` y `uuid_factory: Callable[[], UUID]` son obligatorios. No recibe DSN, password, `SecretReference`, `Session` ni timeout público. Cada invocación que devuelve un resultado consume exactamente dos clocks y dos UUID: `started_at`, `probe_result_id`, un `sentinel_value` independiente, el flujo de base de datos y `completed_at`. `sentinel_id` es exactamente `probe_result_id`. Si el reloj retrocede, el probe levanta `PostgreSQLIntegrityProbeError("postgresql integrity probe clock moved backwards")`. Ningún resultado, evidence, diagnóstico, log o excepción expone `sentinel_value`, y `probe_result_id` nunca se rotula públicamente como identificador de sentinel.

El flujo PASS abre una conexión primaria fresca, inicia una transacción explícita, aplica `SET LOCAL statement_timeout = 10000`, inserta ambos UUID en la única tabla autorizada, relee `sentinel_value` por `sentinel_id`, exige igualdad exacta, hace `rollback()` explícito y cierra la conexión. Nunca ejecuta `COMMIT`. Después abre una segunda conexión independiente, inicia otra transacción, vuelve a fijar el timeout local de 10000 ms, consulta existencia por `sentinel_id`, exige cero filas, hace rollback de esa lectura y cierra la conexión. La confirmación desde la misma conexión o estado transaccional que hizo el insert no es válida. Probes concurrentes se aíslan mediante `sentinel_id` distintos.

El SQL permitido se limita semánticamente al timeout local, un `INSERT` de las dos columnas, un `SELECT sentinel_value` por primary key y un `SELECT 1` por primary key, más `begin`, `rollback` y `close` de SQLAlchemy. Quedan prohibidos `COMMIT`, `UPDATE`, `DELETE`, `TRUNCATE`, DDL en runtime, `create_all`, Alembic automático y todo acceso a tablas de negocio u operacionales. Si el sentinel sobrevive, el probe no lo elimina para ocultar el fallo.

Siempre se intenta rollback cuando una transacción llegó a iniciarse y siempre se intenta cerrar cada recurso. Un fallo primario de write/read conserva su clasificación después de intentar rollback/close. Si falla el rollback primario, se intenta igualmente la confirmación independiente cuando sea técnicamente posible y el resultado permanece `ERROR/PROBE_EXECUTION_FAILED` con `postgresql integrity rollback failed`. Un fallo de close primario no impide intentar confirmación y termina como `ERROR/PROBE_EXECUTION_FAILED` con `postgresql integrity connection close failed`, salvo que ya exista un fallo primario de mayor prioridad. Un sentinel sobreviviente es `FAIL/INVALID_OUTPUT`; un fallo de rollback de confirmación es `ERROR/PROBE_EXECUTION_FAILED`, ambos con `postgresql integrity rollback confirmation failed`. Un fallo al cerrar la conexión de confirmación es `ERROR/PROBE_EXECUTION_FAILED` con `postgresql integrity connection close failed`. Ningún cleanup secundario reemplaza un fallo primario ya establecido.

La clasificación usa tipo/SQLSTATE, nunca texto de excepción. SQLSTATE `57014` produce `TIMEOUT/TIMEOUT` con `postgresql integrity probe timed out`; `42501` produce `ERROR/PERMISSION_DENIED` con `postgresql integrity permission denied`. Otros fallos de begin, write, read y confirmación producen `ERROR/PROBE_EXECUTION_FAILED` con, respectivamente, `postgresql integrity transaction could not start`, `postgresql integrity sentinel write failed`, `postgresql integrity sentinel read failed` o `postgresql integrity rollback confirmation failed`. Un fallo inesperado sanitizado usa `postgresql integrity probe failed`. Los mapeos de timeout y permiso prevalecen sobre el diagnóstico genérico de fase.

PASS usa `failure_code=None`, `normalized_value="postgresql-integrity-ok"` y ningún diagnóstico. Una lectura primaria con valor distinto usa `FAIL/INVALID_OUTPUT`, normalized value nulo y `postgresql integrity sentinel verification failed`. Cualquier otro resultado no-PASS usa normalized value nulo. `worker_id` y `provider_reference` se preservan exactamente desde `run()`.

Cada resultado contiene exactamente un `EvidenceEntry` con `source="postgresql_integrity_probe"`, `key="postgresql.integrity"`, el mismo normalized value y diagnóstico del resultado, `output_digest=None`, `observed_at=completed_at` y provenance exactamente `(ProvenanceEntry(key="source", value="orchestrator.postgresql_integrity_probe"),)`. No contiene SQL, DSN, credentials, IDs/valores de sentinel, respuesta cruda ni texto de excepción.

Task 19 es propietaria de la migración forward, la tabla Core y el probe. Task 31 verifica contra PostgreSQL real que la revisión está aplicada, los permisos son suficientes, la confirmación usa otra conexión, la concurrencia mantiene aislamiento y no quedan sentinels; Task 31 no crea la relación.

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
- `EXECUTABLE_NOT_FOUND` en el probe required de presence produce `UNAVAILABLE`;
- cualquier otro required `FAIL`, `UNSUPPORTED`, `TIMEOUT` o `ERROR` produce `DEGRADED`;
- un resultado no-PASS en probes optional produce `DEGRADED` cuando `optional_failure_effect=DEGRADE`; con `IGNORE`, preserva `QUALIFIED` y queda en evidence;
- un record `REVOKED` permanece `REVOKED` sin ejecutar probes.

`QualificationEngine` conserva el constructor cerrado en Task 21 `(uow_factory, catalog, utc_clock, run_id_factory)` y es dueño únicamente de `start(...)`. `start()` selecciona el profile, abre una UoW corta, adquiere el claim con lease fijo de 120 seconds y publica `QUALIFICATION_PENDING`. Cuando un `claim()` reemplaza un run vencido y el capability ya está `QUALIFICATION_PENDING`, conserva el record sin `put()`, sin volver por `OBSERVED` y sin incrementar su revisión solo por el reemplazo.

Task 22 introduce un servicio separado:

```python
class QualificationExecutor:
    def __init__(
        self,
        uow_factory: OperationalUnitOfWorkFactory,
        catalog: ProfileCatalog,
        dispatcher: QualificationProbeDispatcher,
        utc_clock: Callable[[], datetime],
        assessment_id_factory: Callable[[], UUID],
    ) -> None: ...

    def execute(self, run_id: UUID) -> CapabilityAssessment: ...
```

El executor no genera IDs de `ProbeResult`. Cada adapter concreto conserva esa responsabilidad. El flujo exacto separa tres ventanas:

1. una UoW inicial de lectura usa `qualifications.require(run_id)` sin row lock, resuelve el profile exacto desde la versión durable del run y lee el capability actual y los capabilities de dependencia del mismo worker;
2. después de cerrar esa UoW, evalúa dependencias y ejecuta los probes secuencialmente, sin mantener ninguna UoW operacional ni row lock;
3. una UoW final obtiene un único `final_now`, reacquire el run mediante `require_owned_live_run_for_update(run_id, final_now)`, bloquea el capability exacto, revalida identidad/profile, agrega results y assessment, completa el run, actualiza el capability bajo su revisión observada y hace un único commit.

El run permanece durablemente `CLAIMED` durante la ejecución externa. Los probes required siguen el orden declarado y el primer resultado distinto de `PASS` detiene los required posteriores. Los optional conservan su orden y semántica declarados. No hay ejecución paralela ni reordenamiento alfabético.

Las dependencias de `QualificationProfile.dependency_requirements` se evalúan antes de cualquier probe usando un solo `dependency_check_time`. Cada dependencia debe tener, para el mismo `worker_id`, el `capability_id` exacto, estado `QUALIFIED`, `valid_until` no nulo y `valid_until > dependency_check_time`. Si falta, está vencida o no está qualified, se ejecutan cero probes y se persisten cero `ProbeResult`: el run termina normalmente mediante `complete(...)`, mientras assessment y capability quedan `DEGRADED / QUALIFICATION_DEGRADED`, con `qualified_at`, `valid_until`, `qualification_profile_version` y `dependency_fingerprint` en `None`. Este precheck no fabrica un resultado ni persiste `ProbeFailureCode.DEPENDENCY_MISSING`.

`FAIL`, `UNSUPPORTED`, `TIMEOUT` y `ERROR` son resultados normales de probes y cierran el run con `complete(...)`, incluso cuando el assessment termina `DEGRADED` o `UNAVAILABLE`. Una excepción interna inesperada del executor o dispatcher, distinta de un error tipado de persistencia, concurrencia u ownership, abre una UoW final corta, reacquire el run owned/live, conserva los resultados reales ya completados, agrega un único assessment de fallo, aplica `fail(..., completed_at=failure_now)` y deja el capability `DEGRADED / QUALIFICATION_FAILED` con los campos de qualification actuales limpiados. No fabrica un resultado para el probe que lanzó. Si esa terminalización falla, el error se propaga sin una segunda recuperación.

Un run que perdió su claim o cuyo lease venció no puede persistir results, assessment, terminalización ni cambio de capability, y no se reintenta. Si PostgreSQL impide registrar un fallo interno, el claim queda expirable; un `claim()` posterior lo reemplaza atómicamente y marca el anterior `ABANDONED`. No existe `QualificationReconciler`, sweep periódico ni llamada `reconcile()` para qualification.

Las fronteras de ejecución son:

```python
class QualificationProbeDispatcher(Protocol):
    def run(
        self,
        *,
        run: QualificationRun,
        definition: ProbeDefinition,
    ) -> ProbeResult: ...


class ProbeExecutionContextProvider(Protocol):
    def require_provider(
        self,
        *,
        worker_id: UUID,
        provider_reference: str,
    ) -> ProviderHandle: ...

    def environment(
        self,
        *,
        worker_id: UUID,
        policy: str,
    ) -> tuple[EnvironmentEntry, ...]: ...
```

La frontera `QualificationProbeDispatcher` decide de forma fija entre owners aprobados. Los probes seguros de Task 17 pertenecen a `SafeProbeRunner`; `storage.local.resource_check` y `storage.local.self_cleaning_write` pertenecen respectivamente a `LocalStorageProbe.resource_check()` y `LocalStorageProbe.self_cleaning_write()`; `postgresql.integrity` pertenece a `PostgreSQLIntegrityProbe.run(*, worker_id, provider_reference)`. Un ID desconocido produce un error sanitizado sin fallback. No hay registro dinámico de callables ni selección por IA.

Para probes de `SafeProbeRunner`, `ProbeExecutionContextProvider` resuelve `ProviderHandle` mediante `(worker_id, provider_reference)` y entrega la tupla inmutable `EnvironmentEntry` para la policy declarada. `provider_reference` es solo identidad de lookup: nunca se decodifica como path ejecutable. `QualificationExecutor` no lee `os.environ`, y los probes internos reciben únicamente el contexto exigido por sus APIs ya cerradas.

### Requalification y lease

Triggers válidos:

- expiración TTL;
- cambio de versión o path del provider;
- cambio material del Worker fingerprint;
- cambio de dependencia;
- solicitud explícita;
- estado previo `DEGRADED`.

No se requalifica por cada request. El repositorio adquiere un claim por `(worker_id, capability_id, provider_reference)` usando row locking, `qualification_run_id` y `lease_expires_at=started_at+120 seconds`. `SqlQualificationRepository.claim()` bloquea primero con `SELECT ... FOR UPDATE` el `CapabilityRecordRow` padre identificado por los tres campos de `CapabilityKey`, incluso cuando todavía no existe ningún run activo; sólo después consulta el run activo y decide si inserta. El propio repositorio adquiere ese bloqueo: el caller no tiene que bloquear antes `CapabilityRepository`. Si falta el capability padre, `claim()` falla con `OperationalPersistenceError` sanitizado sin insertar un run. Un claim vigente impide un segundo run. Un claim vencido puede reemplazarse atómicamente; el run anterior queda registrado como `ABANDONED` y no puede publicar results ni assessments posteriores. Cada finalización vuelve a comprobar, dentro de la misma transacción que persiste el resultado, que el proceso conserva el mismo `qualification_run_id` y que el lease no expiró. V0.1-C no incorpora un subsistema de lease renewal.

## C4 — Integrated Operational Verification

### OperationalReadinessVerifier

El verifier lee estado, ejecuta checks aprobados, recoge evidence y construye/persiste un report. No transiciona a `READY`, qualifica capabilities, repara la base, ejecuta migraciones, eleva trust, autoriza ni hace self-heal.

```text
VERIFY != REPAIR
```

La ejecución concurrente se representa mediante:

```text
ReadinessEvaluationRecord
  readiness_run_id: UUID
  system_identity_id: UUID
  worker_id: UUID
  operational_profile_id: str
  operational_profile_version: str
  status: ReadinessEvaluationStatus
  started_at: datetime
  completed_at: datetime | None
  lease_expires_at: datetime
  report_id: UUID | None
  failure_code: ReadinessEvaluationFailureCode | None
  revision: int
```

`ReadinessEvaluationStatus` contiene `CLAIMED`, `RUNNING`, `COMPLETED`, `FAILED` y `ABANDONED`. `ReadinessEvaluationFailureCode` contiene `LEASE_EXPIRED`, `PERSISTENCE_FAILED` y `EVALUATION_FAILED`. Los estados activos no tienen `completed_at`, `report_id` ni failure code; `COMPLETED` exige los dos primeros y mantiene failure code en `None`; `FAILED` y `ABANDONED` exigen `completed_at` y failure code, y no publican un report. `revision >= 1`; cada mutación válida avanza `revision` exactamente en uno bajo el control transaccional del repositorio — claim atómico, verificación de propiedad y vigencia bajo row lock, y `complete(...)` en la misma transacción. Este repositorio tampoco expone `expected_revision`. Un estado terminal no vuelve a estado activo.

El claim de readiness usa un lease fijo de 120 seconds. La capa de orquestación selecciona `operational_profile_id` y `operational_profile_version` y entrega ambos explícitamente a `ReadinessRepository.claim(system_identity_id, worker_id, evaluation_id, operational_profile_id, operational_profile_version, started_at, lease_expires_at)`; el repositorio persiste los valores recibidos exactamente, sin derivarlos de reports, claims anteriores, catálogos ni defaults. Antes de buscar o insertar una evaluación, el propio repositorio asegura una fila en la tabla de coordinación PostgreSQL `readiness_claim_locks` mediante `INSERT ... ON CONFLICT DO NOTHING` para `(system_identity_id, worker_id)` y bloquea esa fila con `SELECT ... FOR UPDATE` dentro de la misma transacción. La tabla contiene sólo esas dos columnas UUID como primary key compuesta: no es entidad de dominio, lease ni autorización. El caller no adquiere el lock. Un claim vigente impide otro; uno vencido queda `ABANDONED` al reemplazarse. Antes de persistir un report, el proceso comprueba bajo lock que conserva el mismo `readiness_run_id` y que el lease sigue vigente. Un proceso reemplazado o expirado no publica resultados tardíos. V0.1-C no incorpora distributed locks ni un subsistema de lease renewal.

La conectividad PostgreSQL se comprueba antes de intentar adquirir el claim operacional. Si la base no está disponible, el verifier construye un `OperationalReadinessReport(NOT_READY)` transitorio. Evalúa los checks locales que no dependen de PostgreSQL; `database_connectivity`, `database_schema`, `persistence_integrity`, `required_capabilities` y `qualification_freshness` quedan `FAIL/DATABASE_UNREACHABLE`. Los checks optional dependientes de PostgreSQL quedan `WARNING/DATABASE_UNREACHABLE`.

El verifier publica `operational.readiness.unavailable` mediante EventBus y logging sanitizado, con source `orchestrator.runtime.readiness`, priority 100 y payload escalar exacto:

```text
report_id: str
worker_id: str
failure_code: "DATABASE_UNREACHABLE"
```

Después retorna sin invocar el Ready Gate. Ese report no se presenta como persistido ni puede autorizar una transición. Esta es la única excepción inevitable a la persistencia histórica: no se afirma que PostgreSQL guardó evidence mientras PostgreSQL estaba inaccesible. Si publicar el evento falla, el estado permanece `INITIALIZING`, se escribe un log sanitizado una sola vez y no se intenta otro evento terminal.

Con PostgreSQL disponible, la evaluación usa transacciones cortas:

1. una UoW adquiere y persiste un claim por `(system_identity_id, worker_id)` con `readiness_run_id` y `lease_expires_at`, y hace commit;
2. los checks se ejecutan fuera de esa transacción, usando transacciones propias de sólo lectura o rollback cuando corresponda;
3. una UoW final bloquea y verifica la propiedad y vigencia del claim, ejecuta `add_report(report)` para persistir el report junto con `report.evidence`, ejecuta `add_checks(report.report_id, report.checks)` para asociar explícitamente sus checks, marca la evaluación completa y hace commit.

`ReadinessRepository` no expone `add_evidence(...)`: la representación de evidence pertenece al `OperationalReadinessReport` y se persiste con `add_report(report)`. `add_checks(report_id, checks)` recibe el `report_id` explícitamente porque `ReadinessCheck` no lo contiene. El repositorio no conserva `_current_report_id`, `last_report_id`, `active_report` ni otro contexto implícito; el orden de llamadas no crea relaciones ocultas.

Sólo una evaluación vigente opera sobre ese par. Un lease vencido se reemplaza atómicamente, la evaluación anterior queda `ABANDONED` y sus resultados no pueden persistirse. El coordinador sólo invoca el Ready Gate después de confirmar que el `report_id` existe en `ReadinessRepository`.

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

`ReadinessCheckStatus` contiene `PASS`, `FAIL` y `WARNING`. `PASS` exige `failure_code=None`; `FAIL` y `WARNING` exigen un código. Un check `REQUIRED` sólo admite `PASS` o `FAIL`; un check `OPTIONAL` sólo admite `PASS` o `WARNING`. El campo se llama `requirement`, no severity.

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

Los once checks anteriores se evalúan siempre y tienen `requirement=REQUIRED`. Cada capability `OPTIONAL` del `OperationalProfile` añade un check determinista `optional_capability.<capability_id>` con `requirement=OPTIONAL`. No se aceptan otros check IDs dinámicos.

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
  optional_capability_check_prefix: str
  require_audit_subscriber: bool
```

`report_ttl_seconds > 0`. `ProfileReference` contiene `profile_id` y `profile_version`. El policy inicial fija `report_ttl_seconds=120`, exige los once check IDs fijados, usa el prefijo `optional_capability.`, acepta `HEALTHY` y `WARNING`, usa `EXACT_REVISION`, exige qualification fresh y no requiere subscriber de auditoría; por eso cero subscribers no bloquea por sí mismo. IDs, thresholds o profiles desconocidos fallan configuración sin defaults silenciosos.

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

`OperationalReadinessStatus` contiene `READY_ELIGIBLE`, `READY_WITH_WARNINGS` y `NOT_READY`. `valid_until > evaluation_completed_at >= evaluation_started_at`. Checks se ordenan por `check_id`; blockers y warnings contienen check IDs únicos ordenados. `blockers` equivale exactamente a los IDs de checks `REQUIRED/FAIL`, y `warnings` equivale exactamente a los IDs de checks `OPTIONAL/WARNING`.

La policy calcula:

- cualquier check `REQUIRED` distinto de `PASS` -> `NOT_READY` y su ID en blockers;
- todos los required en `PASS` y al menos un optional `WARNING` -> `READY_WITH_WARNINGS`;
- todos los required y optional en `PASS` -> `READY_ELIGIBLE`.

Un report es vigente sólo mientras `now < valid_until` y sus policy/profile versions coinciden con las activas. Consultarlo no lo modifica.

### Semántica de checks

- **identity:** exige System Identity existente, continuidad válida y snapshot consistente; nunca genera una identidad.
- **security:** exige `identity_integrity=True`, trust distinto de `REVOKED` y ausencia de fallo crítico de seguridad. Un trust level alto no es requisito.
- **worker_continuity:** exige exactamente un Worker coherente y valida worker ID, Worker identity ID, system identity ID y evidence de continuidad.
- **database_connectivity:** abre conexión real, inicia transacción, ejecuta lectura y cierra limpiamente. Un puerto TCP abierto no basta.
- **database_schema:** aplica `EXACT_REVISION`; nunca migra.
- **persistence_integrity:** verifica repositories/UoW mediante lectura o probe con rollback, sin business data permanente.
- **required_capabilities:** exige que cada capability `REQUIRED` tenga un record `QUALIFIED` para un provider válido; no agrega problemas optional.
- **qualification_freshness:** exige freshness efectiva de cada capability required.
- **worker_health:** `HEALTHY` y `WARNING` pasan; `DEGRADED` o `CRITICAL` bloquean. `RECOVERING` bloquea en V0.1-C porque aún no representa estabilidad operacional.
- **event_pipeline:** publica un evento de readiness seguro mediante `publish_tracked`; cero subscribers es entrega técnicamente válida según V0.1-B, pero la configuración puede exigir un subscriber de auditoría. Failure o entrega parcial bloquean.
- **configuration_integrity:** valida configuración completa, profile IDs/versions, DSN sanitizado, secret reference y allowlists.
- **optional_capability.<capability_id>:** pasa cuando la capability optional está qualified y fresh; cualquier ausencia, degradación, revocación o expiración produce `WARNING` sin blocker global.

Problemas de capabilities optional producen warnings y no blockers globales. Cualquier exception inesperada de un check required se convierte en `FAIL/CHECK_EXECUTION_FAILED`; en un check optional se convierte en `WARNING/CHECK_EXECUTION_FAILED`. No se persiste texto arbitrario de la excepción.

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

`ReadyGateOutcome` contiene `GRANTED` y `DENIED`. `GateDenialCode` contiene `REPORT_EXPIRED`, `REPORT_IDENTITY_MISMATCH`, `REPORT_WORKER_MISMATCH`, `POLICY_VERSION_MISMATCH`, `REPORT_NOT_READY` e `INVALID_RUNTIME_STATE`. Cuando concurren varios motivos se ordenan exactamente en ese orden declarado.

`ReadyTransitionStatus` contiene `PENDING`, `APPLIED`, `FAILED` y `ABANDONED`. `ReadyTransitionFailureCode` contiene `GRANTED_EVENT_PUBLICATION_FAILED`, `STATE_TRANSITION_FAILED` y `PENDING_FROM_PREVIOUS_BOOT`.

Una decisión `GRANTED` tiene `reason_codes=()`. Una decisión `DENIED` exige al menos un reason code, ordenado y sin duplicados. `evidence_reference` usa `sha256:<64 lowercase hex>` y referencia el report persistido sin duplicar su evidence. `INVALID_RUNTIME_STATE` queda reservado en la taxonomía para auditoría externa; el método público del gate trata ese caso como misuse de API y lanza `RuntimeError` antes de crear una decisión o cualquier otro efecto.

Un transition record sólo representa `INITIALIZING -> READY`, comienza `PENDING` y usa optimistic concurrency. La fila versionada permite únicamente `PENDING -> APPLIED | FAILED | ABANDONED`; los estados terminales no vuelven a cambiar. Cada actualización incrementa `revision`, actualiza `updated_at` y fija el failure code exigido por `FAILED` o `ABANDONED`. La decisión asociada permanece append-only.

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
  primary_reason_code: str | None
  reason_code_count: int

runtime.ready
  decision_id: str
  transition_id: str
  worker_id: str
  operational_profile_id: str
```

En `GRANTED`, `primary_reason_code=None` y `reason_code_count=0`. En `DENIED`, el primary reason es el primer elemento del orden canónico de `reason_codes` y el count conserva su cantidad total. Así el evento mantiene payload escalar sin perder la multiplicidad presente en la decisión persistida.

No incluyen evidence completa, snapshots, exceptions, DSN ni secretos. Cero subscribers es publicación exitosa conforme al EventBus actual. Entrega parcial es fallo. Después de validar la precondición, la decisión y la creación inicial del transition record comparten una lectura UTC del clock; cada evento y cada actualización posterior obtiene su propia lectura UTC. Ningún ID ni timestamp se consume antes de la precondición.

### Flujo DENIED

El orden exacto es:

1. validar precondición `INITIALIZING`;
2. leer y validar el timestamp de decisión, y evaluar el report;
3. en una UoW persistir `ReadyGateDecision(DENIED)` y commit;
4. publicar `ready_gate.evaluated`;
5. publicar `ready_gate.denied`;
6. mantener `INITIALIZING`.

El gate no decide `DEGRADED`, `LOCKED` ni `FAILED`. Un fallo de persistencia impide publicar eventos y se propaga. Ante un fallo de publicación se intenta exactamente una nueva UoW para registrar el incidente de flujo DENIED `event_type=ready_gate.denied.publication_failed` con `code=GATE_DENIED_EVENT_PUBLICATION_FAILED`, `transition_id` obligatoriamente en `None` y `causation_id` igual al `event_id` del intento de publicación fallido (C6), y luego se propaga `ReadyGateEventPublicationError`, que conserva `decision_id`, el reporte parcial de entrega y `incident_persisted: bool`; no contiene el texto de la excepción original. El incidente no cambia ni invalida la `ReadyGateDecision(DENIED)` durable y no crea ni referencia ningún `ReadyTransitionRecord`: en el flujo DENIED no existe transition row que reconciliar. Si la UoW del incidente también falla, no hay otro retry y el estado no cambia.

### Flujo GRANTED

El orden exacto es:

1. validar precondición `INITIALIZING`;
2. leer y validar el timestamp de decisión, y evaluar el report existente;
3. en una misma UoW persistir `ReadyGateDecision(GRANTED)` y `ReadyTransitionRecord(PENDING)`, y commit;
4. publicar `ready_gate.evaluated`;
5. publicar `ready_gate.granted`;
6. si ambas publicaciones fueron correctas, llamar `foundation_runtime.transition_to(READY)`;
7. en una UoW actualizar el transition record a `APPLIED`;
8. publicar `runtime.ready`.

Si falla la publicación de un evento del flujo GRANTED antes de solicitar `READY` (el caso canónico es `ready_gate.granted`; también `ready_gate.evaluated` cuando ese intento es el que falla), no se solicita `READY`; el transition record cambia a `FAILED/GRANTED_EVENT_PUBLICATION_FAILED`, el runtime permanece `INITIALIZING` y se persiste un incidente de flujo GRANTED con `event_type=ready_gate.granted.publication_failed` y `code=GATE_GRANTED_EVENT_PUBLICATION_FAILED` (C6), con `transition_id` obligatorio y `causation_id` igual al `event_id` del intento de publicación fallido. Si la transición falla, el record cambia a `FAILED/STATE_TRANSITION_FAILED` y se propaga.

Una vez aplicado `READY`, no se revierte por un fallo posterior.

Si la persistencia durable del paso `PENDING -> APPLIED` falla, `transition_to(READY)` ya tuvo éxito y el runtime permanece `READY`: no se revierte, no se solicita otra transición y no se marca el record como `FAILED` sólo porque la persistencia de `APPLIED` no se confirmó. La fila durable puede permanecer `PENDING` sin failure code, y se intenta persistir el incidente `event_type=ready_transition.applied_persistence_failed` con `code=TRANSITION_APPLIED_PERSISTENCE_FAILED` (C6) antes de propagar el error. Ese `PENDING` es exactamente el que reconcilia el siguiente boot.

Si `runtime.ready` falla, el estado continúa `READY`, el record ya está durablemente `APPLIED` y se registra el incidente sin transicionar a `FAILED` ni volver a `PENDING`, con `event_type=runtime.ready.publication_failed` y `code=RUNTIME_READY_EVENT_PUBLICATION_FAILED` (C6). `READY_TRANSITION_APPLIED_PERSISTENCE_FAILED` y `RUNTIME_READY_PUBLICATION_FAILED` nunca se sustituyen entre sí: el primero describe una durabilidad `APPLIED` fallida con el record posiblemente `PENDING`; el segundo describe un record ya durablemente `APPLIED` y sólo la publicación de `runtime.ready` fallida.

Ningún audit record revierte `READY`: la auditoría registra hechos, no estados.

### Reconciliación

`ReadyTransitionReconciler` corre durante un nuevo boot antes de una evaluación nueva. Todo record `PENDING` de un boot anterior cambia a `ABANDONED/PENDING_FROM_PREVIOUS_BOOT` bajo optimistic concurrency. Nunca aplica `READY` automáticamente ni reutiliza el report previo. Un `PENDING` del boot actual pertenece exclusivamente al gate que lo creó.

Cada boot comienza su ciclo operacional desde `INITIALIZING`, verifica PostgreSQL, freshness y readiness, y ejecuta nuevamente el gate. `READY` es propiedad del estado actual, no un certificado perpetuo.

## C6 — Operational Audit

### Naturaleza y autoridad

`OperationalAuditRecord` es un contrato genérico, append-only, de auditoría operacional. No es específico del READY Gate: en V0.1-C registra decisiones del gate, resultados de transición, incidentes de publicación, revocaciones administrativas de capabilities y su limpieza explícita.

El audit record no es source of truth de ningún estado:

- `ReadyGateDecision` conserva la autoridad sobre `GRANTED`/`DENIED`, su denial code y el report usado;
- `ReadyTransitionRecord` conserva la autoridad sobre `PENDING`, `APPLIED`, `FAILED` y `ABANDONED`;
- `OperationalReadinessReport` conserva la autoridad sobre la evaluación de readiness;
- el Capability Registry conserva la autoridad sobre el estado de cada capability.

El audit record sólo referencia esos hechos por ID, code y `evidence_reference`; nunca duplica evidence, checks ni estado, y nunca recalcula readiness (C4 sigue siendo la única autoridad de evaluación). Registrar un hecho no habilita nada: `READY != AUTHORIZED != EXECUTED` se mantiene.

### Contrato

```text
OperationalAuditRecord
  audit_id: UUID
  event_type: OperationalAuditEventType
  code: OperationalAuditCode
  occurred_at: datetime
  system_identity_id: UUID
  worker_id: UUID
  report_id: UUID | None
  decision_id: UUID | None
  transition_id: UUID | None
  capability_id: str | None
  correlation_id: UUID
  causation_id: UUID
  evidence_reference: str | None
  provenance: tuple[ProvenanceEntry, ...]
```

Ese es el orden exacto de campos y no se añaden campos adicionales. El contrato hereda de `ContractModel`, es `frozen=True`, usa `extra="forbid"`, es profundamente inmutable y no contiene campos abiertos: no admite `Any`, `object`, `dict`, `list`, `set`, payload libre ni metadata arbitraria. Reutiliza `ProvenanceEntry`; no se define un segundo modelo de provenance.

El contrato no contiene `boot_id`. La causalidad disponible es suficiente para V0.1-C y Task 5 no introduce identidad de boot ni `BootSession`.

`occurred_at` es obligatorio, timezone-aware con offset UTC, y se valida con la convención existente `require_utc_datetime`. No se admiten datetimes naive. La persistencia futura usa `TIMESTAMPTZ`.

`provenance` es obligatorio, no vacío, con orden canónico, deduplicación exacta, serialización estable y mutabilidad profunda, siguiendo las reglas de provenance de V0.1-B.

`correlation_id` y `causation_id` son UUID obligatorios y nunca `None`. `correlation_id` identifica la operación u origen causal que produce el registro; `causation_id` identifica el evento o acción inmediata que lo causa. Para una acción raíz sin padre, `causation_id == correlation_id`, exactamente como en la cadena causal de V0.1-B. No se inventa un segundo sistema causal.

### OperationalAuditEventType

```python
class OperationalAuditEventType(StrEnum):
    READY_GATE_GRANTED = "ready_gate.granted"
    READY_GATE_DENIED = "ready_gate.denied"
    READY_TRANSITION_APPLIED = "ready_transition.applied"
    READY_TRANSITION_FAILED = "ready_transition.failed"
    READY_TRANSITION_ABANDONED = "ready_transition.abandoned"
    READY_GATE_GRANTED_PUBLICATION_FAILED = "ready_gate.granted.publication_failed"
    READY_GATE_DENIED_PUBLICATION_FAILED = "ready_gate.denied.publication_failed"
    READY_TRANSITION_APPLIED_PERSISTENCE_FAILED = "ready_transition.applied_persistence_failed"
    RUNTIME_READY_PUBLICATION_FAILED = "runtime.ready.publication_failed"
    CAPABILITY_REVOKED = "capability.revoked"
    CAPABILITY_REVOCATION_CLEARED = "capability.revocation.cleared"
```

No existe `str` libre: `event_type` sólo acepta exactamente estos once valores canónicos y el contrato rechaza cualquier otro. No existe un event type genérico de publicación fallida: el fallo de publicación del flujo `GRANTED` y el del flujo `DENIED` son hechos distintos y se expresan con eventos distintos. No se retienen aliases de los valores anteriores.

### OperationalAuditCode

```python
class OperationalAuditCode(StrEnum):
    GATE_GRANTED = "GATE_GRANTED"
    GATE_DENIED_REPORT_EXPIRED = "GATE_DENIED_REPORT_EXPIRED"
    GATE_DENIED_REPORT_IDENTITY_MISMATCH = "GATE_DENIED_REPORT_IDENTITY_MISMATCH"
    GATE_DENIED_REPORT_WORKER_MISMATCH = "GATE_DENIED_REPORT_WORKER_MISMATCH"
    GATE_DENIED_POLICY_VERSION_MISMATCH = "GATE_DENIED_POLICY_VERSION_MISMATCH"
    GATE_DENIED_REPORT_NOT_READY = "GATE_DENIED_REPORT_NOT_READY"
    GATE_DENIED_INVALID_RUNTIME_STATE = "GATE_DENIED_INVALID_RUNTIME_STATE"
    TRANSITION_APPLIED = "TRANSITION_APPLIED"
    TRANSITION_FAILED_EVENT_PUBLICATION = "TRANSITION_FAILED_EVENT_PUBLICATION"
    TRANSITION_ABANDONED_RESTART_RECONCILIATION = "TRANSITION_ABANDONED_RESTART_RECONCILIATION"
    GATE_GRANTED_EVENT_PUBLICATION_FAILED = "GATE_GRANTED_EVENT_PUBLICATION_FAILED"
    GATE_DENIED_EVENT_PUBLICATION_FAILED = "GATE_DENIED_EVENT_PUBLICATION_FAILED"
    TRANSITION_APPLIED_PERSISTENCE_FAILED = "TRANSITION_APPLIED_PERSISTENCE_FAILED"
    RUNTIME_READY_EVENT_PUBLICATION_FAILED = "RUNTIME_READY_EVENT_PUBLICATION_FAILED"
    CAPABILITY_REVOKED = "CAPABILITY_REVOKED"
    CAPABILITY_REVOCATION_CLEARED = "CAPABILITY_REVOCATION_CLEARED"
```

`OperationalAuditCode` es el tipo del campo `code` y contiene exactamente estos dieciséis valores canónicos, sin aliases y sin un code genérico de fallo de publicación. `GateDenialCode` y `ReadyTransitionFailureCode` describen la decisión del gate y la fila de transición; son conceptos distintos y nunca se usan como el tipo del audit code. En particular, `GRANTED_EVENT_PUBLICATION_FAILED` es el failure code de la fila de transición y `TRANSITION_FAILED_EVENT_PUBLICATION` es el audit code del hecho auditado; del mismo modo `GRANTED_EVENT_PUBLICATION_FAILED` (failure code de fila) nunca se confunde con `GATE_GRANTED_EVENT_PUBLICATION_FAILED` (audit code del incidente).

`GATE_DENIED_INVALID_RUNTIME_STATE` existe en la taxonomía como registro externo del misuse de API descrito en C5; el método público del gate sigue lanzando `RuntimeError` sin consumir IDs ni reloj, sin crear decisión, transition record ni audit record.

### capability_id

`capability_id` es `str | None`. Cuando está presente debe ser no vacío, de máximo 128 caracteres, normalizado y provider-neutral, y no puede ser ruta ejecutable, comando ni provider reference. El patrón exacto es:

```text
^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$
```

El ID identifica la capability en el registro operacional; no transporta proveedor, ejecutable ni argumentos.

### evidence_reference

`evidence_reference` es `str | None`. Cuando está presente usa exclusivamente `sha256:<64 hexadecimales en minúscula>`:

```text
^sha256:[0-9a-f]{64}$
```

Longitud total exacta: 71 caracteres. No es URL, no es ruta, no es payload y no es evidence cruda: referencia el artefacto persistido sin duplicar su contenido.

### Invariantes por event type

| `event_type` | `code` exacto | IDs requeridos | IDs en `None` | `evidence_reference` |
|---|---|---|---|---|
| `READY_GATE_GRANTED` | `GATE_GRANTED` | `report_id`, `decision_id`, `transition_id` | `capability_id` | requerido |
| `READY_GATE_DENIED` | un `GATE_DENIED_*` permitido | `report_id`, `decision_id` | `transition_id`, `capability_id` | requerido |
| `READY_TRANSITION_APPLIED` | `TRANSITION_APPLIED` | `report_id`, `decision_id`, `transition_id` | `capability_id` | requerido |
| `READY_TRANSITION_FAILED` | `TRANSITION_FAILED_EVENT_PUBLICATION` | `report_id`, `decision_id`, `transition_id` | `capability_id` | requerido |
| `READY_TRANSITION_ABANDONED` | `TRANSITION_ABANDONED_RESTART_RECONCILIATION` | `report_id`, `decision_id`, `transition_id` | `capability_id` | requerido |
| `READY_GATE_GRANTED_PUBLICATION_FAILED` | `GATE_GRANTED_EVENT_PUBLICATION_FAILED` | `report_id`, `decision_id`, `transition_id` | `capability_id` | requerido |
| `READY_GATE_DENIED_PUBLICATION_FAILED` | `GATE_DENIED_EVENT_PUBLICATION_FAILED` | `report_id`, `decision_id` | `transition_id`, `capability_id` | requerido |
| `READY_TRANSITION_APPLIED_PERSISTENCE_FAILED` | `TRANSITION_APPLIED_PERSISTENCE_FAILED` | `report_id`, `decision_id`, `transition_id` | `capability_id` | requerido |
| `RUNTIME_READY_PUBLICATION_FAILED` | `RUNTIME_READY_EVENT_PUBLICATION_FAILED` | `report_id`, `decision_id`, `transition_id` | `capability_id` | requerido |
| `CAPABILITY_REVOKED` | `CAPABILITY_REVOKED` | `capability_id` | `report_id`, `decision_id`, `transition_id` | `None` |
| `CAPABILITY_REVOCATION_CLEARED` | `CAPABILITY_REVOCATION_CLEARED` | `capability_id` | `report_id`, `decision_id`, `transition_id` | `None` |

`READY_GATE_DENIED` admite exactamente estos codes: `GATE_DENIED_REPORT_EXPIRED`, `GATE_DENIED_REPORT_IDENTITY_MISMATCH`, `GATE_DENIED_REPORT_WORKER_MISMATCH`, `GATE_DENIED_POLICY_VERSION_MISMATCH`, `GATE_DENIED_REPORT_NOT_READY` y `GATE_DENIED_INVALID_RUNTIME_STATE`. El code corresponde exactamente al denial code de la `ReadyGateDecision` (`GATE_DENIED_REPORT_EXPIRED` ↔ `REPORT_EXPIRED`, `GATE_DENIED_REPORT_IDENTITY_MISMATCH` ↔ `REPORT_IDENTITY_MISMATCH`, `GATE_DENIED_REPORT_WORKER_MISMATCH` ↔ `REPORT_WORKER_MISMATCH`, `GATE_DENIED_POLICY_VERSION_MISMATCH` ↔ `POLICY_VERSION_MISMATCH`, `GATE_DENIED_REPORT_NOT_READY` ↔ `REPORT_NOT_READY`, `GATE_DENIED_INVALID_RUNTIME_STATE` ↔ `INVALID_RUNTIME_STATE`). La decisión conserva su orden canónico de reason codes y cada audit record registra exactamente un code.

Semántica de los cuatro incidentes y sus reglas causales exactas:

- `READY_GATE_GRANTED_PUBLICATION_FAILED` / `GATE_GRANTED_EVENT_PUBLICATION_FAILED`: la `ReadyGateDecision(GRANTED)` es durable, existe un `ReadyTransitionRecord(PENDING)` y falla la publicación de `ready_gate.granted`; `READY` no se aplica. `report_id`, `decision_id` y `transition_id` son obligatorios, `capability_id` es `None` y `evidence_reference` es obligatorio. `correlation_id` es la correlación actual del bootstrap/operación y `causation_id` es el `event_id` del intento de evento `ready_gate.granted`.
- `READY_GATE_DENIED_PUBLICATION_FAILED` / `GATE_DENIED_EVENT_PUBLICATION_FAILED`: la `ReadyGateDecision(DENIED)` es durable, no existe ningún `ReadyTransitionRecord` y falla la publicación de `ready_gate.denied`. `report_id` y `decision_id` son obligatorios, `transition_id` es obligatoriamente `None`, `capability_id` es `None` y `evidence_reference` es obligatorio. `correlation_id` es la correlación actual del bootstrap/operación y `causation_id` es el `event_id` del intento de evento `ready_gate.denied`. Este audit record no cambia ni invalida la decisión `DENIED`.
- `READY_TRANSITION_APPLIED_PERSISTENCE_FAILED` / `TRANSITION_APPLIED_PERSISTENCE_FAILED`: `FoundationRuntime.transition_to(READY)` ya tuvo éxito y falla la actualización durable `PENDING -> APPLIED` del `ReadyTransitionRecord`. El runtime permanece `READY` y no se revierte; la fila durable puede permanecer `PENDING` y no se marca `FAILED` falsamente sólo porque la persistencia de `APPLIED` no se confirmó. `report_id`, `decision_id` y `transition_id` son obligatorios, `capability_id` es `None` y `evidence_reference` es obligatorio. `correlation_id` es la correlación de la operación `READY` actual y `causation_id` es el `transition_id`.
- `RUNTIME_READY_PUBLICATION_FAILED` / `RUNTIME_READY_EVENT_PUBLICATION_FAILED`: `READY` ya está aplicado, el `ReadyTransitionRecord` ya está durablemente `APPLIED` y sólo falla la publicación de `runtime.ready`. Este audit record nunca revierte `READY`, nunca devuelve el record a `PENDING` y nunca lo cambia a `FAILED`. `report_id`, `decision_id` y `transition_id` son obligatorios, `capability_id` es `None` y `evidence_reference` es obligatorio. `correlation_id` es la correlación de la operación `READY` actual y `causation_id` es el `event_id` del intento de evento `runtime.ready`.

`READY_TRANSITION_APPLIED_PERSISTENCE_FAILED` y `RUNTIME_READY_PUBLICATION_FAILED` son hechos distintos y nunca se sustituyen entre sí: el primero implica durabilidad `APPLIED` no confirmada y una fila que puede seguir `PENDING`; el segundo implica una fila ya durablemente `APPLIED`.

Reconciliación del siguiente boot: un `PENDING` stale de un boot anterior nunca se re-aplica automáticamente, y el nuevo boot comienza operacionalmente desde `INITIALIZING` ejecutando readiness de nuevo. El `ReadyTransitionReconciler` marca la fila según la semántica aprobada `PENDING -> ABANDONED` con `ready_transition.abandoned` / `TRANSITION_ABANDONED_RESTART_RECONCILIATION`. Un `READY` histórico no concede `READY` al nuevo boot.

La evidencia de todo incidente usa exclusivamente `sha256:<64 hexadecimales en minúscula>` y referencia evidencia canónica sanitizada. Ningún audit record contiene texto de excepción, nombre de clase de excepción, traceback, SQL, stdout, stderr, el fallo crudo del EventBus, DSN, credencial, secreto, ruta, comando, payload arbitrario ni mapping.

La taxonomía es cerrada y la matriz evento → code es completa: cada event type admite exactamente el code indicado (y, en `READY_GATE_DENIED`, uno de los seis `GATE_DENIED_*`), de modo que cualquier otro emparejamiento es un contrato inválido. Los once event types y los dieciséis codes listados son exhaustivos: un incidente operacional que no pueda expresarse con ellos no se registra con un code libre ni con un payload textual, y requiere decisión arquitectónica previa. La matriz anterior incluye la extensión de Task 14 y no admite valores adicionales.

### Sanitización

El contrato no tiene campos nombrados ni semánticamente equivalentes a `message`, `detail`, `error`, `exception`, `exception_text`, `traceback`, `stack_trace`, `stdout`, `stderr`, `command`, `raw_command`, `path`, `raw_path`, `dsn`, `secret`, `payload`, `metadata` o `context`.

Nunca se guardan texto de excepción, nombre de clase de excepción, traceback, stdout, stderr, credenciales, secretos, DSN completo, rutas del filesystem, comandos crudos, mappings arbitrarios ni payloads del EventBus. La seguridad no depende de un escaneo heurístico de substrings: el contrato es seguro porque su estructura de campos es cerrada y todo lo demás se rechaza.

### Append-only

`OperationalAuditRecord` es inmutable después de su creación. `OperationalAuditRepository` (Tasks 12–13) expone semántica equivalente a `append`, `get` y query/list tipada; no expone semántica equivalente a `update`, `delete`, `replace` ni `upsert`. Un retry con el mismo `audit_id` y contenido canónico idéntico es un éxito idempotente: no hay segundo insert, update, mutación ni reemplazo de la fila persistida. Contenido canónico divergente con el mismo ID produce `AppendOnlyConflictError`. El repositorio no se implementa en Task 5: aquí sólo se fija el contrato y su semántica de escritura.

### Consumidores en V0.1-C

- Task 14: `revoke()` registra `capability.revoked` / `CAPABILITY_REVOKED` y `clear_revocation()` registra `capability.revocation.cleared` / `CAPABILITY_REVOCATION_CLEARED`. Ambos exigen `capability_id`, dejan `report_id`, `decision_id` y `transition_id` en `None`, usan `evidence_reference=None` y comparten la UoW del cambio de estado. El Capability Registry sigue siendo la autoridad.
- Tasks 29–30: los incidentes usan `READY_GATE_GRANTED_PUBLICATION_FAILED`, `READY_GATE_DENIED_PUBLICATION_FAILED`, `READY_TRANSITION_APPLIED_PERSISTENCE_FAILED` y `RUNTIME_READY_PUBLICATION_FAILED`, y Task 30 reconcilia el `PENDING` que puede dejar la persistencia fallida de `APPLIED`. Nunca se persiste texto de excepción ni payload crudo del fallo del EventBus.

## Puertos principales

Los puertos mínimos son:

- `CapabilityRepository`: get/require/require-for-update/list/add/put con expected revision y assessments append-only; `CapabilityRegistry` es propietario de revoke/clear;
- `CapabilityObservationIngestor`: mapping determinista desde `LocalRuntimeSnapshot` a records operacionales;
- `QualificationRepository`: claims con lease y runs mutados bajo row lock con revision, sin `expected_revision` en su contrato; results y assessments append-only;
- `ReadinessRepository`: evaluation claims con lease y evaluaciones mutadas bajo row lock con revision, sin `expected_revision` en su contrato; `add_report(report)` persiste el report con su evidence y `add_checks(report_id, checks)` persiste checks asociados explícitamente, sin API `add_evidence` separada;
- `ReadyGateRepository`: decisions append-only y transition records versionados;
- `OperationalAuditRepository`: incidentes sanitizados append-only;
- `OperationalUnitOfWorkFactory`: una UoW nueva por operación;
- `ProbeRunner`: ejecución exclusiva de `ProbeDefinition` aprobadas;
- `SchemaRevisionReader`: observación de todos los heads Alembic como `tuple[str, ...]`, con orden lexicográfico y sin decidir compatibilidad;
- `SecretResolver`: resolución tardía de `SecretReference`, fuera de contratos y evidence.

Las interfaces devuelven contratos de dominio. Las implementaciones PostgreSQL deben cumplir los mismos contract tests que los fakes, más pruebas reales de transacción, locking, lease, rollback y optimistic concurrency.

## Orden de integración

V0.1-C se integra en este orden:

1. contratos operacionales, contrato genérico de auditoría operacional (C6), validación UTC e inmutabilidad profunda;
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
- matriz evento/código del contrato de auditoría, IDs requeridos y prohibidos por event type, causalidad obligatoria y provenance no vacío canónico;
- evidence reference `sha256` exacta, capability ID normalizado y ausencia de campos abiertos, texto diagnóstico o payloads;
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
- fallo de persistencia de `APPLIED` después de `READY` (el runtime permanece `READY` y la fila puede quedar `PENDING`);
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
- auditoría operacional append-only con contrato cerrado y eventos sanitizados;
- integration tests PostgreSQL;
- Two-Boot READY Test;
- matriz de failure injection;
- árbol Git limpio.

Durante toda la milestone se mantiene:

```text
READY != AUTHORIZED != EXECUTED
```
