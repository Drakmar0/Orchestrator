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
- Every new V0.1-B contract is deeply immutable and prohibits `dict`, `list`, `set`, `object`, and `Any` field annotations.
- Worker registration is idempotent across boots and tolerant of hardware changes.
- Identity corruption fails closed and never regenerates automatically.
- No secrets, complete environment dumps, personal files, arbitrary shell, elevation, PostgreSQL, Computer Use, autonomous execution, or plugin fabric.
- Preserve V0.1-A event correlation and causation behavior.
- Use TDD for every executable behavior and commit each completed task independently.

---

### Task 1: Deeply Immutable Local Runtime Domain Contracts

**Files:**
- Create: src/orchestrator/contracts/security.py
- Create: src/orchestrator/contracts/discovery.py
- Create: src/orchestrator/contracts/workers.py
- Create: src/orchestrator/contracts/capabilities.py
- Create: src/orchestrator/contracts/runtime.py
- Create: tests/contracts/test_local_runtime.py

**Interfaces:**
- Consumes: ContractModel, Identity, IdentityType, HealthState.
- Produces every contract and exact field defined in the spec section "Contratos de discovery", plus TrustState, SecurityContext, CapabilityObservation, Worker, and LocalRuntimeSnapshot.

- [ ] **Step 1: Verify the isolated environment**

~~~powershell
if (-not (Test-Path .venv\Scripts\python.exe)) { py -3.14 -m venv .venv }
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
~~~

Expected: 49 passed before adding V0.1-B code.

- [ ] **Step 2: Write all Task 1 tests before production code**

Create tests/contracts/test_local_runtime.py and construct every record, snapshot, Worker, SecurityContext, CollectionResult, and LocalRuntimeSnapshot. Tests must prove:

- identity_to_snapshot() preserves identity fields, copies sorted scalar provenance, and rejects mutable legacy provenance;
- CapabilityState contains only OBSERVED, UNAVAILABLE, DEGRADED, and UNSUPPORTED;
- CollectionResult enforces every SUCCESS, PARTIAL, UNSUPPORTED, and FAILED invariant;
- every timestamp rejects naive datetime;
- confidence is 0..1 and sizes/counts are non-negative;
- system and Worker identities differ;
- complete snapshots reject reassignment;
- the complete value graph contains no dict, list, or set;
- field annotations contain no Any, object, dict, list, or set.

Use this architecture test:

~~~python
from typing import Any, get_args, get_origin
from pydantic import BaseModel

FORBIDDEN_ANNOTATIONS = {Any, object, dict, list, set}
V01B_MODELS = (
    ProvenanceEntry, IdentitySnapshot, SecurityContext, DiscoveryEvidence,
    StorageDevice, Accelerator, SoftwareProduct, RuntimeObservation,
    ResourceMetric, EnvironmentSnapshot, HardwareSnapshot, SoftwareSnapshot,
    RuntimeSnapshot, ResourceSnapshot, CollectionResult,
    CapabilityObservation, Worker, LocalRuntimeSnapshot,
)


def assert_annotation_is_deeply_immutable(annotation: object) -> None:
    origin = get_origin(annotation)
    assert annotation not in FORBIDDEN_ANNOTATIONS
    assert origin not in FORBIDDEN_ANNOTATIONS
    for argument in get_args(annotation):
        if argument is not type(None):
            assert_annotation_is_deeply_immutable(argument)


def assert_value_is_deeply_immutable(value: object) -> None:
    assert not isinstance(value, (dict, list, set))
    if isinstance(value, BaseModel):
        for field_name in type(value).model_fields:
            assert_value_is_deeply_immutable(getattr(value, field_name))
    elif isinstance(value, tuple):
        for item in value:
            assert_value_is_deeply_immutable(item)
~~~

- [ ] **Step 3: Run RED**

~~~powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_local_runtime.py -v -p no:cacheprovider
~~~

Expected: collection fails only because the five new contract modules do not exist.

- [ ] **Step 4: Implement security.py minimally**

Define ScalarValue as str | int | float | bool | None. Define immutable ProvenanceEntry, IdentitySnapshot, TrustState, and SecurityContext exactly as the spec. Implement identity_to_snapshot(identity: Identity) by sorting legacy provenance, accepting only exact scalar types or None, copying entries to a tuple, and raising ValueError for mutable or open values. Keep Identity, Event, and ContractModel unchanged.

- [ ] **Step 5: Implement discovery.py minimally**

Define DiscoveryEvidence, StorageDevice, Accelerator, SoftwareProduct, RuntimeObservation, ResourceMetric, EnvironmentSnapshot, HardwareSnapshot, SoftwareSnapshot, RuntimeSnapshot, ResourceSnapshot, CollectionStatus, and CollectionResult with the exact fields and types in the spec. Use tuples for every collection. Add require_aware_datetime() for timestamp and collected_at. Add a model validator enforcing all four CollectionResult invariants.

- [ ] **Step 6: Implement capabilities.py, workers.py, and runtime.py minimally**

Define CapabilityState and CapabilityObservation. Define WorkerType, WorkerStatus, and Worker using IdentitySnapshot and tuple provenance. Define LocalRuntimeSnapshot with the exact spec fields. Validate observed_at and created_at with require_aware_datetime(). Do not add exports or behavior outside Task 1.

- [ ] **Step 7: Run GREEN**

~~~powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_local_runtime.py -v -p no:cacheprovider
~~~

Expected: all Task 1 tests pass.

- [ ] **Step 8: Refactor without changing behavior**

Remove duplication, sort imports, and keep contracts-only dependency direction. The architecture test must inspect model annotations recursively and a complete runtime snapshot value graph.

- [ ] **Step 9: Verify after refactor**

~~~powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_local_runtime.py -v -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
git diff --check
~~~

- [ ] **Step 10: Commit with fresh evidence**

~~~powershell
git add src/orchestrator/contracts/security.py src/orchestrator/contracts/discovery.py src/orchestrator/contracts/workers.py src/orchestrator/contracts/capabilities.py src/orchestrator/contracts/runtime.py tests/contracts/test_local_runtime.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
git commit -m "feat: define immutable local runtime contracts"
~~~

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
- Modify: `src/orchestrator/contracts/workers.py`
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

Also assert that first enrollment creates a distinct persistent Worker
identity, starts with `TrustState.UNVERIFIED`, trust level 25,
`HealthState.DEGRADED`, optional snapshot references set to `None`, empty
capability observations, and immutable local-enrollment provenance. A repeated
registration updates `display_name`, fingerprint, and `observed_at` while
preserving both IDs and never elevating trust.

Write list/get and `update_observation()` tests. The update must reject changes
to `worker_id`, `system_identity_id`, or `Worker.identity.identity_id`. A
persisted collection containing multiple Workers for one `system_identity_id`
must raise `WorkerContinuityError` without choosing or repairing a record.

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

Keep `register()` limited to enrollment and continuity. It does not receive or
calculate runtime observation data. On first enrollment, derive the Worker
identity owner and origin from the system identity, initialize trust as
`UNVERIFIED` with level 25, health as `DEGRADED`, snapshot references as `None`,
capability observations as empty, and provenance as immutable local-enrollment
data. On later registrations, update only display name, fingerprint, and
observation time while preserving IDs and trust. `LocalRuntime` supplies the
fully observed Worker later through `update_observation()`.

Change `Worker.inventory_reference` and `Worker.resources_reference` to
`str | None`, since no real snapshot exists during enrollment. Do not use a
placeholder reference and do not introduce a new health enum value.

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
- Modify: `pyproject.toml`
- Modify: `src/orchestrator/contracts/discovery.py`
- Create: `src/orchestrator/workers/health.py`
- Create: `src/orchestrator/capabilities/__init__.py`
- Create: `src/orchestrator/capabilities/discovery.py`
- Modify: `tests/contracts/test_local_runtime.py`
- Create: `tests/workers/test_health.py`
- Create: `tests/capabilities/test_discovery.py`

**Interfaces:**
- Consumes: collector outcomes, `HealthRegistry`, runtime observations.
- Produces: `ConsolidatedCollectionResult`, `CollectionDiagnosticCode`,
  `consolidate_collection_results()`, `evaluate_worker_health()`,
  `observe_capabilities()`.

- [ ] **Step 1: Write contract, consolidation, and deterministic health tests**

First add contract tests proving `CollectionResult` retains its original
invariants and `ConsolidatedCollectionResult` is deeply immutable, accepts
`PARTIAL` with `snapshot=None`, and rejects unknown fields.

Then test healthy required collectors, absent optional Docker runtime as
`WARNING`, resource collector failure as `DEGRADED`, and identity/security
failure as `CRITICAL`. Assert checks are sorted and reuse existing
`HealthReport` semantics.

The exact required collector allowlist is `environment`, `hardware`, `software`,
`runtime`, and `resources`. Required collectors map `SUCCESS` to `HEALTHY`; any
other effective outcome (`PARTIAL`, `FAILED`, `UNSUPPORTED`, or missing) maps to
`DEGRADED`. V0.1-B has no optional `CollectionResult` collectors. Docker is an
optional runtime component: available maps to `HEALTHY`, while absent or
unavailable maps to `WARNING`.

Write failing consolidation tests for equivalent duplicates, conflicting
`SUCCESS` snapshots, `SUCCESS + FAILED`, `SUCCESS + PARTIAL`, no `SUCCESS`, exact
evidence deduplication, contradictory evidence preservation, canonical evidence
ordering, permutation invariance, and output sorting by collector. Verify an
unknown collector is consolidated but never creates a health check, including
the reserved names `identity`, `security`, and `docker`. Reversing collection
results must not change the `HealthReport`.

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
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_local_runtime.py tests\workers\test_health.py tests\capabilities\test_discovery.py -v
```

- [ ] **Step 4: Implement consolidation, health, and explicit mappings**

Add `CollectionDiagnosticCode` with exactly `DUPLICATE_EQUIVALENT`,
`CONFLICTING_PAYLOADS`, and `MIXED_STATUSES`. Add the deeply immutable
`ConsolidatedCollectionResult` without changing `CollectionResult`.

Implement:

```python
def consolidate_collection_results(
    results: tuple[CollectionResult, ...],
) -> tuple[ConsolidatedCollectionResult, ...]:
    ...
```

Group by collector without using arrival order as truth. Equivalent duplicates
retain their status and snapshot, union exact-distinct evidence, and add
`DUPLICATE_EQUIVALENT`. Conflicting `SUCCESS` payloads produce `PARTIAL` with no
snapshot and `CONFLICTING_PAYLOADS`. Mixed success/non-success inputs add
`MIXED_STATUSES`; keep the single compatible success snapshot. With no success,
use `FAILED > PARTIAL > UNSUPPORTED` and preserve a snapshot only when all
snapshot-bearing inputs agree. Never merge structured snapshots. Sort evidence
by a canonical key, diagnostics by value, and output by collector.

Make `evaluate_worker_health()` consolidate first. Only the five required
collectors participate in health. Unknown collectors remain in consolidation
output but create no check. Reserve `identity`, `security`, and `docker` for
their legitimate sources. Docker health comes only from `RuntimeSnapshot`.

Map Python to `python_runtime`, Git to `version_control`, Node.js/npm to `javascript_runtime`, PowerShell to `powershell_runtime`, VS Code to `code_editor`, and Docker to `container_runtime`. Consolidate duplicates by capability using severity `DEGRADED`, `OBSERVED`, `UNAVAILABLE`, `UNSUPPORTED`, then sort by capability name. Copy source evidence into every observation.

- [ ] **Step 5: Run GREEN, suite, and commit**

Configure pytest with `addopts = "-ra --import-mode=importlib"` so tests with the same basename in separate directories can coexist without turning test directories into packages or using prepend path mutation.

```powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_local_runtime.py tests\workers\test_health.py tests\capabilities\test_discovery.py -v
.\.venv\Scripts\python.exe -m pytest -q
git add pyproject.toml src/orchestrator/contracts/discovery.py src/orchestrator/workers/health.py src/orchestrator/capabilities tests/contracts/test_local_runtime.py tests/workers/test_health.py tests/capabilities
git diff --cached --check
git commit -m "feat: derive worker health and capabilities"
```

---

### Task 11: Discovery Coordinator and Immutable Local Snapshot

**Files:**
- Modify: `src/orchestrator/contracts/discovery.py`
- Create: `src/orchestrator/discovery/coordinator.py`
- Create: `src/orchestrator/runtime/local_snapshot.py`
- Modify: `tests/contracts/test_local_runtime.py`
- Create: `tests/discovery/test_coordinator.py`
- Create: `tests/runtime/test_local_snapshot.py`

**Interfaces:**
- Consumes: `DiscoveryConfig`, five typed collector ports, classified collector failures, Worker Registry, health evaluation, and capability observation.
- Produces: immutable `DiscoveryReport`, `DiscoveryCoordinator.collect()`, `IncompleteDiscoveryError`, and `build_local_runtime_snapshot()`.

- [ ] **Step 1: Write `DiscoveryReport` contract tests**

```python
def test_discovery_report_is_deeply_immutable(complete_report) -> None:
    with pytest.raises(ValidationError):
        complete_report.results += complete_report.results


def test_partial_result_is_not_exposed_as_complete_snapshot(
    report_with_partial_resources,
) -> None:
    assert report_with_partial_resources.resources is None
    assert report_with_partial_resources.failures[0].collector == "resources"
```

Cover aware UTC `started_at` and `completed_at`, monotonic interval validation,
derived snapshot views, derived failures, exact evidence deduplication, canonical
evidence ordering, unknown collector preservation, and `PARTIAL` snapshot hiding.

- [ ] **Step 2: Write Coordinator behavior tests**

Use fakes for all five typed ports and an injected UTC clock. Cover configured
execution order, complete validation before execution, unknown and duplicate
names raising `DiscoveryConfigurationError`, deliberately omitted required
collectors remaining absent, no retries, and integrated consolidation.

Cover `UnsupportedDiscovery -> UNSUPPORTED`, `CollectorFailure -> FAILED`, and
wrong snapshot type -> `FAILED`. Assert that the registered port name overrides
the exception collector, `failure_message` is always `None`, arbitrary exception
text is absent, and synthetic evidence uses the exact approved fields and
methods.

- [ ] **Step 3: Write local snapshot builder tests**

Cover complete report construction and incomplete report rejection. For
`IncompleteDiscoveryError`, assert a deterministic missing-collector list and
prove that `WorkerRegistry.update_observation()` and persistence are untouched.
Cover one health calculation, capability calculation, all four
`HealthState -> WorkerStatus` mappings, UTC `created_at`, preserved identities,
trust, fingerprint and Worker provenance, and `observed_at=created_at`.

Verify both content-addressed references against SHA-256 of the complete
canonical JSON snapshots. Verify final evidence exact deduplication and ordering
by full canonical JSON, plus deep immutability of the returned
`LocalRuntimeSnapshot`.

- [ ] **Step 4: Run RED and verify expected missing behavior**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_local_runtime.py tests\discovery\test_coordinator.py tests\runtime\test_local_snapshot.py -v
```

The new tests must fail because the Task 11 contracts and modules do not yet
exist or lack the approved behavior. Existing baseline tests must remain green.

- [ ] **Step 5: Add `DiscoveryReport` and deterministic derived views**

Add the deeply immutable contract to `contracts.discovery` with stored fields
`results`, `consolidated_results`, `started_at`, and `completed_at`. Require
UTC-aware timestamps and `completed_at >= started_at`. Derive `environment`,
`hardware`, `software`, `runtimes`, `resources`, `failures`, and `evidence`
from `consolidated_results`; expose snapshots only for matching `SUCCESS`
results.

- [ ] **Step 6: Implement deterministic Coordinator**

Use the exact constructor:

```python
DiscoveryCoordinator(
    *,
    config: DiscoveryConfig,
    environment: Collector[EnvironmentSnapshot],
    hardware: Collector[HardwareSnapshot],
    software: Collector[SoftwareSnapshot],
    runtime: Collector[RuntimeSnapshot],
    resources: Collector[ResourceSnapshot],
    clock: Callable[[], datetime],
)
```

`collect() -> DiscoveryReport` validates the entire enabled list before any
execution, then collects once in configured order and consolidates through
`consolidate_collection_results()`. Unknown or duplicate names raise
`DiscoveryConfigurationError`; omitted valid collectors remain absent.

Use the registered port name for result and evidence identity. Convert
`UnsupportedDiscovery` and `CollectorFailure` to safe results with normalized
failure codes, `failure_message=None`, no arbitrary exception text, and evidence
from `discovery.coordinator` using `collector-exception`. Validate the exact
snapshot type for each port; mismatch becomes `FAILED` with
`snapshot-type-mismatch` and `collector-contract-validation`. Every Coordinator
timestamp comes from the injected aware UTC clock. Do not calculate health,
capabilities, identity, or security here.

- [ ] **Step 7: Implement strict local snapshot construction**

Create `IncompleteDiscoveryError` in `runtime.local_snapshot` and the exact
builder signature:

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

Require `SUCCESS` snapshots of the correct type for all five collectors and a
UTC-aware `created_at`. Incomplete input raises before health, Worker update, or
persistence. With complete input, call health once with `identity_ok=True` and
`security_ok=security_context.identity_integrity`, derive capabilities from the
runtime snapshot, and update the existing Worker through
`worker_registry.update_observation()`.

Preserve Worker and identity IDs, trust state and level, fingerprint, and Worker
provenance. Update health, capabilities, observed time, references, and status:
`HEALTHY/WARNING -> ACTIVE`, `DEGRADED -> DEGRADED`, `CRITICAL -> LOCKED`.
Do not add provenance or elevate trust.

Generate inventory and resources references as `sha256:<64 lowercase hex>` over
the complete `HardwareSnapshot` and `ResourceSnapshot` respectively, using
`model_dump(mode="json")` and `json.dumps(sort_keys=True,
separators=(",", ":"), ensure_ascii=False).encode("utf-8")`. Flatten report
evidence, deduplicate by exact equality, order by each evidence item's complete
canonical JSON, and return a deeply immutable `LocalRuntimeSnapshot`.

- [ ] **Step 8: Run specific GREEN and refactor verification**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_local_runtime.py tests\discovery\test_coordinator.py tests\runtime\test_local_snapshot.py -v
```

Review against spec and closed contracts. Do not modify `CollectionResult`, add
health or capabilities to `DiscoveryReport`, synthesize snapshots, use exception
collector names, elevate trust, or persist an incomplete report.

- [ ] **Step 9: Run final verification and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_local_runtime.py tests\discovery\test_coordinator.py tests\runtime\test_local_snapshot.py -v
.\.venv\Scripts\python.exe -m pytest -q
git diff --check
git add src/orchestrator/contracts/discovery.py src/orchestrator/discovery/coordinator.py src/orchestrator/runtime/local_snapshot.py tests/contracts/test_local_runtime.py tests/discovery/test_coordinator.py tests/runtime/test_local_snapshot.py
git diff --cached --check
git commit -m "feat: coordinate local runtime discovery"
```

---

### Task 12: Local Runtime Bootstrap and Events

**Files:**
- Modify: `docs/superpowers/specs/2026-09-11-orchestrator-v0.1-b-local-runtime-design.md`
- Modify: `docs/superpowers/plans/2026-09-11-orchestrator-v0.1-b-local-runtime.md`
- Modify: `src/orchestrator/contracts/events.py`
- Modify: `tests/contracts/test_events.py`
- Modify: `src/orchestrator/infrastructure/events/bus.py`
- Modify: `tests/infrastructure/events/test_bus.py`
- Modify: `src/orchestrator/runtime/bootstrap.py`
- Modify: `tests/runtime/test_bootstrap.py`
- Modify: `src/orchestrator/contracts/runtime.py`
- Create: `src/orchestrator/runtime/local_runtime.py`
- Modify: `src/orchestrator/runtime/__init__.py`
- Create: `tests/runtime/test_local_runtime.py`

**Interfaces:**
- Preserves: `EventBus.publish(event) -> None`.
- Adds: `EventDeliveryReport`, `EventDeliveryError`, `EventBus.publish_tracked()`, and `FoundationRuntime.transition_to()`.
- Produces: `LocalRuntime.bootstrap() -> LocalRuntimeSnapshot | None` and the approved `runtime.local.*` event chain.

**Phase A — Documentation checkpoint in Work**

Before implementation, update the spec and this plan with the final transition,
delivery, precondition, clock, UUID and EventBus decisions. Self-review both,
verify the 243-test baseline, run `git diff --check`, commit only these two
documentation files and confirm a clean working tree.

**Phase B — Foundation contracts in Cline**

- [ ] **Step 1: Write EventDeliveryReport contract tests**

Add deeply immutable contract tests for `event_id`, `subscriber_count`, `attempted_count` and `delivered_count`. Cover:

```text
0 <= delivered_count <= attempted_count <= subscriber_count
```

Reject negative or inconsistent counts and unknown fields.

- [ ] **Step 2: Write tracked EventBus tests**

Keep all historical `publish()` tests. Add tests for:

- zero subscribers returning `0/0/0`;
- all subscribers delivered;
- first handler failure producing zero delivery;
- failure after N successful deliveries;
- exact subscriber, attempted and delivered counts;
- stop on first failure;
- remaining handlers not invoked;
- `EventDeliveryError.report` availability;
- original handler exception preserved as `__cause__`;
- arbitrary handler text absent from the delivery report.

`EventDeliveryReport` belongs in `contracts.events`.
`EventDeliveryError` belongs with `EventBus` in `infrastructure.events.bus`.

- [ ] **Step 3: Write FoundationRuntime transition tests**

Cover the complete table:

```text
CREATED      -> INITIALIZING
INITIALIZING -> DEGRADED | LOCKED | FAILED
DEGRADED     -> LOCKED | FAILED
same state   -> same state
ANY          -> READY rejected
DEGRADED     -> INITIALIZING rejected
LOCKED       -> any different state rejected
FAILED       -> any different state rejected
```

Verify same-state is an idempotent no-op, invalid transitions raise `RuntimeError`, and existing bootstrap behavior uses `transition_to()`. Review that no direct `_state` assignment remains outside `__init__` and `transition_to()`.

- [ ] **Step 4: Run foundation RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_events.py tests\infrastructure\events\test_bus.py tests\runtime\test_bootstrap.py -v
```

Confirm failures arise from the missing delivery contract, tracked publication and transition API.

- [ ] **Step 5: Implement foundation contracts minimally**

Preserve `publish()` exactly. Implement `publish_tracked()` in subscriber order. Increment attempted immediately before invocation and delivered only after success. On first failure, stop and raise `EventDeliveryError(report) from original_error`. Cero subscribers is successful and is not an effective dispatch.

Implement `FoundationRuntime.transition_to()` as the sole state mutation owner after construction. Replace every internal direct assignment in bootstrap paths with this method. Do not add recovery or a path to `READY`.

- [ ] **Step 6: Run foundation GREEN**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\contracts\test_events.py tests\infrastructure\events\test_bus.py tests\runtime\test_bootstrap.py -v
git diff --check
```

- [ ] **Step 7: Phase C — Work checkpoint before LocalRuntime**

Work independently reviews:

- historical `publish()` compatibility;
- exact delivery counts and stop-on-first-failure;
- partial versus zero delivery;
- immutable reports and chained cause;
- complete transition table;
- `DEGRADED -> FAILED` and `DEGRADED -> LOCKED`;
- terminal `LOCKED` and `FAILED`;
- `READY` rejection;
- absence of direct state writes outside the owner.

Do not run a full suite at this checkpoint without a concrete reason. If a contract mismatch appears, stop and return to Chat before LocalRuntime.

**Phase D — LocalRuntime in Cline**

- [ ] **Step 8: Write LocalRuntime RED tests**

Define `LocalRuntimeFailureCode` in `contracts.runtime` with exactly:

```text
SECURITY_INTEGRITY_FAILED
WORKER_CONTINUITY_FAILED
DISCOVERY_INCOMPLETE
DISCOVERY_CONFIGURATION_FAILED
EVENT_PUBLICATION_FAILED
PERSISTENCE_FAILED
UNEXPECTED_RUNTIME_FAILURE
```

Write tests first for the constructor without an external EventBus and for the exact bootstrap signature accepting `Identity`, `SecurityContext`, display name and fingerprint string.

Cover successful order, one explicit `identity_to_snapshot()` conversion, one idempotent `register()` call before discovery, complete report, builder call, Worker update, returned snapshot and final `INITIALIZING` state.

Every LocalRuntime event must assert:

```text
source = "orchestrator.runtime.local"
provenance = {"component": "local_runtime"}
priority = 100
timestamp = aware UTC clock() result
```

Cover exact payloads for all eight approved event types. Verify a fresh provenance dict per event.

Causality tests must cover:

- first factory call creates correlation ID;
- one later factory call per event actually constructed;
- first causation ID equals correlation ID;
- effective delivery advances `_last_event_id`;
- zero subscribers succeeds without advancing it;
- partial delivery advances it to the partially delivered event;
- zero-delivery failure preserves the previous cause;
- no causation crosses independent boots.

- [ ] **Step 9: Add failure injection and Two-Boot tests**

Cover at least:

1. invalid security integrity -> `LOCKED`;
2. `WorkerContinuityError` -> `LOCKED`;
3. discovery configuration error -> `FAILED`;
4. required collector unsupported;
5. required collector failed;
6. `IncompleteDiscoveryError` -> `DEGRADED`;
7. builder or persistence I/O failure -> `FAILED`;
8. publication failure on `bootstrap.started`;
9. publication failure after Worker resolution;
10. partial delivery;
11. zero-delivery error;
12. failure of `runtime.local.failed`;
13. unexpected runtime exception;
14. zero subscribers successful publication;
15. naive and non-UTC clock results;
16. failure of `runtime.local.degraded` escalating `DEGRADED -> FAILED`;
17. failure of `runtime.local.locked` preserving `LOCKED` without another terminal event.

Each case verifies state, return value, permitted effects, event chain, persistence and absence of `READY`.

For invalid bootstrap precondition in `CREATED`, `DEGRADED`, `LOCKED` and `FAILED`, assert `RuntimeError` before UUID, clock, event, registry, discovery, builder or state changes.

The Two-Boot test uses two independent runtime instances with shared Worker persistence and the same system `Identity`. Assert stable worker IDs, one persisted Worker, fresh correlation and event IDs, isolated causal chains and no `READY`. Snapshots and content references may differ.

- [ ] **Step 10: Run LocalRuntime RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\runtime\test_local_runtime.py -v
```

Confirm failure is the missing `LocalRuntime` and approved behavior, while foundation-specific tests remain green.

- [ ] **Step 11: Implement LocalRuntime minimally**

Use:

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

Use only `foundation_runtime.event_bus.publish_tracked()` and
`foundation_runtime.transition_to()`. Never access `_state`. Validate the
`INITIALIZING` precondition before any effect. Convert identity once, resolve
Worker before discovery and publish events in the exact spec order.

An event is effectively dispatched iff delivered count is greater than zero.
Cero subscribers continues without changing `_last_event_id`. Event publication
failure transitions to `FAILED` where permitted and allows one
`runtime.local.failed` attempt. A failed `runtime.local.locked` publication keeps
`LOCKED` and triggers no second terminal event.

Publish `runtime.local.discovery.completed` for partial reports before the
builder. Map `IncompleteDiscoveryError` to `DEGRADED` and return `None`. Keep
persistence already completed on later failure; do not retry or roll back.

- [ ] **Step 12: Run LocalRuntime GREEN and refactor**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\runtime\test_local_runtime.py tests\contracts\test_events.py tests\infrastructure\events\test_bus.py tests\runtime\test_bootstrap.py -v
git diff --check
```

Review that no task creates `READY`, elevates trust, changes `Event.causation_id`,
modifies `CollectionResult`, modifies `LocalRuntimeSnapshot`, changes
`WorkerRegistry.register()`, retries work, or creates a second state machine.

- [ ] **Step 13: Phase E — Work final verification and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\runtime\test_local_runtime.py tests\contracts\test_events.py tests\infrastructure\events\test_bus.py tests\runtime\test_bootstrap.py -v
.\.venv\Scripts\python.exe -m pytest -q
git diff --check
git add src/orchestrator/contracts/events.py src/orchestrator/contracts/runtime.py src/orchestrator/infrastructure/events/bus.py src/orchestrator/runtime/bootstrap.py src/orchestrator/runtime/local_runtime.py src/orchestrator/runtime/__init__.py tests/contracts/test_events.py tests/infrastructure/events/test_bus.py tests/runtime/test_bootstrap.py tests/runtime/test_local_runtime.py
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
assert second.worker.trust_state is first.worker.trust_state
```

The second boot must preserve the persisted Worker's trust state. Neither
`register()` nor bootstrap elevates trust automatically.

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

Expected before final wiring corrections: failures identify missing fixture assembly or public factory exports. Add these public factories in `src/orchestrator/runtime/local_runtime.py`; do not alter domain rules to make fixtures pass:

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
git add pyproject.toml src/orchestrator/runtime/local_runtime.py tests/integration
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
