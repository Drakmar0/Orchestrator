# Orchestrator V0.2-C1 — autorización verificable para una lectura local

**Estado:** diseño propuesto para revisión de Gonzalo (02-10-2026). Desarrolla el paso 3 del [roadmap de IA y MCP](2026-09-29-orchestrator-ai-mcp-roadmap-design.md) y la frontera de permisos de la [continuidad híbrida](2026-10-01-orchestrator-hybrid-continuity-design.md). Aprobar este documento no autoriza activar una cuenta, gastar, sincronizar datos privados ni ejecutar herramientas generales.

## Resultado y alcance

V0.2-C1 introduce un límite de autorización entre una propuesta de acción y su ejecución. La primera y única operación admitida es consultar localmente el estado de **un Worker identificado por `worker_id`**. La respuesta contiene sólo `worker_id`, `status`, `health` y `observed_at`; no expone fingerprint, identidad interna, inventario, recursos, procedencia ni credenciales. La consulta no modifica el registro de Workers.

Una salida de modelo puede proponer la operación y el recurso, pero no puede declarar quién es Gonzalo, confirmar su propia propuesta, emitir un permiso ni decidir que una aprobación anterior cubre otra operación. `READY`, la selección de modelo, la disponibilidad del PC y una señal de cámara tampoco autorizan la lectura.

Esta entrega crea el núcleo y la prueba integrada de esa lectura. No incorpora shell, archivos arbitrarios, GUI controlada por IA, MCP, acceso móvil, sincronización privada, proveedor pagado ni presupuesto. La autorización para sincronización privada y el control de gasto son entregas separadas de V0.2-C; la continuidad híbrida viene después.

## Autoridades y datos

- El host local suministra un `VerifiedActorContext` desde una sesión autenticada, fuera del contenido del modelo. Identifica `actor_id` y `session_id`. Si falta o no puede verificarse, se deniega. C1 no inventa una identidad a partir de nombre de usuario, prompt, cámara ni texto libre.
- La propuesta tiene `action_id` único, `operation=WORKER_STATUS_READ`, `resource_id=worker_id` y `locality=LOCAL`. No hay wildcard ni operación genérica. El modelo no proporciona `actor_id`, `session_id`, `grant_id` ni prueba de aprobación.
- El servicio llama directamente a un `TrustedApprovalPort` inyectado por el host, nunca acepta una prueba entregada por el proponente. El puerto presenta la operación, el Worker exacto y el alcance a Gonzalo. Sólo un acto explícito del canal autenticado devuelve una prueba con `approval_id`, actor, sesión, acción, operación, recurso y hora. Ausencia, rechazo, desajuste, prueba repetida o error del canal se deniegan. No hay implementación que apruebe por defecto.
- La prueba debe ser UTC, no futura y tener como máximo 60 segundos cuando el servicio la recibe; el servicio fija los tiempos del grant con su propio reloj, no con un timestamp propuesto por el modelo. Solo la interfaz confiable puede emitir una prueba.
- El servicio valida la prueba y crea un grant durable de **un solo uso**, ligado a ese actor, sesión, acción, operación, Worker y ubicación local. Expira como máximo diez minutos después de emitirse el grant; el reloj se inyecta y usa UTC. La prueba se consume una vez, de modo que ni una repetición de solicitud ni otro Worker heredan permiso. Un cambio futuro a permisos reutilizables requerirá otro diseño.
- El actor autenticado puede revocar el grant no consumido antes de su vencimiento. La revocación registra quién y cuándo; no borra el historial. Un modelo no invoca la revocación con autoridad propia.

El puerto de aprobación es una frontera de confianza: un doble de pruebas demuestra el flujo, pero no constituye autenticación humana. Hasta que una interfaz local autenticada implemente ese puerto, el núcleo permanece cerrado y no se presenta como aprobación de producción. La elección de esa interfaz, y la identidad/aprobación móvil, son decisiones posteriores.

## Persistencia, decisión y ejecución

PostgreSQL conserva grants, revocaciones y eventos de decisión de metadatos. Una migración nueva sucede a `0005_v02b_model_routes`; no altera las tablas de inferencia, routing ni V0.1-C. El esquema exige IDs únicos, operación y ubicación cerradas, `expires_at > issued_at`, un único consumo por grant, `approval_id` único, `action_id` único para la solicitud y eventos identificados por `(action_id, sequence)`. No almacena contenido del modelo, respuesta del Worker, secreto, imagen de cámara ni prueba cruda del canal.

Al ejecutar, el servicio abre una transacción, bloquea el grant, comprueba actor/sesión/acción/operación/recurso/ubicación, vencimiento y revocación con un `now` UTC inyectado, consume el grant y agrega la decisión `AUTHORIZED` de forma atómica. Si falla alguna comprobación, agrega `DENIED` cuando el almacenamiento lo permite y **no consulta** el registro de Workers. Una falla de persistencia o auditoría también impide la lectura. El commit de esta decisión es el punto de autorización: una revocación posterior no deshace una lectura ya aceptada.

Tras la decisión durable, el adaptador local llama una vez a `WorkerRegistry.get(worker_id)` y convierte el contrato a la vista mínima. Si el Worker ya no existe o la lectura falla, no inventa estado ni repite la acción; agrega un evento terminal sanitizado `READ_FAILED` si la auditoría está disponible y devuelve un error tipado sin datos de infraestructura. Un `action_id` duplicado nunca vuelve a leer. La respuesta sólo se entrega al llamador local autenticado; C1 no la sincroniza ni la pasa a un modelo remoto.

Las excepciones externas no se incluyen en errores públicos ni en auditoría. El almacenamiento y el puerto de lectura se inyectan; la lógica de decisión no crea conexiones, lee el reloj global ni obtiene credenciales. El servicio no acepta un booleano `approved` ni un grant construido por salida de modelo como sustituto de la prueba verificada.

## Comportamiento verificable

1. Una propuesta sin actor verificado, sin aprobación explícita o con prueba desajustada no toca `WorkerRegistry`.
2. Un grant exacto, vigente y no revocado permite una única lectura local y devuelve sólo los cuatro campos permitidos.
3. Grant vencido (incluida igualdad con `now`), revocado, consumido, de otro actor/sesión/acción/Worker u otra ubicación se deniega sin lectura.
4. Dos intentos concurrentes con el mismo grant o `action_id` no autorizan dos lecturas; la contención se comprueba en PostgreSQL real además de dobles.
5. Caída tras registrar `AUTHORIZED` y antes de leer produce resultado incierto visible, sin relectura automática con el mismo `action_id`.
6. Error de aprobación, reloj, base de datos, auditoría o registro de Workers falla cerrado y no filtra datos sensibles.
7. Una prueba local integrada usa un `TrustedApprovalPort` de prueba y el `WorkerRegistry` existente; no afirma que exista todavía una interfaz humana autenticada.
8. La migración nueva tiene una sola cabeza, conserva revisiones anteriores y las pruebas completas existentes siguen pasando.

## Entregas posteriores

Antes de activar C1 fuera de pruebas se necesitará un adaptador local de aprobación autenticada, diseñado y verificado por separado.

V0.2-C2 definirá el grant específico para sincronizar contenido `PRIVATE` a un destino nombrado, con revocación y sin transferir `SECRET`. V0.2-C3 definirá presupuesto monetario explícito y techo verificable antes de habilitar `PAID`. Sólo después se planificará el coordinador durable y la interfaz móvil; cámara, heartbeat y aprobación móvil seguirán siendo señales distintas.