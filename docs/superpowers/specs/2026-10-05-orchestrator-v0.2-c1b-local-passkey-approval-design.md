# Orchestrator V0.2-C1b — aprobación local con clave de acceso

**Estado:** diseño escrito aprobado por Gonzalo el 06-10-2026 para preparar el plan de implementación. La dirección de clave de acceso y solicitud persistente fue aprobada el 05-10-2026. Este documento no autoriza despliegue remoto, gasto, sincronización privada ni ampliar las operaciones de C1.

## Propósito y resultado

El núcleo V0.2-C1 sólo acepta una prueba de aprobación producida por un `TrustedApprovalPort` y una identidad entregada por un host confiable. Sus pruebas usan dobles; hoy no existe un canal humano autenticado. C1b conectará ese límite a una sesión local real para que Gonzalo pueda revisar y aprobar **una lectura del estado de un Worker identificado**. La aprobación se hace mediante una clave de acceso del dispositivo, con verificación del usuario. Una ventana abierta, una sesión iniciada, la cámara o un modelo nunca equivalen a aprobar la acción.

Esta entrega sigue sin ser Orchestrator completo: no habilita shell, archivos, MCP, otras herramientas, sincronización, celular, presupuesto, ejecución autónoma general ni instalador.

## Enfoque elegido

Se descarta usar sólo la sesión desbloqueada de Windows o un botón de confirmación: ninguna demuestra un gesto fresco del titular para el recurso concreto. También se descarta introducir una contraseña propia de Orchestrator: añade almacenamiento y recuperación de secretos sin ventaja para esta fase. Se usa WebAuthn con clave de acceso y verificación de usuario, en una interfaz local de navegador. Windows Hello puede presentar biometría o PIN según la configuración del dispositivo; la clave privada no llega a Orchestrator. El servidor verifica la firma y conserva sólo la credencial pública y metadatos mínimos. La implementación empleará un verificador WebAuthn mantenido; no implementará criptografía FIDO a mano.

La interfaz local escucha sólo en loopback, usa el origen y RP ID `localhost`, valida `Host` y `Origin`, no habilita CORS y exige protección contra solicitudes cruzadas para operaciones de estado. `localhost` es un contexto potencialmente confiable bajo las reglas de [Secure Contexts](https://www.w3.org/TR/secure-contexts/); WebAuthn exige contexto seguro y verificación de desafío, origen, RP ID, firma y bandera de verificación de usuario según la [especificación W3C](https://www.w3.org/TR/webauthn-3/). El acceso remoto futuro usará un origen y registro de clave propios, vinculados a la misma identidad por una ceremonia autenticada; no se presume que la credencial local de `localhost` funcione en otro dominio.

## Alta de identidad y sesión

- En el primer arranque local, Orchestrator crea un código de alta de un solo uso, de corta vigencia, mostrado sólo en la consola o ventana local iniciadora. Sin ese código no se registra el primer actor. El código no se imprime en logs, URL, auditoría ni respuesta a un cliente remoto.
- El alta exige una ceremonia WebAuthn válida con verificación de usuario y crea un `actor_id` estable, una credencial pública y su identificador. El nombre de Windows, una salida de IA y la cámara no crean identidad.
- Las claves adicionales sólo se registran desde una sesión autenticada con una verificación fresca; su revocación invalida las sesiones afectadas. En el alta inicial se entrega una clave de recuperación aleatoria de al menos 128 bits, una sola vez y fuera de logs; sólo se conserva su verificador. Si se pierden todas las claves de acceso, la recuperación se inicia en la ventana local interactiva con esa clave. En una transacción revoca credenciales, sesiones y grants no consumidos del actor antes de permitir un nuevo registro y rota la clave de recuperación. Sin ella, no existe recuperación por prompt, cámara ni correo improvisado.
- Cada inicio de sesión verifica un desafío nuevo y de un solo uso. El servidor deriva `VerifiedActorContext(actor_id, session_id)` desde la credencial verificada y una sesión opaca de duración limitada. Ningún endpoint acepta `actor_id` o `session_id` proporcionados por el modelo como autoridad. Las cookies de sesión son `HttpOnly` y `SameSite=Strict`; se invalidan en cierre de sesión, revocación de credencial y vencimiento.

## Solicitud y confirmación de una acción

1. El host recibe una propuesta C1 cerrada: `WORKER_STATUS_READ`, ubicación `LOCAL` y un `worker_id` exacto. Una salida de modelo puede proponer esos datos, pero nunca una identidad o permiso.
2. El adaptador crea una solicitud durable de aprobación con `action_id` único, actor, sesión, operación, recurso, estado `PENDING` y vencimiento breve. La pantalla muestra esos cuatro datos y ofrece aprobar o denegar. No hay selección de otro Worker ni autorización comodín.
3. Aprobar requiere una nueva aserción WebAuthn con verificación de usuario. El desafío de un solo uso se asocia en el servidor a la solicitud exacta; se comprueban credencial, actor, sesión, origen, RP ID, firma, bandera UV, vigencia y estado pendiente. Una aserción repetida, de otra sesión o de otro recurso falla cerrada. Denegar, cerrar la ventana, vencer el plazo o perder la conexión no produce prueba.
4. Tras la confirmación válida, el adaptador construye una sola `ApprovalProof` con hora del servidor y datos coincidentes, y la entrega a `ActionAuthorizationService.request_grant`. El servicio existente vuelve a validar actor, sesión, acción, operación, recurso y edad de la prueba, y emite el grant durable de un uso. C1b no permite que el navegador ni el modelo construyan directamente un grant.
5. El puerto `TrustedApprovalPort.confirm` conserva su firma C1. El host lo ejecuta fuera del hilo de interfaz y espera un plazo acotado por la solicitud durable. Tras reinicio o timeout no reanuda ni ejecuta automáticamente la acción; la solicitud termina expirada y requiere una petición nueva. Un `action_id` no da lugar a dos pruebas ni a dos lecturas.

## Persistencia y límites de datos

PostgreSQL guarda actores locales, credenciales públicas, sesiones y solicitudes de aprobación en una migración posterior a C1. La transición `PENDING → APPROVED | DENIED | EXPIRED` es atómica; aprobación y consumo del desafío son únicos bajo concurrencia. Sólo la capa de autorización existente persiste grants y sus eventos. Las nuevas tablas no guardan clave privada, PIN, biometría, imagen de cámara, contraseña, prompt, respuesta del Worker ni aserción WebAuthn cruda. Los identificadores de credencial y los datos de sesión se protegen como metadatos sensibles; errores y logs públicos se sanitizan.

El servicio se mantiene cerrado cuando faltan PostgreSQL, reloj, verificador, sesión, autenticador o auditoría. Se limitan intentos y tamaños de entrada; ningún error de red o del navegador se transforma en aprobación. El host no expone la interfaz en LAN ni usa un túnel remoto para esta fase.

## Recuperación y experiencia

La pantalla distingue `PENDING`, aprobado, denegado, vencido y resultado incierto. Sólo comunica que el permiso fue emitido cuando el servicio lo confirmó; una pantalla de éxito no sustituye el evento durable. Si la lectura falla después de consumir el grant, muestra el error tipado y no reintenta con el mismo `action_id`. Si se perdió la sesión, solicita un nuevo ingreso y una nueva aprobación. La presencia mediante cámara será opcional en otro hito y jamás sustituirá la clave de acceso.

## Verificación exigida

- Registro inicial sin código, con código reutilizado/vencido o desde origen no local: denegado sin actor. Registro válido crea una sola credencial pública; agregar o revocar una segunda clave exige sesión y verificación frescas.
- Login con desafío repetido, firma inválida, origen/RP ID distinto, sin UV, credencial revocada o sesión vencida: denegado. Ningún dato del cliente se convierte por sí solo en `VerifiedActorContext`.
- Aprobación para otro `action_id`, Worker, sesión o actor, y dos confirmaciones concurrentes: cero grants adicionales. Cierre, rechazo, timeout, reinicio o caída de PostgreSQL fallan cerrados.
- Integración con el servicio C1 y PostgreSQL real: una confirmación válida permite una sola lectura del Worker exacto; la segunda devuelve resultado incierto sin releer. Auditoría, grant y nueva solicitud conservan su coherencia al fallar una etapa.
- Prueba de navegador en Windows con Windows Hello o clave de acceso equivalente, además de pruebas automatizadas con autenticador controlado. Confirmar que el servidor sólo escucha en loopback, que no aparecen secretos ni aserciones crudas en logs, y que la migración conserva una sola cabeza.

## Secuencia posterior

C1b sólo activa la aprobación humana para la lectura local de C1. C2 definirá permiso de sincronización `PRIVATE` a destino nombrado; C3, presupuesto explícito para `PAID`. El coordinador durable y la interfaz móvil vendrán después y deberán registrar una clave propia para el origen remoto, vinculada al mismo actor. MCP y herramientas generales necesitarán operaciones y permisos adicionales; este hito no las autoriza.

El **vigía de seguridad 24/7** acordado como objetivo del producto es un subsistema posterior y distinto de esta confirmación puntual. Deberá observar continuamente eventos de autorización, sesiones, Workers y ejecuciones, detectar situaciones anómalas, alertar y mantener los límites de seguridad aunque Gonzalo no esté frente al PC. Para funcionar con el PC apagado necesitará un componente desplegado fuera de él; el Worker local sólo aporta señales mientras esté disponible. C1b produce eventos verificables para ese vigía, pero no afirma que ya exista vigilancia continua ni que una clave de acceso por sí sola la proporcione. Su alcance, respuestas automáticas y alojamiento requieren diseño y verificación propios; el vigía nunca se autoautoriza ni habilita gasto.
