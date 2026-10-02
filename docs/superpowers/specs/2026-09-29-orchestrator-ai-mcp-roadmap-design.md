# Orchestrator — decisión de diseño para modelos de IA y MCP

**Estado:** aprobado por Gonzalo el 29-09-2026 como dirección arquitectónica para la versión posterior a V0.1-C. Este documento no amplía V0.1-C ni autoriza implementación antes de su cierre y de un plan específico.

**Ampliación propuesta para revisión escrita (01-10-2026):** Gonzalo reafirmó la dirección local habitual con cerebro independiente del PC: la misma tarea debe poder seguir desde el celular mientras el PC permanece encendido o apagado. El diseño detallado está en [continuidad híbrida](2026-10-01-orchestrator-hybrid-continuity-design.md). Esta ampliación no autoriza alojamiento ni gasto.

## Intención acordada

«IAs sin restricciones» significa que Gonzalo puede elegir modelos y proveedores, incluidos modelos permisivos que no rechacen solicitudes únicamente por las políticas de copyright del proveedor. No significa que el modelo obtenga autoridad para actuar, aprobar sus propias acciones, usar secretos o gastar dinero. Esas decisiones siguen bajo control de Orchestrator y del usuario.

Orchestrator no debe imponer en su núcleo un veto genérico adicional que anule la elección de un modelo permisivo. Tampoco puede garantizar que todo proveedor acepte toda solicitud: cada servicio conserva sus condiciones y cada modelo su licencia. Elegir un modelo no determina los derechos sobre el contenido utilizado o generado.

## Límite de V0.1-C

V0.1-C se cierra con su alcance actual: persistencia operacional, qualification, readiness y READY gate. No incorpora routing de modelos, ejecución de agentes, cliente o servidor MCP, A2A, control del computador ni autorización general. `READY` indica preparación operacional; no equivale a permiso para ejecutar una acción.

La compatibilidad futura no debe romper la separación `Need → Capability → Candidate Provider → Qualification → Authorization → Execution`. La salida de un modelo es una propuesta o dato, nunca una autorización.

## Siguiente versión: pasos separados

1. **Conexión de modelos sin herramientas.** Un contrato de solicitud y respuesta independiente del proveedor, con un adaptador local/autohospedado y otro remoto. El usuario puede seleccionar un modelo permisivo. La primera capacidad es texto/inferencia, sin acceso del modelo a shell, archivos, GUI o herramientas. Registrar elección, versión, uso, errores y costo estimado sin exponer datos privados.
2. **Selección y límites.** Elegir entre modelos por capacidad, ubicación permitida del trabajo, privacidad, disponibilidad verificada del PC/nube, cuota y costo. Se favorece el PC local cuando sea apropiado, incluso si Gonzalo dirige la tarea desde el celular; el trabajo apto para nube puede continuar cuando el PC está apagado, pero el que necesita datos o capacidades locales espera. Un fallback sólo puede usarse antes de enviar contenido y si respeta todos los límites. No cambiar a un proveedor pagado o remoto no autorizado sólo porque se agotó uno gratuito.
3. **Herramientas y autorización.** Definir identidad, operación, recurso, alcance, vigencia, revocación, auditoría e idempotencia antes de ejecutar acciones propuestas por una IA. La primera prueba debe ser una acción local de sólo lectura. Una autorización temporal de alcance limitado se concede explícitamente y puede revocarse; no nace del texto del modelo.
4. **Continuidad híbrida.** Un coordinador persistente fuera del PC conserva tareas y conversaciones. Gonzalo puede dar indicaciones a la misma tarea desde el celular; el PC disponible sigue haciendo trabajo local autorizado aunque Gonzalo esté fuera. Si se apaga, las tareas aptas para nube continúan y los pasos que necesitan el PC se suspenden y revalidan al reconectarlo. Disponibilidad del PC, presencia de Gonzalo detectada con cámara activada voluntariamente y autorización de acciones son señales distintas. Elegir alojamiento y presupuesto requiere aprobación separada; una prueba local no demuestra operación 24/7.
5. **Orchestrator como cliente MCP.** Tras autorización y continuidad, conectar primero una herramienta externa de documentación/búsqueda de sólo lectura. Descubrir una herramienta no la califica ni la autoriza. Mantener timeout, límites, auditoría y revocación en Orchestrator.
6. **Integraciones posteriores.** A2A como adaptador para agentes remotos con tareas acotadas. Orchestrator como servidor MCP sólo cuando exista identidad y autorización para clientes externos; comenzar con consultas de estado de sólo lectura.

MCP usado por los asistentes que desarrollan Orchestrator es una decisión distinta y opcional. No se necesita ahora; si surge una duda técnica de versión, podría usarse una fuente documental de sólo lectura, sin secretos ni ejecución.

## Políticas iniciales aprobadas

- **Privacidad:** datos privados permanecen locales por defecto; enviarlos a un proveedor remoto requiere una política o aprobación explícita. Nunca pasar valores de secretos al modelo por conveniencia.
- **Costo:** priorizar opciones gratuitas, con techo monetario duro. Sin activación ni fallback pagado hasta que Gonzalo apruebe un presupuesto concreto.
- **Acciones:** aprobación humana para acciones sensibles. Se podrán conceder permisos temporales explícitos por operación y recurso, con expiración y revocación. Ningún modelo se autoautoriza.
- **Errores:** una llamada de inferencia puede reintentarse dentro de la política; una acción con efecto externo no se repite automáticamente tras un resultado incierto sin garantía de idempotencia.

Gonzalo confirmó el significado de «sin restricciones» y la ausencia de permisos automáticos. Al aprobar esta dirección, adoptó privacidad local por defecto y cero gasto automático como valores iniciales; cada implementación deberá ofrecer controles comprensibles para cambiarlos explícitamente.

## Criterios de salida del primer paso

- La misma solicitud funciona con dos adaptadores de distinto proveedor, uno local/autohospedado y uno remoto, sin tipos específicos de proveedor en el núcleo.
- La selección inicial es explícita, sin fallback automático. Se prueban timeout, indisponibilidad, reporte de uso y costo, y rechazo de envío remoto de datos privados sin autorización. Routing, fallback y límites de cuota entre proveedores pertenecen al segundo paso.
- El modelo puede responder, pero no invocar herramientas ni modificar el sistema.
- Un modelo permisivo puede ser seleccionado por el usuario sin que Orchestrator le añada un bloqueo genérico de copyright; se muestran de forma fiel las condiciones del modelo/proveedor cuando correspondan.

## Detalles pendientes para los planes de cada fase

1. Cómo se presenta y registra la aprobación para enviar datos privados a un proveedor remoto.
2. Cómo se fija y revoca un techo monetario explícito antes de habilitar un proveedor pagado.
3. Al diseñar herramientas, qué acciones permiten permisos temporales y cuáles siempre requieren aprobación individual.

Referencias de contexto: diseño vigente de V0.1-C; conversación arquitectónica «GONZALINNI EXPERIENCE» del 29-09-2026; [documentación oficial de licencias de modelos](https://huggingface.co/docs/hub/repositories-licenses); [especificación oficial de MCP](https://blog.modelcontextprotocol.io/posts/2026-07-28/).
