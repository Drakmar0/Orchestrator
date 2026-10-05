# Orchestrator — continuidad híbrida de tareas y conversaciones

**Estado:** propuesta escrita para revisión de Gonzalo. Desarrolla la dirección aprobada en conversación el 01-10-2026; no autoriza despliegue, gasto ni ejecución de herramientas.

## Resultado buscado

La mayoría de los trabajos se ejecuta en el PC local cuando está disponible y es el entorno adecuado, pero el cerebro de Orchestrator no depende de que permanezca encendido ni de que Gonzalo esté sentado frente a él. Una tarea conserva su identidad, conversación, estado y progreso al cambiar de dispositivo. Si Gonzalo sale, abre **la misma tarea desde el celular**, ve su avance y sigue dándole indicaciones. Si el PC sigue encendido, el Worker local puede seguir realizando los pasos que tenga autorizados mientras Gonzalo dirige el trabajo desde el celular. Si el PC se apaga, los pasos aptos para nube continúan allí y los que necesitan el PC quedan suspendidos. Al volver Gonzalo al PC, Orchestrator revalida la sesión, el Worker y los permisos y continúa sin repetir a ciegas efectos ya iniciados.

La promesa de continuidad depende de un servicio coordinador realmente disponible fuera del PC. No se afirmará funcionamiento permanente por el solo hecho de tener un adaptador de modelos remotos o un proveedor gratuito que puede suspenderse. La elección de alojamiento, nivel de disponibilidad y presupuesto requiere una decisión posterior explícita de Gonzalo.

El objetivo de producto incluye un **vigía de seguridad 24/7**: un componente del plano de control que observe eventos de autorización, sesiones, disponibilidad de Workers y ejecuciones, detecte anomalías y alerte sin concederse permisos ni gasto. Debe seguir operando fuera del PC cuando éste se apague; durante esa desconexión no inventa telemetría local y señala la falta de visibilidad. La aprobación humana de una acción, la detección de presencia por cámara y la vigilancia continua son funciones distintas. El alcance de detección, las respuestas automáticas, el alojamiento y las pruebas de disponibilidad se definirán en un hito de seguridad propio antes de afirmar que el vigía está operativo. **Orchestrator no se declarará plenamente operativo sin ese vigía desplegado y verificado**; un ejecutable local o las pruebas del núcleo no cumplen por sí solos este criterio.

### Requisitos del vigía y de las actualizaciones

Gonzalo quiere que el vigía revise continuamente amenazas nuevas y que Orchestrator mantenga al día su propio software y las herramientas que utiliza, con un historial de hallazgos, decisiones, pruebas, cambios y mejoras. El objetivo es reducir la exposición ante ataques cambiantes, no prometer invulnerabilidad ni instalar automáticamente todo lo publicado en Internet.

- El vigía coteja avisos recientes con un inventario verificable de componentes, versiones, Workers y servicios realmente usados. Prioriza fuentes primarias y estructuradas como [CISA KEV](https://www.cisa.gov/known-exploited-vulnerabilities-catalog), [NVD](https://nvd.nist.gov/developers/vulnerabilities), [OSV](https://google.github.io/osv.dev/api/) y avisos oficiales de los fabricantes. La cuenta de Instagram llamada «Byte» por Gonzalo puede aportar pistas, pero su identidad exacta y sus publicaciones requieren verificación; una publicación social no se convierte en orden de instalación.
- Una alerta sólo pasa a remediación tras comprobar producto y versión afectados, fuente, impacto, remedio disponible y compatibilidad. El texto de avisos y páginas externas es dato no confiable: no puede modificar la política, autorizar acciones, solicitar secretos ni ordenar comandos al Worker.
- Una política aprobada de antemano puede permitir la instalación autónoma de parches oficiales de seguridad y versiones menores de herramientas dentro de un alcance cerrado. Antes de aplicar: comprobar procedencia y firmas, integridad, versión, permisos solicitados, pruebas en entorno aislado, respaldo y vía de reversión. Si la actualización falla o rompe una comprobación de salud, detener y revertir cuando sea seguro; registrar el resultado. El diseño detallado de firmas y protección ante versiones antiguas seguirá principios de [TUF](https://theupdateframework.io/docs/overview/).
- Cambios que amplían privilegios, sustituyen una fuente de confianza, activan gasto, alteran políticas de seguridad o incorporan código generado por una IA al núcleo no se autoconceden permiso. **Gonzalo confirmó el 05-10-2026 que los cambios de código generados por Orchestrator requieren su aprobación antes de instalarse.** El vigía puede preparar una propuesta y ejecutarle pruebas, pero necesita aprobación verificable antes de publicarla. Si no hay parche confiable, alerta y puede recomendar contención dentro de permisos ya concedidos; no inventa una actualización.
- Un registro durable y consultable conserva hora, fuente, identificador del aviso, componente y versión afectados, evidencia de aplicabilidad, decisión, autorización usada, pruebas, artefacto firmado, instalación, salud posterior y reversión. Los secretos y muestras maliciosas no se copian a ese registro. El vigía revisa sus propios fallos de cobertura y deja propuestas de mejora; no cambia sus reglas de seguridad a partir de su propio texto.
- **Autoevolución supervisada:** Orchestrator revisa periódicamente sus fallos, rendimiento, cobertura de seguridad y versiones disponibles; identifica mejoras para el núcleo y las herramientas, prepara cambios candidatos y los prueba antes de proponerlos. Registra qué detectó, qué intentó, los resultados y la versión efectiva. Puede aplicar únicamente actualizaciones oficiales cubiertas por la política autónoma ya aprobada; las versiones mayores, el código que genere o adapte por sí mismo y cualquier cambio fuera de esa política esperan aprobación de Gonzalo antes de instalarse. Una mejora propuesta nunca se convierte por sí sola en permiso para cambiar el sistema.

El vigía 24/7 y el mecanismo de actualización segura requieren una especificación, una política de autonomía y pruebas de ataques de cadena de suministro propias. Hoy son **requisitos pendientes**, no funciones implementadas. Su despliegue fuera del PC y cualquier costo necesitan la decisión explícita prevista para la continuidad híbrida.

## Topología y responsabilidades

- Un **coordinador persistente** fuera del PC es la autoridad de identidad de tarea, secuencia de indicaciones, estado, checkpoints, asignaciones y auditoría. No ejecuta una instrucción del modelo por el hecho de recibirla.
- El **PC local** es un Worker reemplazable que se conecta hacia el coordinador, acredita su identidad y renueva una señal de disponibilidad con vencimiento. No se supone disponible por un estado antiguo ni por `READY` histórico.
- Los **Workers en la nube** pueden ejecutar sólo capacidades expresamente registradas y autorizadas para ese entorno. Su disponibilidad no equivale a acceso al PC, a sus secretos ni a sus archivos.
- Las interfaces local y móvil autenticadas abren la misma `task_id` y `conversation_id`; no crean una tarea nueva al cambiar de pantalla. Las nuevas indicaciones se agregan en orden durable y se someten a las mismas políticas, sin importar desde dónde se enviaron.

La **disponibilidad del PC** y la **presencia de Gonzalo** son señales distintas. El heartbeat del Worker informa si el PC puede ejecutar; no demuestra que Gonzalo esté frente a él. La detección de presencia en tiempo real mediante cámara, si Gonzalo la habilita, puede ayudar al traspaso de la sesión y ser un factor para confirmar una aprobación local. La cámara no se activa silenciosamente, no se transmite a la nube por defecto y su mera detección no concede permisos para acciones sensibles. Desde el celular, la identidad y las aprobaciones se verifican por el canal móvil; la ausencia ante la cámara tampoco equivale a autorización para trasladar datos privados o gastar.

El Control Plane conserva la separación `Need → Capability → Candidate Provider → Qualification → Authorization → Execution`. La salida de un modelo es dato o propuesta. La selección de un Worker o modelo no concede autorización para herramientas, MCP, shell, GUI ni gasto.

## Estado durable y transición entre entornos

Cada tarea tiene una identidad estable, una secuencia de eventos y un estado explícito. Los estados mínimos son `QUEUED`, `RUNNING`, `WAITING_FOR_LOCAL_WORKER`, `WAITING_FOR_AUTHORIZATION`, `COMPLETED` y `FAILED`; un diseño posterior puede refinarlos sin representar una espera como éxito. Cada paso indica la capacidad requerida, su ubicación permitida, clasificación de datos, resultado conocido y si tiene efectos externos.

Si Gonzalo se aleja pero el PC sigue disponible, el coordinador puede mantener allí el trabajo local ya autorizado y aceptar nuevas indicaciones móviles para la misma tarea. Cuando el PC deja de renovar su disponibilidad, el coordinador deja de asignarle pasos. Conserva los pasos locales pendientes con motivo de espera y permite que otros pasos independientes, elegibles para la nube, continúen. Las indicaciones enviadas desde el celular no fuerzan ejecución local ni cambian automáticamente la clasificación de datos. Al reconectarse el PC, el coordinador verifica identidad, versión/capacidad y vigencia de la asignación antes de entregar trabajo pendiente. La presencia detectada y una señal de vida no reanudan por sí solas un paso cuyo permiso, perfil o evidencia ya venció.

Las asignaciones usan leases y claves de idempotencia. Al vencer un lease, el coordinador primero determina si el resultado anterior es conocido. Una inferencia ya enviada con resultado incierto no se repite automáticamente; una acción con efecto externo tampoco, salvo garantía de idempotencia y autorización todavía vigente. Después de reiniciar el coordinador se reconstruye el estado a partir de hechos durables, no de memoria del proceso. Los eventos conservan orden y evitan que dos Workers publiquen terminalizaciones incompatibles de un mismo paso.

## Conversación, privacidad y costo

El historial que Gonzalo espera abrir remotamente debe persistirse fuera del PC **sólo en la medida autorizada para sincronizarse**. La identidad de conversación, estados y metadatos sanitizados pueden estar disponibles remotamente. Por defecto, contenido `PRIVATE` o `SECRET`, credenciales y datos locales no se copian a la nube para conseguir continuidad. Si un mensaje o paso necesita contenido local no sincronizado, la interfaz muestra una espera o una referencia censurada; no inventa contexto ni lo envía a un modelo remoto. La sincronización de contenido privado requerirá una política/grant verificable de V0.2-C, con alcance y revocación. `SECRET` nunca se envía a un modelo.

La nube no es gratuita por definición. Ningún componente crea una cuenta, habilita facturación, contrata alojamiento, aumenta un plan o cambia a un proveedor pagado sin presupuesto aprobado y control verificable. Hasta entonces, el diseño puede probarse con servicios simulados y despliegue local de laboratorio, pero no se presenta como continuidad 24/7 productiva.

## Relación con la selección de modelos de V0.2-B

La selección favorece el PC local cuando está disponible y satisface capacidad, privacidad y costo; no lo convierte en requisito para toda tarea. Primero excluye candidatos que incumplen capacidad requerida, clasificación, ubicación del paso, disponibilidad demostrada, modalidad de cobro o cuota. Entre los elegibles usa un orden determinista definido por configuración del operador, no por texto generado por el modelo. Estar lejos del PC no obliga a migrar un trabajo que puede continuar localmente bajo un permiso vigente. Si el PC está apagado, una tarea `PUBLIC` apta para la nube puede usar un modelo remoto `FREE` previamente configurado y con cuenta confirmada sin posibilidad de cargos; una tarea que necesita datos privados locales espera al PC. Un agotamiento de cuota gratuita no autoriza cambiar a `PAID`, `UNKNOWN` ni a remoto no permitido.

V0.2-B puede escoger otra opción elegible **antes de enviar contenido** cuando una comprobación previa demuestra indisponibilidad. Después de iniciar una invocación, timeout o resultado incierto, no hace fallback automático que duplique costo, auditoría o divulgación de datos. El servicio de V0.2-A sigue invocando un único destino efectivo y registrando sus hechos. V0.2-B registra además la decisión de selección y su motivo, sin prompt ni respuesta. La continuidad híbrida completa pertenece a un hito separado; el selector sólo debe recibir señales verificadas de ubicación/disponibilidad y no fingir que el coordinador en nube ya existe.

## Secuencia de entregas

1. V0.2-A: conexión neutral de un modelo seleccionado explícitamente. Su prueba local real no constituye continuidad en nube.
2. V0.2-B: selección y límites con ubicación/disponibilidad, privacidad, cuota y gasto cero por defecto; sin herramientas ni migración automática de contenido privado.
3. V0.2-C: autorización verificable para acciones, sincronización privada y eventual presupuesto explícito.
4. Continuidad híbrida: coordinador durable, acceso remoto a la misma tarea, Workers con disponibilidad vencible, suspensión y reanudación segura. Requiere una decisión separada de alojamiento antes de prometer operación con el PC apagado.
5. Vigía de seguridad y actualización segura: primero observación y registro, luego remediación autónoma sólo bajo política aprobada, y finalmente verificación de operación 24/7 fuera del PC. Es criterio de salida del producto completo.
6. Cliente MCP de sólo lectura, después de la autorización. A2A y servidor MCP siguen siendo posteriores.

Esta secuencia deja preparada la topología desde V0.2-B, sin adelantar permisos ni confundir un modelo remoto con un cerebro siempre activo.

## Criterios de salida para la continuidad híbrida

- Con el PC desconectado, una indicación remota se agrega a la misma conversación y conserva su orden tras reiniciar el coordinador.
- Con el PC encendido y Gonzalo fuera, la misma tarea acepta indicaciones desde el celular y el Worker local continúa sólo los pasos autorizados; cambiar de pantalla no crea una tarea nueva.
- Presencia humana, disponibilidad del Worker y aprobación de una acción se prueban como señales separadas. La cámara requiere activación de Gonzalo y nunca concede autorización por sí sola.
- Un paso elegible para la nube continúa; uno que necesita el PC informa `WAITING_FOR_LOCAL_WORKER` y no ejecuta un sustituto remoto no autorizado.
- Al volver el PC, la asignación se revalida y el paso pendiente se reanuda una sola vez; leases vencidos o Workers obsoletos no publican resultados tardíos.
- Una caída después de iniciar inferencia o una acción deja un resultado incierto visible y no provoca repetición automática.
- Contenido privado no autorizado y secretos no aparecen en sincronización, auditoría ni llamadas remotas. No hay gasto automático.
- La misma tarea puede consultarse desde dos dispositivos sin bifurcar su identidad ni perder indicaciones.
- Las pruebas de desconexión, reconexión, reinicio y contención usan dobles y, para afirmar funcionamiento real, un coordinador y almacenamiento persistente desplegados en un entorno elegido expresamente.

## Fuera de alcance de este documento

No elige proveedor de nube, precio, cuenta, interfaz móvil concreta ni tecnología de transporte; tampoco implementa MCP, A2A, ejecución de herramientas o sincronización privada. Esas decisiones necesitan planes y verificaciones separados. Ninguna migración ni código productivo se desprende automáticamente de aprobar este texto.
