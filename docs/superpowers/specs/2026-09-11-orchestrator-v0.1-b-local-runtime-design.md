# Orchestrator V0.1-B Local Runtime Design

## Estado

Diseño aprobado para convertir la fundación V0.1-A en un runtime local capaz de identificar, observar y registrar la máquina anfitriona como un Worker persistente. Esta fase parte de `c8f110e` y no habilita `READY`.

## Objetivo

Construir un Local Runtime que:

1. cargue configuración tipada y validada;
2. cree o recupere una identidad persistente del sistema;
3. establezca una base de seguridad e integridad;
4. descubra el entorno, hardware, software, runtimes y recursos locales;
5. registre un Worker local persistente e idempotente;
6. derive salud y observaciones de capacidades con evidencia;
7. produzca un snapshot inmutable y eventos correlacionados;
8. demuestre continuidad mediante dos arranques y fallos inyectados.

## Resultado permitido

Al terminar V0.1-B el sistema podrá quedar en uno de estos estados:

- `INITIALIZING`
- `DEGRADED`
- `FAILED`
- `LOCKED`

`READY` permanece prohibido. El READY Gate pertenece a V0.1-C y exige verificación integrada, persistencia operacional, cualificación y autorización de capacidades.

## Principios invariantes

- La identidad del sistema y la identidad del Worker son distintas.
- La identidad lógica no depende de componentes físicos mutables.
- Un fingerprint es evidencia de continuidad, no identidad primaria.
- Descubrir una capacidad no la cualifica ni la autoriza.
- Trust no equivale a authorization.
- Un Worker no puede declararse confiable ni autorizado.
- Discovery es de solo lectura.
- Todo dato del host se trata como entrada no confiable.
- Todo hallazgo relevante conserva provenance y evidencia.
- Los snapshots son inmutables.
- La inmutabilidad de V0.1-B es profunda: los contratos nuevos solo contienen escalares, enums, UUID, datetimes, otros contratos inmutables y tuplas de esos tipos.
- Los contratos nuevos no usan `dict`, `list`, `set`, `object` ni `Any` en sus campos.
- El registro local del Worker es idempotente.
- Los fallos nunca se convierten silenciosamente en éxito.
- Los fallos parciales degradan cuando el runtime todavía es utilizable.
- La corrupción de identidad se maneja fail-closed y nunca regenera identidades automáticamente.
- Las dependencias de Windows quedan detrás de contratos y adaptadores.
- V0.1-B no incorpora ejecución general de herramientas, Computer Use ni autonomía.

## Frontera arquitectónica

V0.1-B usa contratos de dominio y puertos estables, con adaptadores locales para persistencia y Windows:

```text
V0.1-A Foundation Kernel
        |
        v
Configuration -> System Identity -> Security Context
                                      |
                                      v
Discovery interfaces -> Windows collectors -> Evidence
                                      |
                                      v
Worker Registry -> Worker Health -> Capability Observations
                                      |
                                      v
                         LocalRuntimeSnapshot
                                      |
                                      v
                         V0.1-C Operational Core
```

El flujo de datos es:

```text
collect -> normalize -> validate -> attach evidence -> snapshot
```

Ninguna salida cruda de shell entra directamente al dominio.

## Configuración

La precedencia es determinista:

```text
defaults
-> configuration file
-> allowlisted environment overrides
-> controlled runtime overrides
```

La configuración se divide en:

- `SystemConfig`: nombre lógico, propietario y versión de esquema.
- `DiscoveryConfig`: collectors habilitados, timeout y límites de salida.
- `SecurityConfig`: política de integridad y reacción ante inconsistencia.
- `WorkerConfig`: nombre visible y tipo del Worker local.
- `RuntimeConfig`: composición de las secciones y directorio de estado.

La implementación inicial usa JSON para el archivo de configuración y para el estado local. El formato queda detrás de loaders y repositories para poder sustituirlo en V0.1-C. Los nombres de variables de entorno aceptados son explícitos; no se copia ni registra el entorno completo. Los secretos no forman parte de estos modelos.

Errores de sintaxis, tipos, campos desconocidos o valores críticos inválidos detienen la carga. La configuración efectiva es inmutable después de validarse.

## Identidad persistente del sistema

`Identity` de V0.1-A sigue siendo el contrato genérico. V0.1-B añade semántica de identidad persistente sin reemplazarlo.

Primer arranque:

```text
generate system_id -> validate -> persist atomically -> emit created
```

Arranques posteriores:

```text
load -> validate schema -> validate integrity -> reuse system_id -> emit loaded
```

El registro persistido contiene versión de esquema, payload validado y un digest de integridad. El digest detecta corrupción accidental; no se presenta como prueba contra un atacante con acceso al mismo almacenamiento. La protección criptográfica respaldada por el sistema operativo queda preparada como evolución futura.

Ante un registro ausente se crea una identidad. Ante un registro existente corrupto, inconsistente o con versión no soportada:

- no se sobrescribe;
- no se genera otra identidad;
- se conserva evidencia del fallo sin incluir contenido sensible;
- el runtime pasa a `LOCKED` o `FAILED` según la clasificación configurada.

## Identidad y continuidad del Worker

El Worker local es una entidad distinta del sistema Orchestrator:

```text
system_identity.identity_id != worker.identity.identity_id
```

El primer Worker tendrá:

- `worker_type = LOCAL_MACHINE`;
- nombre visible `Worker-001` por defecto;
- `worker_id` persistente como identidad técnica;
- referencia a la identidad persistente del sistema que lo administra;
- trust, health, observaciones y provenance propios.

`Worker-001` es una etiqueta configurable, no una clave primaria.

El fingerprint del dispositivo usa señales normalizadas y relativamente estables disponibles mediante collectors. Se almacena como evidencia de continuidad. Cambios de RAM, almacenamiento, GPU o periféricos crean nuevas observaciones y no producen automáticamente otro Worker. Una discrepancia importante reduce trust o bloquea continuidad según evidencia; nunca cambia por sí sola el `worker_id`.

## Trust y autorización

El modelo separa:

```text
Identity -> quién es
Evidence -> cómo se observó
Trust -> confianza en identidad y evidencia
Authorization -> acciones permitidas
```

Estados de trust:

- `UNVERIFIED`
- `VERIFIED`
- `DEGRADED`
- `REVOKED`

El `trust_level` numérico existente se mantiene por compatibilidad y lo determina el sistema a partir de evidencia. El Worker no lo suministra como afirmación propia.

V0.1-B no crea autorizaciones. Ningún contrato de capability observation incluye estados `AUTHORIZED` o `EXECUTED`.

## Security Foundation

La base de seguridad cubre:

- validación e integridad de identidad;
- persistencia local atómica;
- separación de secretos;
- clasificación conservadora de trust;
- entradas locales tratadas como no confiables;
- fail-closed ante corrupción;
- ausencia de escalación implícita;
- provenance de decisiones de seguridad.

No se guardan secretos en Git, configuración versionada, logs, eventos o snapshots. V0.1-B no implementa PKI, TPM, Secure Boot, attestation remota ni un motor de reputación.

## Contratos de discovery

Todos los contratos heredan de `ContractModel`, rechazan campos desconocidos y cumplen la regla de inmutabilidad profunda de V0.1-B. `Identity`, `Event` y `ContractModel` de V0.1-A permanecen intactos.

```python
ScalarValue = str | int | float | bool | None
```

`ProvenanceEntry` contiene `key: str` y `value: ScalarValue`. Toda provenance nueva se representa mediante `tuple[ProvenanceEntry, ...]`, ordenada por `key`.

`IdentitySnapshot` fija:

```text
identity_id: UUID
identity_type: IdentityType
name: str
owner: str
origin: str
trust_level: int  # 0..100
status: str
provenance: tuple[ProvenanceEntry, ...]
```

`identity_to_snapshot(identity: Identity)` realiza la conversión explícita desde V0.1-A, ordena provenance y rechaza valores que no sean `ScalarValue`. El snapshot no conserva por referencia el diccionario legado.

`DiscoveryEvidence` incluye:

- `source`;
- `collector`;
- `timestamp` con zona horaria;
- `method`;
- `confidence` acotada;
- `normalized_value: ScalarValue`;
- `raw_reference` opcional y seguro.

Los registros normalizados quedan fijados así:

```text
StorageDevice
  identifier: str
  name: str
  mount_point: str | None
  media_type: str | None
  total_bytes: int | None

Accelerator
  name: str
  kind: str
  memory_bytes: int | None
  driver_version: str | None

SoftwareProduct
  name: str
  version: str | None
  publisher: str | None
  install_location: str | None

RuntimeObservation
  name: str
  path: str | None
  version: str | None
  architecture: str | None
  available: bool
  evidence: tuple[DiscoveryEvidence, ...]

ResourceMetric
  name: str
  value: int | float | None
  unit: str
  available: bool
  evidence: tuple[DiscoveryEvidence, ...]
```

Los snapshots especializados quedan fijados así:

```text
EnvironmentSnapshot
  collected_at: aware datetime
  os_name: str
  os_version: str
  architecture: str
  hostname: str
  locale: str | None
  timezone: str | None
  python_version: str
  process_architecture: str
  evidence: tuple[DiscoveryEvidence, ...]

HardwareSnapshot
  collected_at: aware datetime
  manufacturer: str | None
  model: str | None
  cpu_name: str | None
  physical_cores: int | None
  logical_processors: int | None
  memory_bytes: int | None
  storage: tuple[StorageDevice, ...]
  accelerators: tuple[Accelerator, ...]
  firmware_version: str | None
  network_interfaces: tuple[str, ...]
  power_source: str | None
  evidence: tuple[DiscoveryEvidence, ...]

SoftwareSnapshot
  collected_at: aware datetime
  products: tuple[SoftwareProduct, ...]
  evidence: tuple[DiscoveryEvidence, ...]

RuntimeSnapshot
  collected_at: aware datetime
  runtimes: tuple[RuntimeObservation, ...]
  evidence: tuple[DiscoveryEvidence, ...]

ResourceSnapshot
  collected_at: aware datetime
  metrics: tuple[ResourceMetric, ...]
  evidence: tuple[DiscoveryEvidence, ...]
```

`CollectionResult` queda fijado así:

```text
collector: str
status: SUCCESS | PARTIAL | UNSUPPORTED | FAILED
snapshot: EnvironmentSnapshot | HardwareSnapshot | SoftwareSnapshot | RuntimeSnapshot | ResourceSnapshot | None
evidence: tuple[DiscoveryEvidence, ...]
failure_code: str | None
failure_message: str | None
```

`SUCCESS` exige snapshot y no admite fallo; `PARTIAL` exige snapshot y `failure_code`; `UNSUPPORTED` y `FAILED` no admiten snapshot y exigen `failure_code`.

`CollectionResult` representa exclusivamente el resultado individual producido
por un collector. Sus invariantes permanecen intactos. La interpretación de uno
o más resultados con la misma identidad lógica usa un contrato distinto:

```text
CollectionDiagnosticCode
  DUPLICATE_EQUIVALENT
  CONFLICTING_PAYLOADS
  MIXED_STATUSES

ConsolidatedCollectionResult
  collector: str
  status: SUCCESS | PARTIAL | UNSUPPORTED | FAILED
  snapshot: EnvironmentSnapshot | HardwareSnapshot | SoftwareSnapshot | RuntimeSnapshot | ResourceSnapshot | None
  evidence: tuple[DiscoveryEvidence, ...]
  diagnostics: tuple[CollectionDiagnosticCode, ...]
```

`ConsolidatedCollectionResult` es profundamente inmutable. A diferencia del
resultado individual, su estado `PARTIAL` puede tener `snapshot=None` cuando
existe un conflicto que impide seleccionar legítimamente un payload.

`consolidate_collection_results()` es una función pública, pura, determinista y
sin efectos laterales. Agrupa por `collector`, devuelve resultados ordenados por
ese nombre y produce la misma salida para cualquier permutación de las mismas
entradas. Los duplicados equivalentes conservan status y snapshot, unen evidence
distinta y añaden `DUPLICATE_EQUIVALENT` sin degradar por la duplicación. Dos
snapshots `SUCCESS` incompatibles producen `PARTIAL`, descartan el snapshot y
añaden `CONFLICTING_PAYLOADS`. La mezcla de `SUCCESS` con estados no exitosos
produce `PARTIAL` y `MIXED_STATUSES`; conserva el único snapshot exitoso sólo si
no compite con otro snapshot exitoso incompatible.

Cuando no existe `SUCCESS`, la precedencia conservadora es `FAILED > PARTIAL >
UNSUPPORTED`. Sólo se conserva un snapshot si todos los resultados que aportan
snapshot son equivalentes. No se mezclan payloads estructurados genéricamente.
Evidence se deduplica únicamente por igualdad exacta y se ordena mediante una
clave canónica independiente del orden de entrada. Los diagnósticos se ordenan
determinísticamente por su valor.

`DiscoveryReport` representa una ejecución completa o parcial de discovery y
queda fijado así:

```text
results: tuple[CollectionResult, ...]
consolidated_results: tuple[ConsolidatedCollectionResult, ...]
started_at: aware UTC datetime
completed_at: aware UTC datetime
```

Es profundamente inmutable, exige `completed_at >= started_at` y almacena sólo
esas cuatro fuentes de verdad. Expone como vistas derivadas de sólo lectura
`environment`, `hardware`, `software`, `runtimes`, `resources`, `failures` y
`evidence`. Una vista de snapshot devuelve un valor únicamente cuando el
resultado consolidado del collector correspondiente es `SUCCESS`; un resultado
`PARTIAL`, aunque conserve snapshot, no es un snapshot completo. `failures`
contiene los resultados consolidados cuyo estado no es `SUCCESS`. `evidence`
aplana la evidencia consolidada, la deduplica por igualdad exacta y la ordena
por la representación JSON canónica completa de cada elemento.

`DiscoveryCoordinator` recibe `DiscoveryConfig`, los cinco puertos tipados
`environment`, `hardware`, `software`, `runtime` y `resources`, y un reloj
inyectado `Callable[[], datetime]`. `collect() -> DiscoveryReport` ejecuta los
collectors habilitados en el orden configurado, produce un `CollectionResult`
por ejecución y consolida todos los resultados antes de construir el reporte.
No calcula health ni capabilities y no recibe estado de identidad o seguridad.

Antes de ejecutar cualquier collector valida toda la secuencia
`enabled_collectors`. Un nombre desconocido o repetido produce
`DiscoveryConfigurationError` sin ejecutar parcialmente la lista. La omisión
deliberada de un collector requerido no es un error de configuración: queda
ausente y hace que el builder considere incompleto el reporte. El Coordinator
no reintenta, repara ni ejecuta comandos arbitrarios.

El nombre del puerto registrado es siempre la identidad del collector. Un
`UnsupportedDiscovery` produce `UNSUPPORTED`; un `CollectorFailure` produce
`FAILED`. Ambos eliminan el snapshot, normalizan el código de fallo y descartan
texto arbitrario de la excepción. La evidencia sintética usa:

```text
source = "discovery.coordinator"
collector = registered port name
timestamp = injected aware UTC clock
method = "collector-exception"
confidence = 1.0
normalized_value = normalized failure code
raw_reference = None
```

El Coordinator valida además el tipo exacto del snapshot que devuelve cada
puerto. Un tipo incorrecto se convierte en `FAILED`, sin propagar un crash, con
`failure_code="snapshot-type-mismatch"`, `failure_message=None` y evidencia
sintética equivalente cuya `method` es `collector-contract-validation`.

En forma resumida:

- `EnvironmentSnapshot`: OS, versión, arquitectura, hostname, locale, timezone, Python y contexto del proceso.
- `HardwareSnapshot`: fabricante, modelo, CPU, cores, memoria instalada, almacenamiento, GPU/aceleradores, firmware, red y energía cuando estén disponibles.
- `SoftwareSnapshot`: software relevante instalado.
- `RuntimeSnapshot`: ejecutables utilizables con path, versión, arquitectura, disponibilidad y evidencia de invocación.
- `ResourceSnapshot`: carga o disponibilidad actual de CPU, RAM, disco, energía y GPU cuando sea observable.

Inventario y recursos permanecen separados:

```text
HardwareSnapshot = qué tiene la máquina
ResourceSnapshot = qué puede ofrecer ahora
```

El inventario cambia lentamente; los recursos pueden refrescarse sin repetir todo el discovery.

## Collectors y adaptadores

El núcleo consume interfaces de collectors. La primera familia concreta es Windows:

- `WindowsEnvironmentCollector`;
- `WindowsHardwareCollector`;
- `WindowsSoftwareCollector`;
- `WindowsRuntimeCollector`;
- `WindowsResourceCollector`.

El X13 y sus componentes se descubren por mecanismos generales. No existe código condicional para un modelo concreto de PC, CPU o GPU.

Cada collector devuelve un resultado normalizado con evidencia o un fallo clasificado. Las condiciones no soportadas y las ausencias esperadas no son automáticamente errores críticos.

## DiscoveryCommandRunner

Los collectors que necesiten procesos externos usan un runner restringido:

- comandos allowlisted por identificador, no por texto libre;
- argumentos construidos como secuencia, sin `shell=True`;
- operaciones de solo lectura;
- sin elevación;
- timeout obligatorio;
- stdout y stderr capturados por separado;
- salida acotada antes de decodificar y normalizar;
- código de salida y duración incluidos en evidencia segura;
- ninguna API acepta una cadena de shell arbitraria.

El runner no es el Execution Fabric y no puede instalar, borrar, configurar ni ejecutar herramientas generales.

## Software y runtimes

V0.1-B busca inicialmente:

- Python;
- Git;
- Node.js;
- npm;
- PowerShell;
- VS Code;
- Docker.

Se distingue software instalado de runtime invocable. Docker ausente, GPU parcial u otra herramienta opcional no hacen fallar el runtime completo.

## Worker y registro

`Worker` contiene como mínimo:

- `worker_id`;
- `identity: IdentitySnapshot`;
- `worker_type`;
- `status`;
- `trust_state`;
- `health`;
- referencias opcionales a inventario y recursos, ausentes hasta que el runtime
  disponga de snapshots reales;
- capability observations;
- `provenance: tuple[ProvenanceEntry, ...]`.

El puerto `WorkerRegistry` expone:

- `register()`;
- `get()`;
- `list()`;
- `update_observation()`;
- `resolve_local_worker()`.

El adaptador local persiste de forma atómica y preserva IDs existentes. Registrar dos veces la misma instalación devuelve el mismo Worker y no crea duplicados. Resultados duplicados de discovery se consolidan de forma determinista.

`register()` se limita al enrollment inicial, la resolución de continuidad y
la persistencia de una identidad estable del Worker. No recibe ni calcula
trust, health, snapshots o capability observations. En la primera inscripción
crea `worker_id` y una `IdentitySnapshot` separada de tipo `WORKER`, con nombre
igual a `display_name`, owner y origin derivados de la identidad del sistema,
trust inicial `UNVERIFIED` con nivel 25, health `DEGRADED`, referencias de
inventario y recursos `None`, capability observations vacías y provenance
inmutable de enrollment local.

Un registro posterior se resuelve por `system_identity_id`, preserva
`worker_id` y `Worker.identity.identity_id`, y actualiza `display_name`,
fingerprint y `observed_at`. `register()` nunca eleva trust automáticamente.
`LocalRuntime` calcula posteriormente trust, health, capabilities y referencias
de snapshots, y entrega el Worker completo mediante `update_observation()`.

`update_observation()` rechaza cambios de `worker_id`, `system_identity_id` o
`Worker.identity.identity_id`. Un archivo persistido con más de un Worker para
el mismo `system_identity_id` falla con `WorkerContinuityError`; el adaptador no
elige ni repara uno silenciosamente. La colección se serializa ordenada por el
texto de `worker_id` mediante `AtomicJsonStore`.

Enrollment, observación, evaluación de trust y evaluación de health son etapas
separadas.

## Worker Health

La salud reutiliza `HealthRegistry` y `HealthState` de V0.1-A. Considera:

- identidad;
- seguridad;
- environment discovery;
- hardware discovery;
- runtime discovery;
- recursos;
- collectors.

Una ausencia opcional puede producir `WARNING`; un resultado parcial relevante puede producir `DEGRADED`; una identidad corrupta o una violación de seguridad produce `CRITICAL` y bloquea o falla el runtime.

En V0.1-B los únicos collectors clasificados para health son los cinco
requeridos: `environment`, `hardware`, `software`, `runtime` y `resources`. No
existen `CollectionResult` opcionales. Cada collector requerido se evalúa después
de consolidar: `SUCCESS` produce `HEALTHY`; cualquier otro estado efectivo o su
ausencia produce `DEGRADED`.

Los collectors desconocidos también se consolidan y permanecen en la salida
auditable de `consolidate_collection_results()`, pero no crean `HealthCheck` ni
participan en el estado agregado. No se interpretan automáticamente como
opcionales. `identity`, `security` y `docker` son nombres reservados de health y
ningún `CollectionResult` puede crearlos, reemplazarlos o sobrescribirlos.

Docker es un componente opcional de runtime derivado únicamente de
`RuntimeSnapshot`: disponible produce `HEALTHY`; ausente o no disponible produce
`WARNING`. No es un collector opcional y su ausencia no degrada al Worker.

## Capability Discovery

Los hechos descubiertos se transforman en candidatos observados:

```text
normalized fact -> capability candidate -> capability observation
```

Estados permitidos:

- `OBSERVED`
- `UNAVAILABLE`
- `DEGRADED`
- `UNSUPPORTED`

Ejemplo: un Git invocable puede producir una observación `version_control` con evidencia. Una observación no prueba cualificación general y no concede autorización. La cualificación formal pertenece principalmente a V0.1-C.

## LocalRuntimeSnapshot

El producto consolidado queda fijado así:

```text
system_identity: IdentitySnapshot
worker: Worker
environment: EnvironmentSnapshot
hardware: HardwareSnapshot
software: SoftwareSnapshot
runtimes: RuntimeSnapshot
resources: ResourceSnapshot
security_context: SecurityContext
health: HealthState
capabilities: tuple[CapabilityObservation, ...]
evidence: tuple[DiscoveryEvidence, ...]
created_at: aware datetime
```

El snapshot es inmutable, autoconsistente y contiene nuevas marcas temporales en cada boot aunque reutilice las mismas identidades.

`build_local_runtime_snapshot()` pertenece a
`orchestrator.runtime.local_snapshot` y tiene esta firma:

```python
def build_local_runtime_snapshot(
    *,
    report: DiscoveryReport,
    system_identity: IdentitySnapshot,
    worker: Worker,
    security_context: SecurityContext,
    worker_registry: WorkerRegistry,
    created_at: datetime,
) -> LocalRuntimeSnapshot:
    ...
```

`created_at` debe ser UTC y timezone-aware. El caller controla ese valor; el
builder no consulta otro reloj. El builder sólo acepta un reporte con resultados
`SUCCESS` y snapshots del tipo correcto para los cinco collectors requeridos.
Si falta uno, lanza `IncompleteDiscoveryError` con la lista estable de nombres
faltantes, sin fabricar datos, actualizar el Worker, escribir persistencia ni
crear `LocalRuntimeSnapshot`. Tarea 12 captura ese error, degrada el runtime y
retorna `None`.

Con un reporte completo, el builder calcula health exactamente una vez con
`identity_ok=True` y `security_ok=security_context.identity_integrity`, y deriva
capabilities desde `RuntimeSnapshot`. Actualiza mediante
`WorkerRegistry.update_observation()` el Worker existente, preservando
`worker_id`, `system_identity_id`, `worker.identity.identity_id`, `trust_state`,
`worker.identity.trust_level`, fingerprint y provenance. Actualiza health,
capability observations, `observed_at=created_at`, las referencias de inventario
y recursos y status con este mapping:

```text
HEALTHY  -> ACTIVE
WARNING  -> ACTIVE
DEGRADED -> DEGRADED
CRITICAL -> LOCKED
```

Las referencias de inventario y recursos tienen formato
`sha256:<64 lowercase hex>` y digieren respectivamente el `HardwareSnapshot` y
el `ResourceSnapshot` completos. Para cada snapshot se serializa:

```python
json.dumps(
    snapshot.model_dump(mode="json"),
    sort_keys=True,
    separators=(",", ":"),
    ensure_ascii=False,
).encode("utf-8")
```

La evidencia final aplana toda la evidencia del reporte, deduplica únicamente
por igualdad exacta, ordena por la representación JSON canónica completa y se
convierte en tuple. El builder no añade provenance al Worker ni eleva trust.
La identidad de sistema validada es una precondición explícita; no reinterpreta
su integridad desde `IdentitySnapshot`.

## Bootstrap integrado

`FoundationRuntime` continúa siendo el único owner del estado global. V0.1-B añade `transition_to(target: SystemState) -> None`. Después de inicializar `_state=CREATED` en `__init__`, toda transición interna o externa pasa por `transition_to()`; ninguna otra ruta escribe `_state` directamente.

La tabla final es:

```text
CREATED      -> INITIALIZING
INITIALIZING -> DEGRADED | LOCKED | FAILED
DEGRADED     -> LOCKED | FAILED
same state   -> same state, idempotent no-op
ANY          -> READY prohibited
LOCKED       -> any different state prohibited
FAILED       -> any different state prohibited
DEGRADED     -> INITIALIZING prohibited
```

Una transición inválida produce `RuntimeError`. `LOCKED` y `FAILED` son terminales, no existe recovery automático y `READY` continúa prohibido. `FoundationRuntime.bootstrap()` usa esta API en todas sus rutas, incluidas inicialización, degradación, fallo crítico y fallo de EventBus.

### Entrega observable de eventos

La API histórica `EventBus.publish(event) -> None` conserva retorno, excepciones y orden. V0.1-B añade el contrato profundamente inmutable:

```text
EventDeliveryReport
  event_id: UUID
  subscriber_count: int
  attempted_count: int
  delivered_count: int
```

Debe cumplir `0 <= delivered_count <= attempted_count <= subscriber_count`. `EventBus.publish_tracked(event) -> EventDeliveryReport` recorre subscribers en el orden existente. Incrementa `attempted_count` justo antes de cada handler y `delivered_count` sólo después de su retorno correcto. Ante el primer fallo detiene el recorrido y lanza `EventDeliveryError`, cuyo atributo `report` contiene el reporte parcial; la excepción original se conserva mediante chaining y su texto no se copia al reporte.

Una entrega es parcial únicamente cuando `EventDeliveryError.report.delivered_count > 0`. Un fallo con `delivered_count == 0` es zero-delivery. Cero subscribers retorna exitosamente un reporte `0/0/0`: no constituye fallo ni entrega efectiva.

### LocalRuntime

`LocalRuntime` coordina servicios sin crear otra máquina de estados. Su constructor queda fijado así:

```python
class LocalRuntime:
    def __init__(
        self,
        *,
        foundation_runtime: FoundationRuntime,
        worker_registry: WorkerRegistry,
        discovery_factory: Callable[[Worker], DiscoveryCoordinator],
        clock: Callable[[], datetime],
        event_id_factory: Callable[[], UUID],
    ) -> None:
        ...
```

No recibe otro EventBus: usa exclusivamente `foundation_runtime.event_bus`. `bootstrap()` recibe el contrato persistente requerido por `WorkerRegistry.register()`:

```python
async def bootstrap(
    self,
    *,
    system_identity: Identity,
    security_context: SecurityContext,
    worker_display_name: str,
    fingerprint: str,
) -> LocalRuntimeSnapshot | None:
    ...
```

Convierte exactamente una vez `Identity -> IdentitySnapshot` mediante `identity_to_snapshot()`. La `Identity` original se entrega a `WorkerRegistry.register()`; el snapshot se entrega a `build_local_runtime_snapshot()`. No existe conversión inversa ni se aceptan ambas formas como parámetros.

`bootstrap()` sólo comienza cuando `foundation_runtime.state is INITIALIZING`. Cualquier otro estado produce `RuntimeError` antes de consumir UUID o reloj, construir o publicar eventos, registrar Worker, crear discovery, ejecutar collectors, llamar el builder o modificar estado.

Cada bootstrap genera un correlation UUID nuevo con la primera llamada a `event_id_factory()` y resetea `_last_event_id=None`. Cada evento realmente construido consume después exactamente un UUID, sin reservas anticipadas. El primer evento usa `causation_id=correlation_id`; los siguientes usan `_last_event_id or correlation_id`.

LocalRuntime actualiza `_last_event_id` si y sólo si `delivered_count > 0`, tanto con reporte exitoso como con `EventDeliveryError`. Cero subscribers no cambia la cadena, pero tampoco falla el bootstrap.

El orden exacto es:

```text
validate INITIALIZING precondition
-> create correlation_id and reset _last_event_id
-> runtime.local.bootstrap.started
-> security preflight
-> WorkerRegistry.register()
-> runtime.local.worker.resolved
-> discovery_factory(worker)
-> DiscoveryCoordinator.collect()
-> runtime.local.discovery.completed
-> build_local_runtime_snapshot()
-> runtime.local.snapshot.created
-> runtime.local.initialized
-> return LocalRuntimeSnapshot
```

Worker resolution ocurre antes de discovery. `register()` se llama una sola vez y conserva enrollment y continuidad. `runtime.local.discovery.completed` se intenta siempre después de obtener el reporte, incluso si es parcial, antes del builder.

### Eventos LocalRuntime

LocalRuntime emite únicamente:

- `runtime.local.bootstrap.started`;
- `runtime.local.worker.resolved`;
- `runtime.local.discovery.completed`;
- `runtime.local.snapshot.created`;
- `runtime.local.initialized`;
- `runtime.local.degraded`;
- `runtime.local.locked`;
- `runtime.local.failed`.

Todos usan:

```text
source = "orchestrator.runtime.local"
provenance = {"component": "local_runtime"}
priority = 100
timestamp = one injected clock() read, aware UTC with offset 00:00
```

Cada evento recibe un dict nuevo de provenance. Payloads exactos:

```text
runtime.local.bootstrap.started
  system_identity_id: str

runtime.local.worker.resolved
  system_identity_id: str
  worker_id: str

runtime.local.discovery.completed
  worker_id: str
  complete: bool
  failure_count: int

runtime.local.snapshot.created
  worker_id: str
  inventory_reference: str
  resources_reference: str

runtime.local.initialized
  worker_id: str

runtime.local.degraded | runtime.local.locked | runtime.local.failed
  worker_id: str | None
  reason_code: str
```

No contienen excepciones, traceback, snapshots, salida cruda ni secretos. `LocalRuntimeFailureCode` contiene exactamente `SECURITY_INTEGRITY_FAILED`, `WORKER_CONTINUITY_FAILED`, `DISCOVERY_INCOMPLETE`, `DISCOVERY_CONFIGURATION_FAILED`, `EVENT_PUBLICATION_FAILED`, `PERSISTENCE_FAILED` y `UNEXPECTED_RUNTIME_FAILURE`.

### Clasificación y publicación terminal

La política exacta es:

```text
IncompleteDiscoveryError          -> DEGRADED
security integrity failure        -> LOCKED
WorkerContinuityError             -> LOCKED
DiscoveryConfigurationError       -> FAILED
persistence failure               -> FAILED
event publication failure         -> FAILED
unexpected runtime failure        -> FAILED
successful bootstrap              -> INITIALIZING
```

Una lectura del reloj naive o con offset distinto de UTC es `UNEXPECTED_RUNTIME_FAILURE` y escala a `FAILED` si el estado lo permite. Si ya está `LOCKED`, conserva `LOCKED`.

Ante fallo de publicación, LocalRuntime conserva el event ID como causa sólo cuando `delivered_count > 0`, transiciona a `FAILED` cuando la tabla lo permite e intenta `runtime.local.failed` una sola vez. Si el terminal también falla no hay tercer intento. Un fallo al publicar `runtime.local.degraded` escala `DEGRADED -> FAILED` y permite ese único intento de `runtime.local.failed`.

`LOCKED` conserva precedencia. Si falla `runtime.local.locked`, el estado permanece `LOCKED`, no se intenta `runtime.local.failed` y se retorna `None`.

Un fallo después de efectos persistentes no produce rollback destructivo. El bootstrap retorna snapshot sólo cuando seguridad, Worker, discovery, builder, persistencia y publicaciones requeridas terminan sin error. Retorna `None` para `DEGRADED`, `LOCKED` o `FAILED`. Un éxito total mantiene `FoundationRuntime.state == INITIALIZING` y nunca asigna `READY`.

## Clasificación de fallos

Las categorías incluyen condiciones no soportadas, discovery parcial, integridad de identidad, seguridad, continuidad, persistencia, entrega de eventos y fallos inesperados. Usan reason codes tipados y payloads escalares; no incluyen dumps de entorno, payloads arbitrarios ni secretos.


## Privacidad y límites de entrada

Discovery observa propiedades técnicas de la máquina. No recorre ni inspecciona:

- documentos, fotos o contenido personal;
- navegadores, cookies o historiales;
- portapapeles;
- contraseñas, credenciales o claves privadas;
- contenido del usuario.

Se validan longitudes, tipos, encoding, formatos, colecciones, paths, versiones y salida de comandos. Todos los datos variables del host tienen límites explícitos.

## Estrategia de verificación

### Pruebas unitarias

- precedencia y validación de configuración;
- contratos inmutables;
- persistencia y carga de identidad;
- detección de corrupción sin regeneración;
- separación system/worker identity;
- normalización y provenance de collectors;
- runner allowlisted, timeout y salida acotada;
- registro idempotente;
- tolerancia a cambios de hardware;
- agregación de health;
- derivación de capability observations;
- ausencia de autorización implícita;
- prohibición de `READY`.

### Two-Boot Test

Boot 1 debe crear identidades, descubrir, registrar y producir snapshot. Boot 2, usando el mismo directorio de estado, debe demostrar:

- mismo `system_id`;
- mismo `worker_id`;
- nuevas marcas temporales de observación;
- continuidad verificada;
- ningún Worker duplicado.

### Failure Injection

Se prueban como mínimo:

- timeout de collector;
- PowerShell no disponible;
- Docker ausente;
- información GPU parcial;
- identidad corrupta;
- configuración inválida;
- fallo del resource collector;
- resultado de discovery duplicado;
- fallo parcial de entrega de eventos.

### Integración Windows

Una prueba marcada para Windows ejecuta collectors reales de solo lectura y comprueba que el resultado sea validable, que tenga evidence y que ausencias opcionales no se conviertan en éxito falso ni fallo fatal.

## Fuera de alcance

- PostgreSQL y migraciones;
- capability qualification completa;
- authorization y políticas de ejecución;
- Execution Fabric;
- ejecución autónoma o general de comandos;
- Computer Use;
- Workers remotos;
- plugin system dinámico;
- PKI, TPM y attestation;
- métricas o scheduler continuo;
- estado `READY`.

## Puerta de cierre V0.1-B

V0.1-B se cierra únicamente cuando:

- todas las pruebas unitarias e integración pasan;
- el Two-Boot Test demuestra continuidad;
- la matriz mínima de failure injection está cubierta;
- system identity y worker identity son persistentes y distintas;
- el registro es idempotente;
- cada snapshot es inmutable y conserva provenance;
- capacidades quedan solo observadas;
- ningún camino alcanza `READY`;
- el runtime clasifica fallos como `DEGRADED`, `FAILED` o `LOCKED` según corresponda;
- el árbol Git está limpio tras los commits.
