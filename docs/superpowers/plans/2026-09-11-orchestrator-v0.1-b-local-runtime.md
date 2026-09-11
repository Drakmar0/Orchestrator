# Orchestrator V0.1-B Local Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a persistent, evidence-backed local runtime that discovers and registers the Windows host as an idempotent Worker without granting authorization or reaching `READY`.

**Architecture:** Domain contracts remain provider and platform neutral. Configuration, identity, discovery, worker continuity, health, capabilities, and bootstrap orchestration depend on ports; JSON persistence and Windows collectors are adapters. Every boot produces immutable snapshots and correlated events while persistent system and worker identifiers survive across boots.

**Tech Stack:** Python 3.14.x, Pydantic 2.13.5, pytest 9.1.1, Python standard library, PowerShell read-only discovery, Git on Windows.

**Spec:** `docs/superpowers/specs/2026-09-11-orchestrator-v0.1-b-local-runtime-design.md`

## Global Constraints

- Start from `c8f110e` on `feature/v0.1-b-local-runtime`; never implement on `main`.
- `READY` is prohibited throughout V0.1-B.
- System identity and Worker identity remain distinct and persistent.
- Trust never implies authorization.
- Capability observations never use `AUTHORIZED` or `EXECUTED` states.
- Discovery is read-only and platform dependencies stay behind adapters.
- Host data is untrusted, bounded, normalized, validated, and linked to provenance.
- Contracts and snapshots are immutable and reject unknown fields.
- Worker registration is idempotent across boots and tolerant of hardware changes.
- Identity corruption fails closed and never regenerates automatically.
- No secrets, complete environment dumps, personal files, arbitrary shell, elevation, PostgreSQL, Computer Use, autonomous execution, or plugin fabric.
- Preserve V0.1-A event correlation and causation behavior.
- Use TDD for every executable behavior and commit each completed task independently.

---

### Task 1: Local Runtime Domain Contracts

**Files:**
- Create: `src/orchestrator/contracts/security.py`
- Create: `src/orchestrator/contracts/discovery.py`
- Create: `src/orchestrator/contracts/workers.py`
- Create: `src/orchestrator/contracts/capabilities.py`
- Create: `tests/contracts/test_local_runtime.py`

**Interfaces:**
- Consumes: `ContractModel`, `Identity`, `HealthState`.
- Produces: `TrustState`, `SecurityContext`, `DiscoveryEvidence`, all discovery snapshots, `Worker`, `WorkerType`, `WorkerStatus`, `CapabilityObservation`, `CapabilityState`, `LocalRuntimeSnapshot`.

- [ ] **Step 1: Prepare the worktree environment**

Run:

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q
```

Expected: `49 passed` before adding V0.1-B code.

- [ ] **Step 2: Write contract tests first**

Create tests that instantiate the final public contracts and assert their invariants:

```python
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from orchestrator.contracts.capabilities import CapabilityObservation, CapabilityState
from orchestrator.contracts.discovery import DiscoveryEvidence, EnvironmentSnapshot
from orchestrator.contracts.identity import Identity, IdentityType
from orchestrator.contracts.security import SecurityContext, TrustState
from orchestrator.contracts.system import HealthState
from orchestrator.contracts.workers import Worker, WorkerStatus, WorkerType


def evidence() -> DiscoveryEvidence:
    return DiscoveryEvidence(
        source="platform.system",
        collector="environment",
        timestamp=datetime.now(timezone.utc),
        method="stdlib",
        confidence=1.0,
        normalized_value="Windows",
    )


def test_local_runtime_contracts_are_immutable_and_distinguish_identity() -> None:
    system_id = uuid4()
    worker_identity = Identity(
        identity_type=IdentityType.WORKER,
        name="Worker-001",
        owner=str(system_id),
        origin="local",
        trust_level=50,
        status="ACTIVE",
        provenance={"source": "worker_registry"},
    )
    worker = Worker(
        worker_id=uuid4(),
        system_identity_id=system_id,
        identity=worker_identity,
        worker_type=WorkerType.LOCAL_MACHINE,
        status=WorkerStatus.ACTIVE,
        trust_state=TrustState.UNVERIFIED,
        health=HealthState.HEALTHY,
        fingerprint="sha256:abc",
        inventory_reference="snapshot:inventory",
        resources_reference="snapshot:resources",
        capability_observations=(),
        observed_at=datetime.now(timezone.utc),
        provenance={"source": "worker_registry"},
    )
    assert worker.identity.identity_id != worker.system_identity_id
    with pytest.raises(ValidationError):
        worker.status = WorkerStatus.LOCKED


def test_capability_state_cannot_express_authorization() -> None:
    assert set(CapabilityState) == {
        CapabilityState.OBSERVED,
        CapabilityState.UNAVAILABLE,
        CapabilityState.DEGRADED,
        CapabilityState.UNSUPPORTED,
    }


def test_evidence_requires_aware_time_and_bounded_confidence() -> None:
    with pytest.raises(ValidationError):
        DiscoveryEvidence(
            source="test",
            collector="test",
            timestamp=datetime.now(),
            method="fake",
            confidence=1.1,
            normalized_value="value",
        )
```

- [ ] **Step 3: Run RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_local_runtime.py -v
```

Expected: collection fails because the V0.1-B contract modules do not exist.

- [ ] **Step 4: Add minimal immutable contracts**

Use `StrEnum`, aware-datetime validators, tuples instead of mutable collections, and `Field(ge=0, le=1)` for evidence confidence. Define these exact public shapes:

```python
class TrustState(StrEnum):
    UNVERIFIED = "UNVERIFIED"
    VERIFIED = "VERIFIED"
    DEGRADED = "DEGRADED"
    REVOKED = "REVOKED"


class SecurityContext(ContractModel):
    trust_state: TrustState
    identity_integrity: bool
    provenance: dict[str, object]


class DiscoveryEvidence(ContractModel):
    source: str
    collector: str
    timestamp: datetime
    method: str
    confidence: float = Field(ge=0.0, le=1.0)
    normalized_value: object
    raw_reference: str | None = None
```

Define normalized records `StorageDevice`, `Accelerator`, `SoftwareProduct`, and `RuntimeObservation`. Define `EnvironmentSnapshot`, `HardwareSnapshot`, `SoftwareSnapshot`, `RuntimeSnapshot`, and `ResourceSnapshot`, each with `collected_at` and `evidence: tuple[DiscoveryEvidence, ...]`. Define:

```python
class CapabilityState(StrEnum):
    OBSERVED = "OBSERVED"
    UNAVAILABLE = "UNAVAILABLE"
    DEGRADED = "DEGRADED"
    UNSUPPORTED = "UNSUPPORTED"


class CapabilityObservation(ContractModel):
    capability: str
    state: CapabilityState
    observed_at: datetime
    evidence: tuple[DiscoveryEvidence, ...]


class WorkerType(StrEnum):
    LOCAL_MACHINE = "LOCAL_MACHINE"


class WorkerStatus(StrEnum):
    ACTIVE = "ACTIVE"
    DEGRADED = "DEGRADED"
    LOCKED = "LOCKED"


class Worker(ContractModel):
    worker_id: UUID
    system_identity_id: UUID
    identity: Identity
    worker_type: WorkerType
    status: WorkerStatus
    trust_state: TrustState
    health: HealthState
    fingerprint: str
    inventory_reference: str
    resources_reference: str
    capability_observations: tuple[CapabilityObservation, ...]
    observed_at: datetime
    provenance: dict[str, object]
```

Define `LocalRuntimeSnapshot` with system identity, Worker, all five discovery snapshots, `SecurityContext`, health, capabilities, evidence, and `created_at`.

- [ ] **Step 5: Run GREEN and regression suite**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_local_runtime.py -v
.\.venv\Scripts\python.exe -m pytest -q
```

Expected: contract tests pass and all prior tests remain green.

- [ ] **Step 6: Commit**

```powershell
git add src/orchestrator/contracts tests/contracts/test_local_runtime.py
git diff --cached --check
git commit -m "feat: define local runtime contracts"
```

---

### Task 2: Typed Configuration Loading

**Files:**
- Create: `src/orchestrator/config/__init__.py`
- Create: `src/orchestrator/config/models.py`
- Create: `src/orchestrator/config/loader.py`
- Create: `tests/config/test_loader.py`

**Interfaces:**
- Consumes: Pydantic validation and filesystem paths.
- Produces: `SystemConfig`, `DiscoveryConfig`, `SecurityConfig`, `WorkerConfig`, `RuntimeConfig`, `load_runtime_config()`.

- [ ] **Step 1: Write precedence, allowlist, immutability, and invalid-input tests**

```python
def test_configuration_precedence_and_environment_allowlist(tmp_path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"worker":{"display_name":"From file"}}', encoding="utf-8")
    config = load_runtime_config(
        config_path=path,
        environ={
            "ORCHESTRATOR_WORKER_NAME": "From environment",
            "UNRELATED_SECRET": "must-not-appear",
        },
        overrides={"worker": {"display_name": "From runtime"}},
    )
    assert config.worker.display_name == "From runtime"
    assert "UNRELATED_SECRET" not in config.model_dump_json()


def test_invalid_configuration_fails_closed(tmp_path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"discovery":{"timeout_seconds":0}}', encoding="utf-8")
    with pytest.raises(ConfigurationError):
        load_runtime_config(config_path=path, environ={}, overrides={})
```

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\config\test_loader.py -v
```

Expected: import failure for `orchestrator.config`.

- [ ] **Step 3: Implement exact configuration models and merge order**

```python
class SystemConfig(ContractModel):
    name: str = "Orchestrator"
    owner: str = "local-user"
    schema_version: int = 1


class DiscoveryConfig(ContractModel):
    enabled_collectors: tuple[str, ...] = (
        "environment", "hardware", "software", "runtime", "resources"
    )
    timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    max_output_chars: int = Field(default=65536, ge=1024, le=1048576)


class SecurityConfig(ContractModel):
    identity_corruption_state: Literal["LOCKED", "FAILED"] = "LOCKED"


class WorkerConfig(ContractModel):
    display_name: str = Field(default="Worker-001", min_length=1, max_length=128)
    worker_type: Literal["LOCAL_MACHINE"] = "LOCAL_MACHINE"


class RuntimeConfig(ContractModel):
    state_directory: Path = Path("data/runtime")
    system: SystemConfig = SystemConfig()
    discovery: DiscoveryConfig = DiscoveryConfig()
    security: SecurityConfig = SecurityConfig()
    worker: WorkerConfig = WorkerConfig()
```

`load_runtime_config()` reads at most one UTF-8 JSON object, maps only `ORCHESTRATOR_STATE_DIR`, `ORCHESTRATOR_WORKER_NAME`, `ORCHESTRATOR_DISCOVERY_TIMEOUT_SECONDS`, and `ORCHESTRATOR_DISCOVERY_MAX_OUTPUT_CHARS`, recursively merges sources in the specified order, and wraps JSON, I/O, and validation failures in `ConfigurationError` without embedding file content or environment values.

- [ ] **Step 4: Run GREEN and suite**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\config\test_loader.py -v
.\.venv\Scripts\python.exe -m pytest -q
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/config tests/config
git diff --cached --check
git commit -m "feat: load validated local runtime configuration"
```

---

### Task 3: Atomic Persistence and System Identity Integrity

**Files:**
- Create: `src/orchestrator/infrastructure/persistence/__init__.py`
- Create: `src/orchestrator/infrastructure/persistence/atomic_json.py`
- Create: `src/orchestrator/infrastructure/persistence/identity.py`
- Create: `tests/infrastructure/persistence/test_identity.py`

**Interfaces:**
- Consumes: `RuntimeConfig`, `Identity`, `IdentityType`.
- Produces: `AtomicJsonStore`, `SystemIdentityRepository.load_or_create()`, `IdentityIntegrityError`.

- [ ] **Step 1: Write first-boot, later-boot, atomic-write, and corruption tests**

```python
def test_system_identity_is_reused_across_repository_instances(tmp_path) -> None:
    path = tmp_path / "system-identity.json"
    first = SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")
    second = SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")
    assert first.identity_id == second.identity_id
    assert first.identity_type is IdentityType.SYSTEM


def test_corrupt_identity_is_not_regenerated(tmp_path) -> None:
    path = tmp_path / "system-identity.json"
    original = SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")
    document = json.loads(path.read_text(encoding="utf-8"))
    document["payload"]["name"] = "tampered"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(IdentityIntegrityError):
        SystemIdentityRepository(path).load_or_create("Orchestrator", "owner")
    assert str(original.identity_id) in path.read_text(encoding="utf-8")
```

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\persistence\test_identity.py -v
```

- [ ] **Step 3: Implement atomic JSON and integrity envelope**

`AtomicJsonStore.write()` serializes with sorted keys and compact separators, writes a sibling temporary file using exclusive creation, flushes and calls `os.fsync()`, then replaces the target with `os.replace()`. Cleanup removes only the temporary path created by that call.

Persist this envelope:

```python
{
    "schema_version": 1,
    "payload": identity.model_dump(mode="json"),
    "digest": "sha256:" + sha256(canonical_payload).hexdigest(),
}
```

`SystemIdentityRepository.load_or_create(name, owner)` creates only when the target does not exist. Existing documents must pass structure, schema, digest, Pydantic, and `IdentityType.SYSTEM` checks. Any failure raises `IdentityIntegrityError` and leaves the original file untouched.

- [ ] **Step 4: Run GREEN and suite**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\persistence\test_identity.py -v
.\.venv\Scripts\python.exe -m pytest -q
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/infrastructure/persistence tests/infrastructure/persistence
git diff --cached --check
git commit -m "feat: persist system identity with integrity checks"
```

---

### Task 4: Security Context and Conservative Trust

**Files:**
- Create: `src/orchestrator/security/__init__.py`
- Create: `src/orchestrator/security/context.py`
- Create: `tests/security/test_context.py`

**Interfaces:**
- Consumes: `Identity`, `DiscoveryEvidence`, `TrustState`, `SecurityContext`.
- Produces: `build_security_context()`, `evaluate_worker_trust()`.

- [ ] **Step 1: Write trust separation tests**

```python
def test_verified_integrity_does_not_create_authorization() -> None:
    context = build_security_context(identity_integrity=True)
    assert context.trust_state is TrustState.VERIFIED
    assert not hasattr(context, "authorization")


def test_worker_cannot_supply_its_own_trust() -> None:
    state, level = evaluate_worker_trust(
        identity_integrity=True,
        continuity_verified=False,
        discovery_degraded=False,
    )
    assert (state, level) == (TrustState.UNVERIFIED, 25)
```

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\security\test_context.py -v
```

- [ ] **Step 3: Implement the explicit conservative table**

```python
def evaluate_worker_trust(
    *, identity_integrity: bool, continuity_verified: bool, discovery_degraded: bool
) -> tuple[TrustState, int]:
    if not identity_integrity:
        return TrustState.REVOKED, 0
    if not continuity_verified:
        return TrustState.UNVERIFIED, 25
    if discovery_degraded:
        return TrustState.DEGRADED, 50
    return TrustState.VERIFIED, 75
```

`build_security_context()` uses only system-owned evidence and never accepts authorization data.

- [ ] **Step 4: Run GREEN, suite, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\security\test_context.py -v
.\.venv\Scripts\python.exe -m pytest -q
git add src/orchestrator/security tests/security
git diff --cached --check
git commit -m "feat: establish local security context"
```

---

### Task 5: Restricted Discovery Command Runner

**Files:**
- Create: `src/orchestrator/infrastructure/discovery/__init__.py`
- Create: `src/orchestrator/infrastructure/discovery/runner.py`
- Create: `tests/infrastructure/discovery/test_runner.py`

**Interfaces:**
- Produces: `CommandSpec`, `CommandResult`, `DiscoveryCommandRunner.run()`, `UnknownCommandError`, `CommandTimeoutError`, `CommandOutputLimitError`.

- [ ] **Step 1: Write allowlist, argument safety, timeout, and bounded-output tests**

Use an injected executor and assert it receives a tuple, `shell=False`, captured text, and the configured timeout:

```python
def test_runner_rejects_unknown_command_without_execution() -> None:
    executor = Mock()
    runner = DiscoveryCommandRunner({}, executor=executor, max_output_chars=32)
    with pytest.raises(UnknownCommandError):
        runner.run("arbitrary", ())
    executor.assert_not_called()


def test_runner_rejects_arguments_not_declared_by_spec() -> None:
    runner = DiscoveryCommandRunner(
        {"git-version": CommandSpec("git", ("--version",), 2.0)},
        executor=Mock(),
        max_output_chars=32,
    )
    with pytest.raises(UnknownCommandError):
        runner.run("git-version", ("status",))
```

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\discovery\test_runner.py -v
```

- [ ] **Step 3: Implement the fixed-spec runner**

```python
class CommandSpec(NamedTuple):
    executable: str
    arguments: tuple[str, ...]
    timeout_seconds: float


def run(self, command_id: str, arguments: tuple[str, ...] = ()) -> CommandResult:
    spec = self._specs.get(command_id)
    if spec is None or arguments != spec.arguments:
        raise UnknownCommandError(command_id)
    completed = self._executor(
        (spec.executable, *spec.arguments),
        shell=False,
        capture_output=True,
        text=True,
        timeout=spec.timeout_seconds,
        check=False,
    )
    if len(completed.stdout) + len(completed.stderr) > self._max_output_chars:
        raise CommandOutputLimitError(command_id)
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)
```

Translate `subprocess.TimeoutExpired` to `CommandTimeoutError` without serializing captured output.

- [ ] **Step 4: Run GREEN, suite, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\discovery\test_runner.py -v
.\.venv\Scripts\python.exe -m pytest -q
git add src/orchestrator/infrastructure/discovery tests/infrastructure/discovery/test_runner.py
git diff --cached --check
git commit -m "feat: restrict local discovery commands"
```

---

### Task 6: Environment Discovery Port and Windows Adapter

**Files:**
- Create: `src/orchestrator/discovery/__init__.py`
- Create: `src/orchestrator/discovery/ports.py`
- Create: `src/orchestrator/infrastructure/discovery/windows/__init__.py`
- Create: `src/orchestrator/infrastructure/discovery/windows/environment.py`
- Create: `tests/infrastructure/discovery/windows/test_environment.py`

**Interfaces:**
- Produces: `Collector[T]` protocol, `CollectorFailure`, `UnsupportedDiscovery`, `WindowsEnvironmentCollector.collect()`.

- [ ] **Step 1: Write normalized environment and privacy tests**

Inject platform, locale, timezone, and Python suppliers. Assert the result contains normalized bounded strings, aware UTC `collected_at`, and evidence for each source. Include `TOP_SECRET` in a fake environment and assert it appears nowhere in `model_dump_json()`.

```python
snapshot = collector.collect()
assert snapshot.os_name == "Windows"
assert snapshot.hostname == "ROGFLOWX13"
assert snapshot.collected_at.tzinfo is not None
assert {item.collector for item in snapshot.evidence} == {"environment"}
assert "TOP_SECRET" not in snapshot.model_dump_json()
```

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\discovery\windows\test_environment.py -v
```

- [ ] **Step 3: Implement the generic port and Windows adapter**

```python
T_co = TypeVar("T_co", covariant=True)


class Collector(Protocol[T_co]):
    name: str
    def collect(self) -> T_co:
        raise NotImplementedError
```

The adapter uses only `platform`, `socket`, `locale`, `sys`, and `datetime`. Normalize values by stripping control characters and enforcing 256 characters per scalar. Do not read `os.environ`.

- [ ] **Step 4: Run GREEN, suite, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\discovery\windows\test_environment.py -v
.\.venv\Scripts\python.exe -m pytest -q
git add src/orchestrator/discovery src/orchestrator/infrastructure/discovery/windows tests/infrastructure/discovery/windows
git diff --cached --check
git commit -m "feat: collect normalized Windows environment"
```

---

### Task 7: Windows Hardware Discovery and Fingerprint Evidence

**Files:**
- Create: `src/orchestrator/infrastructure/discovery/windows/hardware.py`
- Create: `src/orchestrator/discovery/fingerprint.py`
- Create: `tests/infrastructure/discovery/windows/test_hardware.py`

**Interfaces:**
- Consumes: `DiscoveryCommandRunner`, hardware contracts.
- Produces: `WindowsHardwareCollector.collect()`, `build_device_fingerprint()`.

- [ ] **Step 1: Write normalization, partial GPU, unavailable PowerShell, and stable fingerprint tests**

```python
def test_partial_gpu_information_is_preserved_as_evidence(fake_runner) -> None:
    fake_runner.stdout = json.dumps({
        "Computer": {"Manufacturer": "ASUS", "Model": "GV302XA"},
        "Cpu": {"Name": "AMD Ryzen", "Cores": 8, "LogicalProcessors": 16},
        "MemoryBytes": 17179869184,
        "Gpus": [{"Name": "AMD Radeon 780M", "AdapterRam": None}],
        "Disks": [], "Network": [], "Firmware": None,
    })
    snapshot = WindowsHardwareCollector(fake_runner).collect()
    assert snapshot.accelerators[0].name == "AMD Radeon 780M"
    assert snapshot.accelerators[0].memory_bytes is None


def test_hardware_change_does_not_define_identity() -> None:
    first = build_device_fingerprint(stable_signals={"manufacturer": "ASUS", "model": "X13"})
    second = build_device_fingerprint(stable_signals={"model": "X13", "manufacturer": "ASUS"})
    assert first == second
```

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\discovery\windows\test_hardware.py -v
```

- [ ] **Step 3: Implement one allowlisted PowerShell JSON query and strict normalization**

Register a fixed `windows-hardware` command whose script calls read-only CIM classes for computer system, processor, physical memory, video controller, disks, network adapters, BIOS, and battery, then emits compressed JSON. Parse only expected keys; limit collections to 128 entries and scalar text to 512 characters. Missing optional keys become `None` or empty tuples with lower-confidence evidence. Missing PowerShell raises `CollectorFailure("hardware", "COMMAND_UNAVAILABLE")`.

`build_device_fingerprint()` canonicalizes only the supplied stable signal mapping and returns `sha256:<hex>`. It does not accept free RAM, disk space, GPU load, or other volatile values.

- [ ] **Step 4: Run GREEN, suite, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\discovery\windows\test_hardware.py -v
.\.venv\Scripts\python.exe -m pytest -q
git add src/orchestrator/discovery/fingerprint.py src/orchestrator/infrastructure/discovery/windows/hardware.py tests/infrastructure/discovery/windows/test_hardware.py
git diff --cached --check
git commit -m "feat: discover Windows hardware evidence"
```

---

### Task 8: Software, Runtime, and Resource Collectors

**Files:**
- Create: `src/orchestrator/infrastructure/discovery/windows/software.py`
- Create: `src/orchestrator/infrastructure/discovery/windows/resources.py`
- Create: `tests/infrastructure/discovery/windows/test_software.py`
- Create: `tests/infrastructure/discovery/windows/test_resources.py`

**Interfaces:**
- Produces: `WindowsSoftwareCollector.collect()`, `WindowsRuntimeCollector.collect()`, `WindowsResourceCollector.collect()`.

- [ ] **Step 1: Write software-versus-runtime and optional-absence tests**

Inject `shutil.which` and runner results for Python, Git, Node.js, npm, PowerShell, VS Code, and Docker:

```python
def test_absent_docker_is_unavailable_without_failing(fake_which, fake_runner) -> None:
    fake_which.side_effect = lambda name: None if name == "docker" else f"C:/{name}.exe"
    runtimes = WindowsRuntimeCollector(fake_which, fake_runner).collect()
    docker = next(item for item in runtimes.runtimes if item.name == "Docker")
    assert docker.available is False
    assert docker.path is None


def test_installed_software_is_separate_from_invocable_runtime(
    software_collector, runtime_collector
) -> None:
    software = software_collector.collect()
    runtime = runtime_collector.collect()
    assert software.products
    assert runtime.runtimes
    assert type(software) is SoftwareSnapshot
    assert type(runtime) is RuntimeSnapshot
```

- [ ] **Step 2: Write dynamic resource and failure tests**

Use fixed PowerShell JSON fixtures for CPU load, available memory, free disk, battery, and optional GPU resources. Assert totals are non-negative, percentages are bounded from 0 to 100, evidence is present, and malformed or failed resource output raises `CollectorFailure("resources", "INVALID_OUTPUT")`.

- [ ] **Step 3: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\discovery\windows\test_software.py tests\infrastructure\discovery\windows\test_resources.py -v
```

- [ ] **Step 4: Implement collectors with fixed allowlisted commands**

Software inventory uses safe, bounded Windows uninstall registry metadata through one fixed PowerShell query and limits results to 512 products. Runtime discovery uses `which` plus fixed version command IDs. Resource discovery uses a separate fixed PowerShell query so it can refresh independently of inventory. Every observed or absent runtime gets evidence; raw stdout is never stored.

- [ ] **Step 5: Run GREEN, suite, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\discovery\windows\test_software.py tests\infrastructure\discovery\windows\test_resources.py -v
.\.venv\Scripts\python.exe -m pytest -q
git add src/orchestrator/infrastructure/discovery/windows tests/infrastructure/discovery/windows/test_software.py tests/infrastructure/discovery/windows/test_resources.py
git diff --cached --check
git commit -m "feat: discover Windows software and resources"
```

---

### Task 9: Idempotent Worker Registry and Continuity

**Files:**
- Create: `src/orchestrator/workers/__init__.py`
- Create: `src/orchestrator/workers/registry.py`
- Create: `src/orchestrator/infrastructure/persistence/workers.py`
- Create: `tests/workers/test_registry.py`

**Interfaces:**
- Consumes: system identity, fingerprint, snapshots, trust evaluator, `AtomicJsonStore`.
- Produces: `WorkerRegistry` protocol, `LocalWorkerRegistry`, `WorkerContinuityError`.

- [ ] **Step 1: Write idempotency, list/get, observation update, duplicate, and hardware-change tests**

```python
def test_register_is_idempotent_across_registry_instances(tmp_path, system_identity) -> None:
    path = tmp_path / "workers.json"
    first = LocalWorkerRegistry(path).register(
        system_identity=system_identity,
        display_name="Worker-001",
        fingerprint="sha256:first",
        observed_at=aware_time(1),
    )
    second = LocalWorkerRegistry(path).register(
        system_identity=system_identity,
        display_name="Worker-001",
        fingerprint="sha256:first",
        observed_at=aware_time(2),
    )
    assert first.worker_id == second.worker_id
    assert len(LocalWorkerRegistry(path).list()) == 1


def test_hardware_change_updates_observation_without_new_worker(
    tmp_path, system_identity
) -> None:
    registry = LocalWorkerRegistry(tmp_path / "workers.json")
    original = registry.register(
        system_identity=system_identity,
        display_name="Worker-001",
        fingerprint="sha256:original",
        observed_at=aware_time(1),
    )
    changed = registry.register(
        system_identity=system_identity,
        display_name="Worker-001",
        fingerprint="sha256:changed",
        observed_at=aware_time(2),
    )
    assert changed.worker_id == original.worker_id
    assert changed.fingerprint == "sha256:changed"
    assert changed.observed_at > original.observed_at
```

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\workers\test_registry.py -v
```

- [ ] **Step 3: Implement exact registry port and atomic adapter**

```python
class WorkerRegistry(Protocol):
    def register(self, *, system_identity: Identity, display_name: str,
                 fingerprint: str, observed_at: datetime) -> Worker:
        raise NotImplementedError
    def get(self, worker_id: UUID) -> Worker | None:
        raise NotImplementedError
    def list(self) -> tuple[Worker, ...]:
        raise NotImplementedError
    def update_observation(self, worker: Worker) -> Worker:
        raise NotImplementedError
    def resolve_local_worker(self, system_identity_id: UUID) -> Worker | None:
        raise NotImplementedError
```

Use `system_identity_id` as the local continuity key. Reject files containing multiple Workers for the same system identity. Preserve `worker_id` and nested Worker `Identity.identity_id` on update. Sort persisted Workers by UUID text for deterministic output.

- [ ] **Step 4: Run GREEN, suite, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\workers\test_registry.py -v
.\.venv\Scripts\python.exe -m pytest -q
git add src/orchestrator/workers src/orchestrator/infrastructure/persistence/workers.py tests/workers
git diff --cached --check
git commit -m "feat: register persistent local worker"
```

---

### Task 10: Worker Health and Capability Observations

**Files:**
- Create: `src/orchestrator/workers/health.py`
- Create: `src/orchestrator/capabilities/__init__.py`
- Create: `src/orchestrator/capabilities/discovery.py`
- Create: `tests/workers/test_health.py`
- Create: `tests/capabilities/test_discovery.py`

**Interfaces:**
- Consumes: collector outcomes, `HealthRegistry`, runtime observations.
- Produces: `evaluate_worker_health()`, `observe_capabilities()`.

- [ ] **Step 1: Write deterministic health tests**

Test healthy required collectors, absent optional Docker as `WARNING`, resource collector failure as `DEGRADED`, and identity/security failure as `CRITICAL`. Assert checks are sorted and reuse existing `HealthReport` semantics.

- [ ] **Step 2: Write capability observation tests**

```python
def test_git_runtime_yields_observed_version_control(runtime_snapshot) -> None:
    observations = observe_capabilities(runtime_snapshot)
    version_control = next(item for item in observations if item.capability == "version_control")
    assert version_control.state is CapabilityState.OBSERVED
    assert version_control.evidence
    assert "AUTHORIZED" not in version_control.model_dump_json()


def test_duplicate_runtime_results_yield_one_deterministic_observation(
    runtime_snapshot_with_duplicate_git,
) -> None:
    observations = observe_capabilities(runtime_snapshot_with_duplicate_git)
    assert [item.capability for item in observations].count("version_control") == 1
```

- [ ] **Step 3: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\workers\test_health.py tests\capabilities\test_discovery.py -v
```

- [ ] **Step 4: Implement explicit mappings**

Map Python to `python_runtime`, Git to `version_control`, Node.js/npm to `javascript_runtime`, PowerShell to `powershell_runtime`, VS Code to `code_editor`, and Docker to `container_runtime`. Consolidate duplicates by capability using severity `DEGRADED`, `OBSERVED`, `UNAVAILABLE`, `UNSUPPORTED`, then sort by capability name. Copy source evidence into every observation.

- [ ] **Step 5: Run GREEN, suite, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\workers\test_health.py tests\capabilities\test_discovery.py -v
.\.venv\Scripts\python.exe -m pytest -q
git add src/orchestrator/workers/health.py src/orchestrator/capabilities tests/workers/test_health.py tests/capabilities
git diff --cached --check
git commit -m "feat: derive worker health and capabilities"
```

---

### Task 11: Discovery Coordinator and Immutable Local Snapshot

**Files:**
- Create: `src/orchestrator/discovery/coordinator.py`
- Create: `src/orchestrator/runtime/snapshot.py`
- Create: `tests/discovery/test_coordinator.py`
- Create: `tests/runtime/test_snapshot.py`

**Interfaces:**
- Consumes: five collector ports, failure classifications, Worker Registry, health and capability functions.
- Produces: `DiscoveryReport`, `DiscoveryCoordinator.collect()`, `build_local_runtime_snapshot()`.

- [ ] **Step 1: Write success, partial failure, deterministic order, and immutable snapshot tests**

```python
def test_resource_failure_degrades_report_but_preserves_other_snapshots(
    coordinator_with_resource_failure,
) -> None:
    report = coordinator_with_resource_failure.collect()
    assert report.failures[0].collector == "resources"
    assert report.health.state is HealthState.DEGRADED
    assert report.environment.hostname == "ROGFLOWX13"


def test_snapshot_is_immutable_and_collects_all_evidence(
    complete_discovery_report, system_identity, worker, security_context,
) -> None:
    snapshot = build_local_runtime_snapshot(
        report=complete_discovery_report,
        system_identity=system_identity,
        worker=worker,
        security_context=security_context,
    )
    with pytest.raises(ValidationError):
        snapshot.worker = another_worker
    assert snapshot.evidence == tuple(sorted(snapshot.evidence, key=evidence_key))
```

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\discovery\test_coordinator.py tests\runtime\test_snapshot.py -v
```

- [ ] **Step 3: Implement deterministic orchestration**

Collect in configured order. Record `UnsupportedDiscovery` as an expected unsupported outcome, `CollectorFailure` as degraded evidence, and propagate identity/security failures. Do not synthesize healthy data for failed collectors. `build_local_runtime_snapshot()` flattens and sorts evidence by `(collector, source, timestamp.isoformat(), method)`, computes health/capabilities, updates the existing Worker observation, and returns `LocalRuntimeSnapshot`.

- [ ] **Step 4: Run GREEN, suite, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\discovery\test_coordinator.py tests\runtime\test_snapshot.py -v
.\.venv\Scripts\python.exe -m pytest -q
git add src/orchestrator/discovery/coordinator.py src/orchestrator/runtime/snapshot.py tests/discovery tests/runtime/test_snapshot.py
git diff --cached --check
git commit -m "feat: coordinate local runtime discovery"
```

---

### Task 12: Local Runtime Bootstrap and Events

**Files:**
- Create: `src/orchestrator/runtime/local.py`
- Modify: `src/orchestrator/runtime/__init__.py`
- Create: `tests/runtime/test_local_runtime.py`

**Interfaces:**
- Consumes: configuration loader, identity repository, security context, discovery coordinator, worker registry, Event Bus, health, snapshot builder.
- Produces: `LocalRuntime.bootstrap() -> LocalRuntimeSnapshot | None` and correlated V0.1-B events.

- [ ] **Step 1: Write event sequence, causation, degraded, locked, failed-delivery, and no-READY tests**

```python
async def test_local_runtime_emits_correlated_causal_sequence(runtime, received) -> None:
    snapshot = await runtime.bootstrap()
    assert snapshot is not None
    assert {event.correlation_id for event in received} == {runtime.correlation_id}
    assert all(
        current.causation_id == previous.event_id
        for previous, current in pairwise(received)
    )
    assert runtime.state is SystemState.INITIALIZING


async def test_corrupt_identity_locks_without_regeneration(runtime_with_corruption) -> None:
    assert await runtime_with_corruption.bootstrap() is None
    assert runtime_with_corruption.state is SystemState.LOCKED


async def test_partial_event_delivery_failure_is_not_success(
    runtime_with_failing_event_bus,
) -> None:
    with pytest.raises(RuntimeError):
        await runtime_with_failing_event_bus.bootstrap()
    assert runtime_with_failing_event_bus.state is SystemState.FAILED
```

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\runtime\test_local_runtime.py -v
```

- [ ] **Step 3: Implement the state machine and event chain**

`LocalRuntime` starts `CREATED`, transitions once to `INITIALIZING`, and emits the spec event names through the V0.1-A `EventBus`. It updates `_last_event_id` only after successful publication. Collector failures produce `runtime.local.degraded`; fatal runtime failures produce `runtime.local.failed`; identity integrity or security compromise produces `security.integrity.failed` and `LOCKED`. No branch assigns `SystemState.READY`.

Use injected repositories, collectors, clock, and UUID factory so tests contain no host dependency.

- [ ] **Step 4: Run GREEN and full suite**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\runtime\test_local_runtime.py -v
.\.venv\Scripts\python.exe -m pytest -q
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/runtime tests/runtime/test_local_runtime.py
git diff --cached --check
git commit -m "feat: bootstrap local runtime"
```

---

### Task 13: Two-Boot Test and Failure-Injection Gate

**Files:**
- Create: `tests/integration/test_two_boot.py`
- Create: `tests/integration/test_failure_injection.py`
- Create: `tests/integration/test_windows_discovery.py`
- Modify: `pyproject.toml`

**Interfaces:**
- Consumes: complete V0.1-B public runtime.
- Produces: executable V0.1-B verification gate.

- [ ] **Step 1: Register the Windows integration marker**

Add:

```toml
markers = [
    "windows_integration: read-only discovery against the current Windows host",
]
```

under `[tool.pytest.ini_options]`.

- [ ] **Step 2: Write the Two-Boot integration test**

Use the same temporary state directory and deterministic fake collectors for two separate `LocalRuntime` instances:

```python
first = await build_runtime(state_directory=tmp_path, clock=clock).bootstrap()
clock.advance(seconds=1)
second = await build_runtime(state_directory=tmp_path, clock=clock).bootstrap()

assert first.system_identity.identity_id == second.system_identity.identity_id
assert first.worker.worker_id == second.worker.worker_id
assert first.worker.identity.identity_id == second.worker.identity.identity_id
assert first.created_at < second.created_at
assert len(LocalWorkerRegistry(tmp_path / "workers.json").list()) == 1
assert second.worker.trust_state is TrustState.VERIFIED
```

- [ ] **Step 3: Write the failure-injection matrix**

Parameterize these cases with explicit expected outcomes:

```python
@pytest.mark.parametrize(
    ("case", "expected_state"),
    [
        ("collector_timeout", SystemState.DEGRADED),
        ("powershell_unavailable", SystemState.DEGRADED),
        ("docker_absent", SystemState.INITIALIZING),
        ("gpu_partial", SystemState.INITIALIZING),
        ("identity_corrupt", SystemState.LOCKED),
        ("configuration_invalid", SystemState.FAILED),
        ("resource_failure", SystemState.DEGRADED),
        ("duplicate_discovery", SystemState.INITIALIZING),
        ("event_delivery_failure", SystemState.FAILED),
    ],
)
async def test_failure_injection(case, expected_state, runtime_factory) -> None:
    runtime = runtime_factory(case)
    await run_capturing_expected_failure(runtime)
    assert runtime.state is expected_state
    assert runtime.state is not SystemState.READY
```

The fixture `run_capturing_expected_failure()` catches only the documented fatal exception for `configuration_invalid` and `event_delivery_failure`; unexpected exception types fail the test.

- [ ] **Step 4: Write the real read-only Windows smoke test**

```python
@pytest.mark.windows_integration
@pytest.mark.skipif(sys.platform != "win32", reason="Windows adapter test")
def test_real_windows_collectors_return_valid_evidence(tmp_path) -> None:
    report = build_default_windows_coordinator(tmp_path).collect()
    assert report.environment.os_name == "Windows"
    assert report.environment.hostname
    assert report.environment.evidence
    assert all(item.timestamp.tzinfo is not None for item in report.evidence)
```

The test may accept optional collector failures recorded in `report.failures`; it must fail if environment discovery is fabricated, evidence is absent, a command requests elevation, or output violates validation.

- [ ] **Step 5: Run RED, then fix only integration wiring defects**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration -v
```

Expected before final wiring corrections: failures identify missing fixture assembly or public factory exports. Add these public factories in `src/orchestrator/runtime/local.py`; do not alter domain rules to make fixtures pass:

```python
def build_default_windows_coordinator(
    config: RuntimeConfig,
) -> DiscoveryCoordinator:
    """Build the five read-only Windows collectors and their fixed command runner."""


def build_local_runtime(
    *,
    config_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, object] | None = None,
) -> LocalRuntime:
    """Load validated configuration and wire local persistence and discovery."""
```

- [ ] **Step 6: Run the full V0.1-B verification gate**

```powershell
.\.venv\Scripts\python.exe -m pytest -v
git diff --check
git status --short
```

Expected:

- zero failed tests;
- Two-Boot Test passes;
- all nine injected cases pass;
- the Windows read-only smoke test passes on the X13;
- no state is `READY`;
- only Task 13 files are uncommitted.

- [ ] **Step 7: Commit the gate**

```powershell
git add pyproject.toml src/orchestrator/runtime/local.py tests/integration
git diff --cached --check
git commit -m "test: verify local runtime continuity and failures"
```

- [ ] **Step 8: Final evidence**

```powershell
.\.venv\Scripts\python.exe -m pytest -v
git log --oneline c8f110e..HEAD
git status --short
```

Required final evidence: full suite with zero failures, all V0.1-B commits listed, and empty `git status --short`. Stop before merging, pushing, or starting V0.1-C.

---

## V0.1-B Coverage Map

| Spec requirement | Implementing task |
|---|---|
| Immutable contracts and snapshots | 1, 11 |
| Configuration precedence and validation | 2 |
| Persistent system identity and corruption detection | 3 |
| Trust separate from authorization | 1, 4, 10 |
| Restricted discovery commands | 5 |
| Environment discovery and privacy | 6 |
| Hardware, GPU, and fingerprint evidence | 7 |
| Software, runtimes, resources, optional absence | 8 |
| Persistent idempotent Worker and hardware tolerance | 9 |
| Worker health and capability observations | 10 |
| Partial discovery degradation and provenance | 11 |
| Correlated bootstrap, failure states, no `READY` | 12 |
| Two boots, failure injection, real Windows discovery | 13 |

## Execution Stop

This plan is the final artifact for the current Work task. Do not begin Task 1 until the user returns from Chat with explicit authorization to implement V0.1-B.
