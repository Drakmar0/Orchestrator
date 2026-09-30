# Orchestrator V0.2-A — Model Fabric de texto

**Estado:** propuesta para revisión. Parte del [roadmap aprobado](2026-09-29-orchestrator-ai-mcp-roadmap-design.md) y no modifica el alcance cerrado de V0.1-C.

## Resultado buscado

Una solicitud de texto debe poder ejecutarse con un modelo local o uno remoto mediante el mismo contrato de dominio. El llamador elige expresamente proveedor y modelo en cada invocación. Orchestrator verifica privacidad y modalidad de cobro antes de cualquier conexión, conserva metadatos de la invocación sin guardar su contenido y devuelve una respuesta o un error tipado y sanitizado.

Esta fase prueba la **conexión neutral de modelos**, no un agente. La respuesta del modelo es dato: no concede permiso para usar herramientas, archivos, shell, GUI, MCP ni otras capacidades. `SystemState.READY` tampoco concede esos permisos.

## Alcance y fronteras

- V0.2-A incorpora sólo inferencia de texto, sin streaming, imágenes, audio, embeddings, tool calls, JSON schema impuesto al modelo ni memoria conversacional persistente.
- La selección de proveedor/modelo es explícita. Un fallo termina esa invocación: no hay ranking, routing, fallback ni reintento automático que pueda duplicar gasto o enviar datos a otro destino. Esas políticas pertenecen a V0.2-B.
- No se instala Ollama ni se descarga un modelo sin una instrucción separada del usuario. Para tratarlo como `LOCAL`, Orchestrator debe controlar el arranque de una instancia dedicada de Ollama con sus funciones de nube desactivadas; una instancia ajena que no pueda verificarse falla cerrada.
- El núcleo no contiene nombres, SDK, URL, credenciales ni respuestas HTTP de proveedores. Las credenciales se resuelven tarde en infraestructura mediante una referencia a secreto; nunca entran en contratos de solicitud, respuesta o auditoría.
- Una configuración de endpoint procede del operador, nunca del texto generado por un modelo ni de parámetros libres de la solicitud. El adaptador local acepta sólo loopback de forma predeterminada; el remoto exige HTTPS y no sigue redirecciones hacia otro destino.

## Contratos de dominio

Los contratos son inmutables y no exponen tipos HTTP. `ModelMessage` contiene `role` (`SYSTEM`, `USER` o `ASSISTANT`) y `content: str` no vacío. `ModelRequest` contiene `request_id: UUID`, una tupla no vacía de mensajes, `data_classification`, `temperature` opcional y `max_output_tokens` opcional positivo. La clasificación es obligatoria: omitirla no equivale a `PUBLIC`. No admite herramientas, funciones, rutas, adjuntos ni credenciales.

`ModelSelection` contiene exactamente `provider_id` y `model_id`. Se pasa separada de `ModelRequest` para que el mismo contenido y parámetros puedan probarse con dos adaptadores sin cambiar el contrato de inferencia. Un `ModelDescriptor` registrado por configuración declara los IDs, la localidad (`LOCAL` o `REMOTE`), la modalidad de cobro (`LOCAL`, `FREE`, `PAID` o `UNKNOWN`) y, cuando se conoce, una versión. Los endpoints y referencias de credenciales pertenecen sólo a la configuración de infraestructura.

`ModelResponse` contiene `request_id`, selección efectiva, texto de salida, motivo de fin normalizado, versión reportada si existe, `ModelUsage` y `CostEstimate`. Los tres contadores de uso (entrada, salida y total) son opcionales: ausencia no significa cero. El costo puede ser `PROVIDER_REPORTED`, `CONFIGURED_PRICE` o `NOT_AVAILABLE`, con importe y moneda sólo cuando hay una fuente verificable. V0.2-A no inventa un catálogo de precios ni presenta `0` por falta de información.

Los errores públicos tienen códigos cerrados para destino no configurado, indisponibilidad, timeout, autenticación, cuota, solicitud rechazada, respuesta inválida, fallo del proveedor, denegación de privacidad, denegación por cobro y fallo de auditoría. Los mensajes no incluyen prompt, respuesta cruda, cuerpo HTTP, URL con parámetros, cabeceras, credenciales ni texto de excepciones externas. Los adaptadores usan estado/código estructurado cuando exista; no infieren el tipo de error analizando el texto del proveedor.

## Política inicial de privacidad y costo

La clasificación inicial es `PUBLIC`, `INTERNAL`, `PRIVATE` o `SECRET`. Todo contenido sin clasificación explícita se rechaza. En V0.2-A, `PUBLIC` puede ir a un destino local o remoto; `INTERNAL` y `PRIVATE` quedan locales **sólo si se ha verificado que el servidor no puede delegar la inferencia a la nube**; `SECRET` no entra en ningún modelo. Esta interpretación conservadora hace que una etiqueta ambigua nunca active envío externo.

La modalidad `LOCAL` se permite sólo a un descriptor local. Un destino remoto debe estar configurado expresamente como `FREE`; `PAID` y `UNKNOWN` se deniegan antes de conectar. No existe un booleano de autorización en `ModelRequest`: cualquier llamador podría asignarlo sin demostrar aprobación humana. Envío remoto de datos no públicos y pagos quedan para una fase con identidad del aprobador, alcance, vigencia, presupuesto verificable y auditoría. No se activa facturación ni se cambia de proveedor por agotamiento de cuota.

La etiqueta `FREE` es una declaración de configuración que Orchestrator puede hacer cumplir, no una garantía sobre decisiones futuras del proveedor. La integración real con un servicio remoto queda deshabilitada hasta que Gonzalo elija un endpoint y confirme que su cuenta no puede generar cargos; las pruebas del protocolo remoto usan un servidor HTTP simulado. La implementación no debe crear cuentas ni agregar métodos de pago.

## Servicio y adaptadores

`ModelInvocationService.invoke(request: ModelRequest, selection: ModelSelection) -> ModelResponse` consulta un registro explícito de descriptores/adaptadores, ejecuta la política anterior y llama a **un solo** `ModelProviderPort`. La política se verifica antes de resolver secretos, abrir sockets o emitir el contenido. El servicio no transforma texto de respuesta en comandos o decisiones de autorización.

El primer adaptador local usa la API HTTP de chat de Ollama, sin SDK específico, con streaming desactivado y sólo mensajes de texto. **Loopback no demuestra localidad:** Ollama también admite modelos `:cloud` a través de esa API. La instancia dedicada se inicia con `OLLAMA_NO_CLOUD=1`, sin `OLLAMA_DEBUG_LOG_REQUESTS`, y rechaza identificadores cloud; si no se puede probar esa configuración y que el modelo está instalado localmente, no se envía el contenido. No se descarga ningún modelo durante la invocación. El adaptador remoto implementa el subconjunto de texto de Chat Completions compatible con OpenAI, sin SDK específico de proveedor. Ambos usan un transporte HTTP inyectable, timeout finito, tamaño máximo de respuesta, redirecciones desactivadas y validación estricta de respuestas. Una respuesta con tool calls, modalidad no textual o estructura inesperada falla cerrada; nunca se ejecuta una llamada propuesta por el modelo. El plan de implementación fijará versiones y dependencia HTTP después de verificar compatibilidad con Python 3.14.

## Registro de invocaciones

Un `ModelInvocationRecord` separado de `OperationalAuditRecord` conserva sólo `request_id`, selección, localidad, clasificación, versión disponible, marcas temporales UTC inyectadas, estado/código final, contadores reportados y estado/fuente del costo. No guarda mensajes, salida, secreto, cabeceras, cuerpo HTTP ni trazas del proveedor. El almacenamiento es append-only y duradero, con una migración nueva posterior al head actual de Alembic; no se alteran migraciones de V0.1-C.

Una denegación de política genera un único hecho `DENIED` y no abre conexión. Para una invocación admitida, antes de salir a la red se persiste una marca de inicio; después se persiste el resultado o fallo como segundo hecho. No se mantiene una transacción abierta durante la inferencia. Si falla el registro inicial, no se invoca el proveedor. Si la llamada concluye pero falla el registro terminal, se devuelve un error sanitizado de auditoría y **no** se repite la llamada; el inicio conservado indica resultado desconocido. No hay reconciliación ni retry automático en esta fase.

## Criterios de salida verificables

1. El mismo `ModelRequest` se acepta por ambos adaptadores con selecciones explícitas, y sus respuestas se normalizan sin tipos de proveedor en el núcleo. Tests de contrato usan dobles HTTP; una prueba local real con Ollama es opcional hasta contar con servidor/modelo instalado, y una prueba remota real exige la configuración gratuita confirmada por Gonzalo.
2. `INTERNAL`/`PRIVATE` hacia remoto, `SECRET` hacia cualquier destino y `PAID`/`UNKNOWN` se rechazan **antes** de resolver credenciales o hacer red. `PUBLIC` remoto y datos no secretos locales pasan la política. No existe fallback.
3. Timeout, indisponibilidad, autenticación, cuota, 5xx, cuerpo malformado, salida no textual y tool calls se traducen en errores tipados y sanitizados. Ninguno genera ejecución de herramientas.
4. La auditoría durable conserva inicio y final sin contenidos sensibles. Una caída entre ambos deja un inicio pendiente; un fallo de auditoría inicial bloquea la red y uno terminal no repite la inferencia.
5. Uso y costo ausentes se representan como desconocidos. No hay precios inventados ni gasto automático.
6. La suite existente V0.1-A/B/C permanece verde. Una inspección de superficie confirma que V0.2-A no añade cliente/servidor MCP, agente, shell, GUI, routing o autorización general.

## Fuera de alcance posterior

V0.2-B decidirá routing, cuotas y fallback con límites duros. V0.2-C definirá grants verificables para datos privados, gasto y acciones propuestas por modelos. Sólo después llegará Orchestrator como cliente MCP; el servidor MCP y A2A son posteriores. La elección de un modelo más permisivo se mantiene libre dentro de la política de localidad y costo; Orchestrator no agrega un veto genérico de copyright, y la licencia y condiciones del proveedor siguen aplicando.

## Referencias técnicas

- [Roadmap arquitectónico aprobado](2026-09-29-orchestrator-ai-mcp-roadmap-design.md).
- [API oficial de chat de Ollama](https://docs.ollama.com/api/chat): endpoint, respuesta y contadores reportados.
- [Modelos cloud de Ollama](https://ollama.com/blog/cloud-models) y [configuración `OLLAMA_NO_CLOUD`](https://github.com/ollama/ollama/blob/main/envconfig/config.go): el servidor local puede delegar a nube y debe impedirse en un destino clasificado `LOCAL`.
- [Servidor Chat Completions compatible de vLLM](https://docs.vllm.ai/en/latest/serving/online_serving/openai_compatible_server/): ejemplo de compatibilidad de protocolo; no convierte a vLLM en dependencia de V0.2-A.
