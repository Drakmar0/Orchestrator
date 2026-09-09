# Plan de implementación — Orchestrator V0.1-A Foundation Kernel

> Para la ejecución se seguirá TDD: prueba que falla → implementación mínima → prueba que pasa → verificación → commit.

## Objetivo

Construir el primer núcleo ejecutable y verificable de Orchestrator.

V0.1-A establecerá la fundación técnica, pero tendrá prohibido declarar el sistema como READY.

## Arquitectura

Modelo inicial:

Modular Monolith + Decoupled Workers

Flujo fundamental:

Cognitive Plane → propone  
Control Plane → autoriza  
Execution Plane → ejecuta  
Observation Plane → verifica

El Cognitive Plane nunca podrá autoautorizarse.

## Stack

- Python 3.14.x
- Pydantic 2.13.5
- pytest 9.1.1
- logging estándar de Python
- Git
- PowerShell
- VS Code

## Especificación

docs/superpowers/specs/2026-09-09-orchestrator-v0.1-foundation-design.md

## Restricciones globales

- Provider-neutral.
- Model-neutral.
- Tool-neutral.
- Agent-neutral.
- Worker-neutral.
- Capability-first.
- Least privilege.
- Provenance everywhere.
- Explicit uncertainty.
- Event-driven integration.
- No circular imports.
- Contracts before implementations.
- TDD para comportamiento ejecutable.
- READY requiere verificación.
- V0.1-A no puede declarar READY.
- Sin PostgreSQL todavía.
- Sin Docker todavía.
- Sin FastAPI todavía.
- Sin Computer Use todavía.
- Sin agentes autónomos todavía.
- Sin autoevolución todavía.

---

# Tarea 1 — Fundación del proyecto Python

## Archivos

Crear:

- pyproject.toml
- README.md
- .env.example
- src/orchestrator/__init__.py
- tests/test_package.py

## Ciclo TDD

1. Crear primero tests/test_package.py:

~~~python
import orchestrator


def test_package_version() -> None:
    assert orchestrator.__version__ == "0.1.0"
~~~

2. Ejecutar y confirmar que falla:

    python -m pytest tests/test_package.py -v

3. Crear src/orchestrator/__init__.py:

~~~python
__version__ = "0.1.0"
~~~

4. Crear pyproject.toml:

~~~toml
[build-system]
requires = ["setuptools>=80"]
build-backend = "setuptools.build_meta"

[project]
name = "orchestrator-ai"
version = "0.1.0"
description = "Sistema cognitivo de orquestación de IA independiente de proveedores"
requires-python = ">=3.14,<3.15"
dependencies = [
    "pydantic==2.13.5",
]

[project.optional-dependencies]
dev = [
    "pytest==9.1.1",
]

[tool.setuptools.packages.find]
where = ["src"]

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-ra"
~~~

5. Instalar el paquete de desarrollo:

    python -m pip install -e ".[dev]"

6. Ejecutar:

    python -m pytest -v

7. Commit:

    git add pyproject.toml README.md .env.example src tests
    git commit -m "build: establish Python project foundation"

---

# Tarea 2 — Contratos base del sistema

## Archivos

Crear:

- src/orchestrator/contracts/__init__.py
- src/orchestrator/contracts/system.py
- tests/contracts/test_system.py

## Interfaces producidas

- SystemState
- HealthState

## Ciclo TDD

1. Crear pruebas que exijan los estados:

    CREATED
    INITIALIZING
    DEGRADED
    READY
    FAILED
    RECOVERING
    MAINTENANCE
    LOCKED

2. Crear HealthState:

    HEALTHY
    WARNING
    DEGRADED
    RECOVERING
    CRITICAL

3. Implementar ambos mediante enum.StrEnum.

4. Ejecutar:

    python -m pytest tests/contracts/test_system.py -v
    python -m pytest -v

5. Commit:

    git add src/orchestrator/contracts tests/contracts
    git commit -m "feat: define foundational system contracts"

---

# Tarea 3 — Contratos de identidad y eventos

## Archivos

Crear:

- src/orchestrator/contracts/base.py
- src/orchestrator/contracts/identity.py
- src/orchestrator/contracts/events.py
- tests/contracts/test_identity.py
- tests/contracts/test_events.py

## Modelo contractual base

~~~python
from pydantic import BaseModel, ConfigDict


class ContractModel(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
    )
~~~

## IdentityType

Debe incluir:

- SYSTEM
- USER
- WORKER
- AGENT
- PROVIDER
- TOOL
- MODEL
- SERVICE
- DEVICE
- EXTERNAL_ENTITY

## Identity

Campos mínimos:

- identity_id
- identity_type
- name
- owner
- origin
- trust_level
- status
- provenance

## Event

Campos mínimos:

- event_id
- event_type
- timestamp
- source
- payload
- correlation_id
- causation_id
- priority
- provenance

## Pruebas obligatorias

- UUID válido.
- timestamp con zona horaria.
- contratos inmutables.
- campos desconocidos rechazados.
- correlation_id preservado.
- causation_id preservado.
- provenance obligatorio.

## Verificación

    python -m pytest tests/contracts -v
    python -m pytest -v

## Commit

    git add src/orchestrator/contracts tests/contracts
    git commit -m "feat: add identity and event contracts"

---

# Tarea 4 — Logging estructurado

## Archivos

Crear:

- src/orchestrator/observability/__init__.py
- src/orchestrator/observability/logging.py
- tests/observability/test_logging.py

## Campos mínimos

- timestamp
- level
- logger
- message
- component
- correlation_id
- event

## Reglas

- JSON válido.
- timestamp UTC.
- correlation_id propagable.
- no registrar secretos.
- no volcar variables de entorno completas.

## Verificación

    python -m pytest tests/observability/test_logging.py -v
    python -m pytest -v

## Commit

    git add src/orchestrator/observability tests/observability
    git commit -m "feat: add structured observability logging"

---

# Tarea 5 — Event Bus

## Archivos

Crear:

- src/orchestrator/infrastructure/__init__.py
- src/orchestrator/infrastructure/events/__init__.py
- src/orchestrator/infrastructure/events/bus.py
- tests/infrastructure/events/test_bus.py

## Interfaz

~~~python
from collections.abc import Awaitable, Callable

from orchestrator.contracts.events import Event


EventHandler = Callable[[Event], Awaitable[None]]


class EventBus:
    async def subscribe(
        self,
        event_type: str,
        handler: EventHandler,
    ) -> None:
        ...

    async def publish(
        self,
        event: Event,
    ) -> None:
        ...
~~~

## Pruebas

- subscriber correcto recibe el evento.
- subscriber de otro tipo no lo recibe.
- múltiples subscribers funcionan.
- Event original no se modifica.
- errores no se convierten silenciosamente en éxito.

## Implementación V0.1-A

Event Bus asíncrono local en memoria.

No Kafka.  
No RabbitMQ.  
No Redis.

## Verificación

    python -m pytest tests/infrastructure/events -v
    python -m pytest -v

## Commit

    git add src/orchestrator/infrastructure tests/infrastructure
    git commit -m "feat: add asynchronous event bus"

---

# Tarea 6 — Health System

## Archivos

Crear:

- src/orchestrator/observability/health.py
- tests/observability/test_health.py

## Interfaces

- HealthCheck
- HealthReport
- HealthRegistry

## Orden de severidad

HEALTHY  
WARNING  
DEGRADED  
RECOVERING  
CRITICAL

## Reglas

- el estado agregado refleja el peor estado relevante;
- un registro vacío no puede afirmar HEALTHY;
- el resultado debe ser determinista.

## Pruebas

- healthy.
- warning.
- degraded.
- recovering.
- critical.
- combinación de componentes.
- registro vacío.
- actualización de componente.

## Verificación

    python -m pytest tests/observability/test_health.py -v
    python -m pytest -v

## Commit

    git add src/orchestrator/observability tests/observability
    git commit -m "feat: add health monitoring foundation"

---

# Tarea 7 — Bootstrap Runtime

## Archivos

Crear:

- src/orchestrator/runtime/__init__.py
- src/orchestrator/runtime/bootstrap.py
- tests/runtime/test_bootstrap.py

## Interfaz principal

FoundationRuntime

## Estado inicial

CREATED → INITIALIZING

V0.1-A tiene prohibido alcanzar READY.

## Componentes inicializados

- logging
- EventBus
- HealthRegistry
- estado del sistema
- correlation_id de arranque

## Eventos mínimos

- system.bootstrap.started
- system.bootstrap.component_initialized
- system.bootstrap.degraded
- system.bootstrap.failed
- system.bootstrap.completed

## Reglas de fallo

Fallo crítico:

    FAILED

Fallo no crítico permitido:

    DEGRADED

Nunca:

    ERROR → SUCCESS silencioso

## Pruebas

- estado inicial CREATED.
- transición a INITIALIZING.
- correlation_id compartido.
- fallo crítico produce FAILED.
- fallo no crítico produce DEGRADED.
- READY no puede alcanzarse.
- eventos de bootstrap emitidos.

## Verificación

    python -m pytest tests/runtime -v
    python -m pytest -v

## Commit

    git add src/orchestrator/runtime tests/runtime
    git commit -m "feat: implement foundation bootstrap runtime"

---

# Puerta de cierre V0.1-A

Ejecutar:

    python -m pytest -v
    git status --short

Requisitos:

- cero pruebas fallidas;
- paquete importable;
- contratos válidos;
- logging estructurado operativo;
- Event Bus operativo;
- Health System operativo;
- bootstrap operativo;
- CREATED verificable;
- INITIALIZING verificable;
- READY inaccesible desde V0.1-A;
- árbol Git limpio tras el commit.

Solo entonces comenzará V0.1-B.

# V0.1-B — Local Runtime

Secuencia:

Configuration
→ System Identity
→ Security Foundation
→ Environment Discovery
→ Hardware Discovery
→ Software Discovery
→ Resource Discovery
→ Worker-001
→ Worker Health
→ Worker Capability Discovery

# V0.1-C — Operational Core

Secuencia:

Persistence Abstraction
→ PostgreSQL
→ Capability Registry
→ Capability Qualification
→ Integrated Verification
→ READY Gate
→ SYSTEM READY
