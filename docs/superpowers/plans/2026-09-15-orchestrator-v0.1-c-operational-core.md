# Orchestrator V0.1-C Operational Core Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Persist and qualify local capabilities, verify current operational readiness, and allow the existing foundation runtime to reach `READY` through one auditable gate without granting authorization or execution rights.

**Architecture:** V0.1-B local JSON persistence remains authoritative for System Identity and Worker continuity. V0.1-C adds a separate PostgreSQL operational authority behind repository and unit-of-work ports, then layers deterministic capability ingestion, qualification, readiness verification, and a single READY gate over immutable domain contracts. External probes and readiness checks run outside long-lived database transactions; claims, leases, revisions, decisions, and histories make every state change recoverable and auditable.

**Tech Stack:** Python 3.14.x, Pydantic 2.13.5, pytest 9.1.1, PostgreSQL, SQLAlchemy 2.x, Psycopg 3, Alembic, PowerShell-safe subprocess execution, Git on Windows.

**Spec:** `docs/superpowers/specs/2026-09-14-orchestrator-v0.1-c-operational-core-design.md`

## Global Constraints

- Start from `af2f2d5` on `feature/v0.1-c-operational-core`; never implement on `main` or V0.1-B.
- Preserve `main` at `031f93b` and `feature/v0.1-b-local-runtime` at `70ab5e4`.
- Bootstrap JSON persistence remains authoritative for System Identity, Worker Identity, and bootstrap-critical continuity.
- PostgreSQL is authoritative only for V0.1-C operational state and is required for productive `READY`.
- PostgreSQL must be configurable without Docker; SQLite is never a production fallback or a persistence-contract substitute.
- Use SQLAlchemy 2.x, Psycopg 3, Alembic, and explicit mappers; domain modules never import ORM or driver types.
- Startup and readiness never run migrations. Initial schema compatibility is `EXACT_REVISION`.
- All new domain contracts inherit `ContractModel`, reject extra fields, are deeply immutable, and contain no `dict`, `list`, `set`, `object`, `Any`, executable function, adapter, session, or ORM fields.
- All contractual and persisted datetimes are timezone-aware UTC; PostgreSQL columns use `TIMESTAMPTZ`.
- Generate new IDs and times through injected factories. Do not scatter `uuid4()` or direct wall-clock reads through domain services.
- `OBSERVED != QUALIFIED != READY != AUTHORIZED != EXECUTED` is invariant.
- `READY` indicates current operational readiness only. It grants no authorization, tool access, external access, autonomous action, or execution.
- Qualification uses deterministic policy and approved non-destructive probes. No LLM decision, arbitrary command, `shell=True`, elevation, or automatic `cmd.exe /c`.
- Never hold a PostgreSQL transaction open while an external probe or multi-check readiness evaluation runs.
- A run whose claim is lost or expired cannot persist results.
- Qualification and readiness claims use fixed 120-second leases; V0.1-C has no lease-renewal subsystem or distributed lock.
- Qualification TTL is profile-specific: 86400 seconds for Python, Git, PowerShell, and Windows; 300 for local storage; 3600 for Node, npm, VS Code, and Docker.
- The readiness report TTL is 120 seconds. Every initial Task 15 command probe uses a 5-second timeout; Task 15 defines no PostgreSQL qualification probe or timeout exception.
- Safe probe capture is capped at 4096 raw bytes before decoding, and sanitized diagnostic excerpts are capped at 512 characters.
- The local-storage minimum is exactly 104857600 bytes (100 MiB).
- Every current-state update uses optimistic concurrency. Histories, results, reports, checks, decisions, and audit records are append-only.
- `OperationalAuditRecord` is a generic, closed, append-only operational audit contract (spec C6). It is never a source of truth, never carries exception text, raw payloads, paths, commands, or secrets, and its `event_type`/`code` taxonomy accepts no free-form values.
- The C6 audit taxonomy is closed: a fact that no defined `event_type`/`code` can express requires an architectural decision before it is persisted, never a new code or a textual payload.
- Events, evidence, logs, and committed configuration never contain passwords, credential-bearing DSNs, raw environment dumps, unbounded stdout/stderr, personal paths, or exception text.
- `SecretReference`, `PostgreSQLConfig`, and `OperationalConfig` locally set `ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)`; `ContractModel` stays unchanged. Raw Pydantic `ValidationError` is internal-only: public boundaries never emit, log, persist, or place it in events or evidence, and structured extraction for sanitized public mapping uses `errors(include_input=False, include_context=False)`. Opaque `SecretReference` keys (e.g. `TEST_DB_PASSWORD`) may appear in serialized configuration; resolved secret values never enter contracts, `model_dump()`, `model_dump_json()`, public errors, logs, or evidence; the PostgreSQL target stays credential-free.
- `ReadyGate` is the only V0.1-C component allowed to request `INITIALIZING -> READY` through `FoundationRuntime.transition_to()`.
- Use TDD for every executable task: observe RED, implement minimum GREEN, refactor, run focused and regression tests, run `git diff --check`, and commit only fresh verified work.
- If implementation reveals a new architectural decision, contractual contradiction, or important tradeoff, stop before choosing and return to architectural Chat.

## Test Conventions

- Unit and fake-repository tests run with `pytest -q -m "not postgres_integration"`.
- Tests marked `postgres_integration` require a real PostgreSQL DSN in `ORCHESTRATOR_TEST_POSTGRES_DSN` and must never substitute SQLite.
- The final V0.1-C gate fails when `ORCHESTRATOR_TEST_POSTGRES_DSN` is absent.
- Docker may supply the test database for a developer, but no test or runtime code assumes Docker.
- Each commit stages only the files named by its task.

---

### Task 1: Common Operational Contracts and Deep-Immutability Guard

**Files:**
- Create: `src/orchestrator/operational/__init__.py`
- Create: `src/orchestrator/operational/contracts/__init__.py`
- Create: `src/orchestrator/operational/contracts/common.py`
- Create: `tests/operational/contracts/test_common.py`

**Interfaces:**
- Consumes: `ContractModel`, `ProvenanceEntry`, and the V0.1-B scalar-value pattern.
- Produces: `EvidenceEntry`, `SecretReference`, `RequirementLevel`, `SchemaCompatibilityPolicy`, `ThresholdEntry`, `ProviderConstraint`, `ProfileReference`, `require_utc_datetime()`, and canonical evidence ordering.

- [ ] **Step 1: Write the failing common-contract tests**

```python
def test_evidence_is_deeply_immutable_and_canonical() -> None:
    evidence = EvidenceEntry(
        source="qualification",
        key="runtime.version",
        normalized_value="3.14.6",
        output_digest=None,
        diagnostic_excerpt=None,
        observed_at=UTC_NOW,
        provenance=(ProvenanceEntry(key="method", value="probe"),),
    )
    assert canonical_evidence((evidence, evidence)) == (evidence,)
    with pytest.raises(ValidationError):
        evidence.key = "changed"


def test_common_contracts_require_utc_and_forbid_open_mutable_fields() -> None:
    with pytest.raises(ValidationError):
        EvidenceEntry(
            source="x", key="x", normalized_value=None,
            output_digest=None, diagnostic_excerpt=None,
            observed_at=datetime.now(), provenance=(),
        )
    assert_operational_models_are_deeply_immutable((EvidenceEntry, SecretReference))
```

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_common.py -v -p no:cacheprovider
```

Expected: collection fails with `ModuleNotFoundError: No module named 'orchestrator.operational'`.

- [ ] **Step 3: Implement the minimal common contracts**

```python
ScalarValue: TypeAlias = str | int | float | bool | None

class EvidenceEntry(ContractModel):
    source: str
    key: str
    normalized_value: ScalarValue
    output_digest: str | None
    diagnostic_excerpt: str | None
    observed_at: datetime
    provenance: tuple[ProvenanceEntry, ...]

class SecretReference(ContractModel):
    provider: str
    key: str

class RequirementLevel(StrEnum):
    REQUIRED = "REQUIRED"
    OPTIONAL = "OPTIONAL"

class SchemaCompatibilityPolicy(StrEnum):
    EXACT_REVISION = "EXACT_REVISION"
```

Validate UTC, `sha256:<64 lowercase hex>`, bounded diagnostic excerpts, sorted provenance, exact evidence deduplication, and canonical JSON ordering. Define `ThresholdEntry`, `ProviderConstraint`, and `ProfileReference` with only scalar/tuple fields described by the spec.

- [ ] **Step 4: Run GREEN and the architecture guard**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_common.py -v -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\contracts -q -p no:cacheprovider
git diff --check
```

Expected: focused tests and existing contract tests pass; diff check is silent.

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/__init__.py src/orchestrator/operational/contracts/__init__.py src/orchestrator/operational/contracts/common.py tests/operational/contracts/test_common.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_common.py tests\contracts -q -p no:cacheprovider
git commit -m "feat: define common operational contracts"
```

### Task 2: Capability Registry Contracts

**Files:**
- Create: `src/orchestrator/operational/contracts/capabilities.py`
- Create: `tests/operational/contracts/test_capabilities.py`
- Modify: `tests/operational/contracts/test_common.py`

**Interfaces:**
- Consumes: `EvidenceEntry`, `RequirementLevel`, `ProvenanceEntry`, and UTC validation from Task 1.
- Produces: `CapabilityRecordStatus`, `CapabilityFailureCode`, `CapabilityRecord`, `CapabilityAssessment`, `OperationalCapabilityRequirement`, and `OperationalProfile`.

- [ ] **Step 1: Write all capability invariant tests**

```python
def test_qualified_record_requires_complete_freshness_metadata() -> None:
    with pytest.raises(ValidationError):
        capability_record(
            status=CapabilityRecordStatus.QUALIFIED,
            provider_fingerprint=None,
            qualified_at=UTC_NOW,
            valid_until=UTC_NOW + timedelta(minutes=5),
            qualification_profile_version="1",
        )


def test_operational_profile_rejects_duplicate_capabilities() -> None:
    requirement = OperationalCapabilityRequirement(
        capability_id="runtime.python",
        requirement=RequirementLevel.REQUIRED,
        qualification_profile_version="1",
    )
    with pytest.raises(ValidationError):
        OperationalProfile(
            profile_id="worker.windows.local",
            profile_version="1",
            requirements=(requirement, requirement),
        )
```

Cover every status, failure-code requirement, timestamp relationship, positive revision, canonical tuples, and assessment history invariant.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_capabilities.py -v -p no:cacheprovider
```

Expected: import fails because `operational.contracts.capabilities` does not exist.

- [ ] **Step 3: Implement capability contracts exactly as the spec**

```python
class CapabilityRecordStatus(StrEnum):
    OBSERVED = "OBSERVED"
    QUALIFICATION_PENDING = "QUALIFICATION_PENDING"
    QUALIFIED = "QUALIFIED"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    REVOKED = "REVOKED"

class CapabilityFailureCode(StrEnum):
    OBSERVATION_INCOMPLETE = "OBSERVATION_INCOMPLETE"
    OBSERVATION_UNAVAILABLE = "OBSERVATION_UNAVAILABLE"
    QUALIFICATION_FAILED = "QUALIFICATION_FAILED"
    QUALIFICATION_DEGRADED = "QUALIFICATION_DEGRADED"
    ELIGIBILITY_REVOKED = "ELIGIBILITY_REVOKED"
```

Implement the exact record, assessment, requirement, and profile fields from the spec. Reject `AUTHORIZED`, invalid qualification metadata, duplicate requirement IDs, mutable values, and non-UTC timestamps.

- [ ] **Step 4: Run GREEN and regression tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_capabilities.py tests\operational\contracts\test_common.py -v -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\contracts -q -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/contracts/capabilities.py tests/operational/contracts/test_capabilities.py tests/operational/contracts/test_common.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts tests\contracts -q -p no:cacheprovider
git commit -m "feat: define capability registry contracts"
```

### Task 3: Qualification Contracts

**Files:**
- Create: `src/orchestrator/operational/contracts/qualification.py`
- Create: `tests/operational/contracts/test_qualification.py`
- Modify: `tests/operational/contracts/test_common.py`

**Interfaces:**
- Consumes: common and capability contracts from Tasks 1–2.
- Produces: `QualificationRun`, `QualificationRunStatus`, `QualificationProfile`, `ProbeDefinition`, `ProbeType`, `ProbeSafetyClass`, `OptionalFailureEffect`, `ProbeResult`, `ProbeOutcome`, and `ProbeFailureCode`.

- [ ] **Step 1: Write qualification lifecycle and safety tests**

```python
def test_required_and_optional_probe_ids_cannot_overlap() -> None:
    with pytest.raises(ValidationError):
        qualification_profile(required_probe_ids=("presence",), optional_probe_ids=("presence",))


def test_probe_result_outcome_controls_failure_code() -> None:
    assert probe_result(outcome=ProbeOutcome.PASS, failure_code=None).outcome is ProbeOutcome.PASS
    with pytest.raises(ValidationError):
        probe_result(outcome=ProbeOutcome.TIMEOUT, failure_code=None)


def test_terminal_run_requires_completion_and_cannot_have_active_shape() -> None:
    with pytest.raises(ValidationError):
        qualification_run(status=QualificationRunStatus.COMPLETED, completed_at=None)
```

Test every enum value, controlled mutation pairing, positive TTL/timeout/`max_output_bytes`/revision, UTC interval, and terminal/active run shape. Assert that the raw-output limit is expressed in bytes and that diagnostic excerpts are separate sanitized strings.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_qualification.py -v -p no:cacheprovider
```

Expected: import fails because the qualification contract module is absent.

- [ ] **Step 3: Implement exact immutable contracts**

```python
class ProbeOutcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNSUPPORTED = "UNSUPPORTED"
    TIMEOUT = "TIMEOUT"
    ERROR = "ERROR"

class OptionalFailureEffect(StrEnum):
    IGNORE = "IGNORE"
    DEGRADE = "DEGRADE"
```

Define the complete fields and validators from the spec. Required probe IDs must all pass for qualification; no contract contains callables or arbitrary command text.

- [ ] **Step 4: Run GREEN and deep-immutability regression**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_qualification.py tests\operational\contracts\test_common.py -v -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts tests\contracts -q -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/contracts/qualification.py tests/operational/contracts/test_qualification.py tests/operational/contracts/test_common.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts tests\contracts -q -p no:cacheprovider
git commit -m "feat: define qualification contracts"
```

### Task 4: Operational Readiness Contracts

**Files:**
- Create: `src/orchestrator/operational/contracts/readiness.py`
- Create: `tests/operational/contracts/test_readiness.py`
- Modify: `tests/operational/contracts/test_common.py`

**Interfaces:**
- Consumes: `EvidenceEntry`, `RequirementLevel`, `SchemaCompatibilityPolicy`, `ThresholdEntry`, `ProfileReference`, and `HealthState`.
- Produces: readiness check, policy, evaluation-record, report, status, and failure-code contracts.

- [ ] **Step 1: Write readiness invariant tests**

```python
def test_required_and_optional_checks_have_disjoint_status_shapes() -> None:
    with pytest.raises(ValidationError):
        readiness_check(requirement=RequirementLevel.REQUIRED, status=ReadinessCheckStatus.WARNING)
    with pytest.raises(ValidationError):
        readiness_check(requirement=RequirementLevel.OPTIONAL, status=ReadinessCheckStatus.FAIL)


def test_report_blockers_and_warnings_equal_check_projection() -> None:
    failed = readiness_check(check_id="database_schema", status=ReadinessCheckStatus.FAIL)
    with pytest.raises(ValidationError):
        readiness_report(checks=(failed,), blockers=(), overall_status=OperationalReadinessStatus.NOT_READY)
```

Cover all eleven fixed check IDs, optional prefix validation, UTC/TTL, sorted unique IDs, evaluation lifecycle, and report-status derivation.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_readiness.py -v -p no:cacheprovider
```

Expected: import fails because the readiness contracts are absent.

- [ ] **Step 3: Implement readiness contracts and validators**

```python
class OperationalReadinessStatus(StrEnum):
    READY_ELIGIBLE = "READY_ELIGIBLE"
    READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
    NOT_READY = "NOT_READY"

class ReadinessCheckStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    WARNING = "WARNING"
```

Define the exact spec fields, the twelve readiness failure codes, the three evaluation failure codes, report projections, and valid lifecycle shapes.

- [ ] **Step 4: Run GREEN and regression tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_readiness.py tests\operational\contracts\test_common.py -v -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts tests\contracts -q -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/contracts/readiness.py tests/operational/contracts/test_readiness.py tests/operational/contracts/test_common.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts tests\contracts -q -p no:cacheprovider
git commit -m "feat: define operational readiness contracts"
```

### Task 5: READY Gate and Audit Contracts

**Files:**
- Create: `src/orchestrator/operational/contracts/ready_gate.py`
- Create: `src/orchestrator/operational/contracts/audit.py`
- Create: `tests/operational/contracts/test_ready_gate.py`
- Create: `tests/operational/contracts/test_audit.py`
- Modify: `tests/operational/contracts/test_common.py`

**Interfaces:**
- Consumes: `SystemState`, `ProvenanceEntry`, UTC and digest validators.
- Produces: `ReadyGateOutcome`, `GateDenialCode`, `ReadyTransitionStatus`, `ReadyTransitionFailureCode`, `ReadyGateDecision`, `ReadyTransitionRecord`, `OperationalAuditEventType`, `OperationalAuditCode`, and a sanitized, append-only `OperationalAuditRecord`.

- [ ] **Step 1: Write gate lifecycle and audit tests**

```python
def test_granted_decision_has_no_reasons_and_denied_has_canonical_reasons() -> None:
    assert gate_decision(outcome=ReadyGateOutcome.GRANTED, reason_codes=()).reason_codes == ()
    with pytest.raises(ValidationError):
        gate_decision(outcome=ReadyGateOutcome.DENIED, reason_codes=())


def test_transition_record_only_represents_initializing_to_ready() -> None:
    with pytest.raises(ValidationError):
        transition_record(from_state=SystemState.CREATED, to_state=SystemState.READY)
```

Test `PENDING`/`APPLIED`/`FAILED`/`ABANDONED` shapes, revision, `created_at`/`updated_at` ordering, denial reason ordering and duplicates, evidence reference digest, `COMMON_MODELS` guards, the exact C6 audit taxonomy, and audit payload sanitization:

- the exact ten canonical `OperationalAuditEventType` values and the exact fifteen canonical `OperationalAuditCode` values, with no alias and no generic publication-failure member (`READY_GATE_PUBLICATION_FAILED` and `GATE_EVENT_PUBLICATION_FAILED` are asserted absent);
- exact `OperationalAuditRecord` field set and order, UTC `occurred_at`, naive rejection, non-empty canonical deduplicated provenance, mandatory `correlation_id`/`causation_id`, and the `causation_id == correlation_id` root case;
- `evidence_reference` accepted only as `sha256:<64 lowercase hex>` and `None` where C6 allows it, rejecting uppercase, wrong length, paths, and URLs;
- `capability_id` accepted only as a normalized provider-neutral ID bounded to 128 characters, rejecting empty, uppercase, malformed dot structure, and path-like values;
- the full closed event/code matrix, every permitted `READY_GATE_DENIED` denial code, mismatched event/code rejection, forbidden unrelated IDs per event type (`transition_id` required by `READY_GATE_GRANTED`, `READY_GATE_GRANTED_PUBLICATION_FAILED`, `READY_TRANSITION_APPLIED_PERSISTENCE_FAILED` and `RUNTIME_READY_PUBLICATION_FAILED`; `transition_id` forbidden by `READY_GATE_DENIED` and `READY_GATE_DENIED_PUBLICATION_FAILED`; `capability_id` forbidden by every gate event), extra-field rejection, mutation rejection, and nested provenance immutability;
- absence of `Any`/`object`/`dict`/`list`/`set` in the public model graph and absence of diagnostic or payload field names.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_ready_gate.py tests\operational\contracts\test_audit.py -v -p no:cacheprovider
```

Expected: gate and audit contract imports fail. Confirm the failure is caused only by the missing `ready_gate` and `audit` modules; a failure with any other cause is invalid RED.

- [ ] **Step 3: Implement gate and audit contracts**

```python
class ReadyGateOutcome(StrEnum):
    GRANTED = "GRANTED"
    DENIED = "DENIED"

class ReadyTransitionStatus(StrEnum):
    PENDING = "PENDING"
    APPLIED = "APPLIED"
    FAILED = "FAILED"
    ABANDONED = "ABANDONED"
```

Use the exact fields, enum values, and reason ordering from the spec (`C5 — READY Gate` and `C6 — Operational Audit`). `ReadyTransitionFailureCode` is the transition-row failure code and is never the audit `code`. `OperationalAuditRecord` stores only the fourteen C6 fields: IDs, typed event type and code, timestamps, correlation/causation IDs, optional capability ID and evidence reference, and immutable provenance; it stores no exception text, arbitrary mapping, path, command, or EventBus payload. Enforce the C6 invariants per event type, keep the taxonomy closed, and add no fields, enums, or free-form strings. Task 5 defines contracts only: no repository, event, service, persistence, or wiring code.

The canonical taxonomy is the corrected C6 one: exactly ten event types and fifteen codes, where `READY_GATE_GRANTED_PUBLICATION_FAILED`, `READY_GATE_DENIED_PUBLICATION_FAILED`, and `READY_TRANSITION_APPLIED_PERSISTENCE_FAILED` replace the removed generic `READY_GATE_PUBLICATION_FAILED`, and `GATE_GRANTED_EVENT_PUBLICATION_FAILED`, `GATE_DENIED_EVENT_PUBLICATION_FAILED`, and `TRANSITION_APPLIED_PERSISTENCE_FAILED` replace the removed generic `GATE_EVENT_PUBLICATION_FAILED`. No alias and no generic publication-failure member is retained: the GRANTED and DENIED publication failures are distinct facts, and the DENIED one never carries a `transition_id`.

Also extend `COMMON_MODELS` in `tests/operational/contracts/test_common.py` with `ReadyGateDecision`, `ReadyTransitionRecord`, and `OperationalAuditRecord` so the shared structural, deep-immutability, and forbidden-annotation guards cover them. Task 5 validates record shape only: the `PENDING -> APPLIED | FAILED | ABANDONED` transition table and terminal immutability are enforced by the versioned repository and gate tasks (12–13, 29–30), exactly as `ReadinessEvaluationRecord` shape is separated from Task 27 lifecycle enforcement.

- [ ] **Step 4: Run GREEN and all operational-contract tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_ready_gate.py tests\operational\contracts\test_audit.py tests\operational\contracts\test_common.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts tests\contracts -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/contracts/ready_gate.py src/orchestrator/operational/contracts/audit.py tests/operational/contracts/test_ready_gate.py tests/operational/contracts/test_audit.py tests/operational/contracts/test_common.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts tests\contracts -q -p no:cacheprovider
git commit -m "feat: define ready gate contracts"
```

### Task 6: PostgreSQL Configuration and Secret Resolution

**Files:**
- Modify: `pyproject.toml`
- Modify: `src/orchestrator/config/models.py`
- Modify: `src/orchestrator/config/loader.py`
- Create: `src/orchestrator/operational/ports/secrets.py`
- Create: `src/orchestrator/infrastructure/operational/__init__.py`
- Create: `src/orchestrator/infrastructure/operational/secrets.py`
- Create: `tests/config/test_operational_config.py`
- Create: `tests/infrastructure/operational/test_secrets.py`

**Interfaces:**
- Consumes: `SecretReference`, immutable config loading, and an injected environment mapping.
- Produces: `PostgreSQLConfig`, `OperationalConfig`, `SecretResolver`, and `EnvironmentSecretResolver.resolve(reference) -> str`.

- [ ] **Step 1: Write RED tests for safe configuration and resolution**

```python
def test_postgres_config_separates_target_from_secret() -> None:
    config = PostgreSQLConfig(
        target="postgresql+psycopg://db.example/orchestrator",
        secret=SecretReference(provider="environment", key="TEST_DB_PASSWORD"),
        required_revision="0001_v01c_operational_core",
    )
    # Structural/value checks: the opaque reference key may appear, the
    # resolved secret value must not.
    assert config.model_dump() == {
        "target": "postgresql+psycopg://db.example/orchestrator",
        "secret": {"provider": "environment", "key": "TEST_DB_PASSWORD"},
        "required_revision": "0001_v01c_operational_core",
    }
    assert "TEST_DB_PASSWORD" in config.model_dump_json()
    assert "v0_1_c_test_secret_7F3A91" not in config.model_dump_json()


def test_direct_validation_errors_hide_rejected_input() -> None:
    sensitive_target = (
        "postgresql+psycopg://db-user:db-password@db.example/orchestrator"
    )
    with pytest.raises(ValidationError) as captured:
        PostgreSQLConfig(
            target=sensitive_target,
            secret=SecretReference(provider="environment", key="TEST_DB_PASSWORD"),
            required_revision="0001_v01c_operational_core",
        )
    message = str(captured.value)
    assert "input_value=" not in message
    assert "input_type=" not in message
    assert sensitive_target not in message
    assert "db-password" not in message

    with pytest.raises(ValidationError) as captured:
        OperationalConfig(
            postgresql={
                "target": sensitive_target,
                "secret": {"provider": "environment", "key": "TEST_DB_PASSWORD"},
                "required_revision": "0001_v01c_operational_core",
            },
        )
    message = str(captured.value)
    assert "input_value=" not in message
    assert "input_type=" not in message
    assert sensitive_target not in message


def test_validation_errors_hide_secret_reference_input() -> None:
    with pytest.raises(ValidationError) as captured:
        SecretReference(
            provider="environment",
            key="TEST_DB_PASSWORD",
            value="v0_1_c_test_secret_7F3A91",
        )
    message = str(captured.value)
    assert "input_value=" not in message
    assert "v0_1_c_test_secret_7F3A91" not in message

    sanitized = captured.value.errors(
        include_input=False,
        include_context=False,
    )
    assert all("input" not in error and "ctx" not in error for error in sanitized)


def test_environment_secret_resolver_reads_only_named_key() -> None:
    resolver = EnvironmentSecretResolver({"TEST_DB_PASSWORD": "secret", "OTHER": "ignore"})
    assert resolver.resolve(SecretReference(provider="environment", key="TEST_DB_PASSWORD")) == "secret"
```

Test unknown providers, missing secret keys, credential-bearing targets, environment allowlists, and sanitized exception messages.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\config\test_operational_config.py tests\infrastructure\operational\test_secrets.py -v -p no:cacheprovider
```

Expected: config and secret-resolver symbols are missing.

- [ ] **Step 3: Add dependencies and minimal implementation**

```toml
dependencies = [
    "pydantic==2.13.5",
    "SQLAlchemy>=2.0,<3.0",
    "psycopg[binary]>=3.0,<4.0",
    "alembic>=1.0,<2.0",
]
```

Add the `postgres_integration` pytest marker. Reject targets containing a password or user-info secret. Resolve secrets only at adapter connection time and never retain the resolved value on a contract. Set `hide_input_in_errors=True` locally on `SecretReference`, `PostgreSQLConfig`, and `OperationalConfig` (each keeps `frozen=True` and `extra="forbid"`; `ContractModel` is not modified) so `str(ValidationError)` never echoes rejected input, and keep raw `ValidationError` internal-only: map structured details through `errors(include_input=False, include_context=False)` into the existing sanitized public errors.

- [ ] **Step 4: Install, run GREEN, and run configuration regressions**

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest tests\config tests\infrastructure\operational\test_secrets.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add pyproject.toml src/orchestrator/config/models.py src/orchestrator/config/loader.py src/orchestrator/operational/ports/secrets.py src/orchestrator/infrastructure/operational/__init__.py src/orchestrator/infrastructure/operational/secrets.py tests/config/test_operational_config.py tests/infrastructure/operational/test_secrets.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git commit -m "feat: configure operational persistence securely"
```

### Task 7: Capability Observation Ingestor

**Files:**
- Create: `src/orchestrator/operational/capability_ingestion.py`
- Create: `tests/operational/test_capability_ingestion.py`

**Interfaces:**
- Consumes: `LocalRuntimeSnapshot`, operational capability contracts, a canonical state-directory path, and injected digest logic.
- Produces: `CapabilityObservationIngestor.ingest(snapshot, state_directory, existing) -> tuple[CapabilityRecord, ...]`.

- [ ] **Step 1: Write mapping, privacy, and merge RED tests**

```python
def test_ingestion_keeps_node_and_npm_separate(runtime_snapshot) -> None:
    records = ingestor.ingest(runtime_snapshot, STATE_DIR, ())
    assert {record.capability_id for record in records} >= {"runtime.node", "runtime.npm"}


def test_ingestion_preserves_fresh_qualification_and_revocation(runtime_snapshot) -> None:
    records = ingestor.ingest(runtime_snapshot, STATE_DIR, (QUALIFIED_PYTHON, REVOKED_GIT))
    assert find(records, "runtime.python").status is CapabilityRecordStatus.QUALIFIED
    assert find(records, "vcs.git").status is CapabilityRecordStatus.REVOKED
```

Test the seven runtime mappings, `os.windows`, `storage.local`, version/path/fingerprint changes, disappeared providers, active pending claims, canonical ordering, and absence of personal paths in references/evidence.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_capability_ingestion.py -v -p no:cacheprovider
```

Expected: `CapabilityObservationIngestor` is missing.

- [ ] **Step 3: Implement deterministic ingestion**

```python
class CapabilityObservationIngestor:
    def ingest(
        self,
        snapshot: LocalRuntimeSnapshot,
        state_directory: Path,
        existing: tuple[CapabilityRecord, ...],
    ) -> tuple[CapabilityRecord, ...]:
        observed = derive_observed_records(snapshot, state_directory)
        return merge_existing_records(observed, existing)
```

Implement the exact mapping and merge table from the spec. Provider reference hashes name+normalized path; provider fingerprint additionally hashes version+architecture. Do not call V0.1-B `observe_capabilities()` to reconstruct Node/npm identity.

- [ ] **Step 4: Run GREEN and V0.1-B regression tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_capability_ingestion.py tests\capabilities\test_discovery.py tests\runtime\test_local_snapshot.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/capability_ingestion.py tests/operational/test_capability_ingestion.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_capability_ingestion.py tests\capabilities\test_discovery.py tests\runtime\test_local_snapshot.py -q -p no:cacheprovider
git commit -m "feat: ingest operational capability observations"
```

### Task 8: Operational Persistence Ports

**Files:**
- Create: `src/orchestrator/operational/ports/__init__.py`
- Create: `src/orchestrator/operational/ports/persistence.py`
- Create: `src/orchestrator/operational/ports/probes.py`
- Create: `src/orchestrator/operational/ports/schema.py`
- Create: `tests/operational/test_ports.py`

**Interfaces:**
- Consumes: every operational contract from Tasks 1–5.
- Produces: repository protocols, `OperationalUnitOfWork`, `OperationalUnitOfWorkFactory`, `ProbeRunner`, `SchemaRevisionReader`, and typed persistence errors.

`SchemaRevisionReader.current_revision() -> tuple[str, ...]` observes every current Alembic head. An existing version table with zero rows yields `()`; one row yields a singleton tuple; multiple rows yield all heads in ascending lexical order without silent deduplication. A missing table or read failure raises sanitized `OperationalPersistenceError`. The reader never chooses compatibility, migrates, or repairs.

- [ ] **Step 1: Write fake implementations that prove the ports are usable**

```python
def test_uow_rolls_back_without_commit() -> None:
    uow = FakeOperationalUnitOfWork()
    with uow:
        uow.capabilities.add(OBSERVED_PYTHON)
    assert uow.rolled_back is True


def test_repository_update_requires_expected_revision() -> None:
    repository = FakeCapabilityRepository((OBSERVED_PYTHON,))
    with pytest.raises(OptimisticConcurrencyError):
        repository.put(UPDATED_PYTHON, expected_revision=99)
```

Exercise every method signature with concrete immutable contracts. Include get/list/add/put, fixed 120-second claims, terminal run updates, report existence, append-only histories, transition updates, and audit append. Both `claim(...)` signatures receive `started_at` and `lease_expires_at` without `now`; `started_at` is the authoritative acquisition-time liveness instant, while both `require_owned_live_*_for_update(..., now)` methods retain explicit `now`. `ReadinessRepository.add_report(report)` owns persistence of `report.evidence`, `add_checks(report_id, checks)` requires the explicit association key, and no `add_evidence` method exists. No lease-renewal port belongs to V0.1-C.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_ports.py -v -p no:cacheprovider
```

Expected: port modules and typed errors are missing.

- [ ] **Step 3: Define narrow protocols and errors**

```python
class OperationalUnitOfWork(Protocol):
    capabilities: CapabilityRepository
    qualifications: QualificationRepository
    readiness: ReadinessRepository
    ready_gate: ReadyGateRepository
    audit: OperationalAuditRepository
    def commit(self) -> None: ...
    def rollback(self) -> None: ...

class OperationalPersistenceError(RuntimeError): ...
class OptimisticConcurrencyError(OperationalPersistenceError): ...
class ClaimUnavailableError(OperationalPersistenceError): ...
class AppendOnlyConflictError(OperationalPersistenceError): ...
```

Keep bootstrap identity and Worker repositories out of this UoW.

- [ ] **Step 4: Run GREEN and type-shape regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_ports.py tests\operational\contracts -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/ports/__init__.py src/orchestrator/operational/ports/persistence.py src/orchestrator/operational/ports/probes.py src/orchestrator/operational/ports/schema.py tests/operational/test_ports.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_ports.py tests\operational\contracts -q -p no:cacheprovider
git commit -m "feat: define operational persistence ports"
```

### Task 9: SQLAlchemy Models and Explicit Mappers

**Files:**
- Create: `src/orchestrator/infrastructure/operational/postgresql/__init__.py`
- Create: `src/orchestrator/infrastructure/operational/postgresql/models.py`
- Create: `src/orchestrator/infrastructure/operational/postgresql/mappers.py`
- Create: `tests/infrastructure/operational/postgresql/test_mappers.py`

**Interfaces:**
- Consumes: immutable operational contracts and SQLAlchemy 2 declarative mapping.
- Produces: ORM models for capability records/assessments, qualification runs/results, readiness evaluations/reports/checks/evidence, gate decisions/transitions, and audit records; explicit `to_row()`/`from_row()` mappers.

- [ ] **Step 1: Write round-trip and dependency-boundary tests**

```python
@pytest.mark.parametrize("contract, mapper", ALL_OPERATIONAL_MAPPER_CASES)
def test_mapper_round_trip_preserves_contract(contract, mapper) -> None:
    assert mapper.from_row(mapper.to_row(contract)) == contract


def test_domain_does_not_import_sqlalchemy_or_psycopg() -> None:
    for path in Path("src/orchestrator/operational").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "sqlalchemy" not in source.lower()
        assert "psycopg" not in source.lower()
```

Test enum, UUID, UTC, tuples, JSON scalar evidence, revisions, nullability, and canonical ordering across every model.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_mappers.py -v -p no:cacheprovider
```

Expected: PostgreSQL model and mapper modules are absent.

- [ ] **Step 3: Implement SQLAlchemy models and explicit mappers**

```python
class Base(DeclarativeBase):
    pass

class CapabilityRecordRow(Base):
    __tablename__ = "capability_records"
    worker_id: Mapped[UUID]
    capability_id: Mapped[str]
    provider_reference: Mapped[str]
    revision: Mapped[int]
```

Use composite uniqueness for current capability identity, UUID-native columns, `TIMESTAMPTZ`, non-negative checks, explicit enum strings, and JSON only for canonical arrays of scalar evidence/provenance. ORM types never appear in mapper return contracts.

- [ ] **Step 4: Run GREEN and import-boundary tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_mappers.py tests\operational\contracts -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/infrastructure/operational/postgresql/__init__.py src/orchestrator/infrastructure/operational/postgresql/models.py src/orchestrator/infrastructure/operational/postgresql/mappers.py tests/infrastructure/operational/postgresql/test_mappers.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_mappers.py tests\operational\contracts -q -p no:cacheprovider
git commit -m "feat: map operational contracts to PostgreSQL"
```

### Task 10: Alembic Operational Schema

**Files:**
- Create: `alembic.ini`
- Create: `migrations/env.py`
- Create: `migrations/script.py.mako`
- Create: `migrations/versions/0001_v01c_operational_core.py`
- Create: `tests/infrastructure/operational/postgresql/test_migration_metadata.py`

**Interfaces:**
- Consumes: Task 9 SQLAlchemy metadata and sanitized PostgreSQL configuration.
- Produces: exact Alembic head `0001_v01c_operational_core` and all operational tables/indexes/constraints.

- [ ] **Step 1: Write migration metadata RED tests**

```python
def test_initial_revision_and_model_metadata_cover_same_tables() -> None:
    assert ALEMBIC_HEAD == "0001_v01c_operational_core"
    assert set(Base.metadata.tables) == EXPECTED_OPERATIONAL_TABLES


def test_startup_code_contains_no_alembic_upgrade_call() -> None:
    for path in Path("src/orchestrator").rglob("*.py"):
        assert "command.upgrade" not in path.read_text(encoding="utf-8")
```

Define `EXPECTED_OPERATIONAL_TABLES` explicitly from the spec authority list and assert revision, PKs, FKs, unique keys, revision checks, lease indexes, and timestamp column timezone settings.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_migration_metadata.py -v -p no:cacheprovider
```

Expected: Alembic files and revision metadata are absent.

- [ ] **Step 3: Create the exact initial migration**

```python
revision = "0001_v01c_operational_core"
down_revision = None

def upgrade() -> None:
    create_capability_tables()
    create_qualification_tables()
    create_readiness_tables()
    create_ready_gate_tables()
    create_audit_tables()
```

Define those five private migration helpers in the same revision. Each helper uses explicit `op.create_table()`, `op.create_index()`, foreign keys, unique keys, revision checks, lease indexes, and UTC timestamp columns for its authority group. The matching `downgrade()` drops objects in reverse dependency order. Do not use runtime auto-create in productive startup. The test must inspect Alembic operations or migration source without requiring a database yet.

- [ ] **Step 4: Run GREEN and metadata regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_migration_metadata.py tests\infrastructure\operational\postgresql\test_mappers.py -q -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add alembic.ini migrations/env.py migrations/script.py.mako migrations/versions/0001_v01c_operational_core.py tests/infrastructure/operational/postgresql/test_migration_metadata.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql -q -m "not postgres_integration" -p no:cacheprovider
git commit -m "feat: define operational PostgreSQL schema"
```

### Task 11: PostgreSQL Connection and Exact Schema Policy

**Files:**
- Create: `src/orchestrator/infrastructure/operational/postgresql/database.py`
- Create: `src/orchestrator/infrastructure/operational/postgresql/schema.py`
- Create: `tests/infrastructure/operational/postgresql/test_database.py`
- Create: `tests/infrastructure/operational/postgresql/test_schema.py`

**Interfaces:**
- Consumes: `PostgreSQLConfig`, `SecretResolver`, `SchemaCompatibilityPolicy`, and `SchemaRevisionReader`.
- Produces: sanitized engine factory, `PostgreSQLSchemaRevisionReader.current_revision()`, and `schema_is_compatible(required, current, policy) -> bool`.

The reader returns `tuple[str, ...]`: `()` for an existing empty version table, a singleton for one head, and every observed head in ascending lexical order for multiple rows, without silent deduplication. A missing version table or connection/driver/query/read failure raises sanitized `OperationalPersistenceError`. Compatibility remains separate: `EXACT_REVISION` accepts only `current == (required,)`. Neither the reader nor the policy migrates or repairs schema.

- [ ] **Step 1: Write fake-engine RED tests**

```python
def test_exact_revision_accepts_only_one_exact_head() -> None:
    assert schema_is_compatible("0001", ("0001",), SchemaCompatibilityPolicy.EXACT_REVISION)
    assert not schema_is_compatible("0001", ("0002",), SchemaCompatibilityPolicy.EXACT_REVISION)
    assert not schema_is_compatible("0001", ("0001", "0002"), SchemaCompatibilityPolicy.EXACT_REVISION)


def test_connection_errors_do_not_expose_secret() -> None:
    with pytest.raises(OperationalPersistenceError) as captured:
        connect_with_secret("very-secret")
    assert "very-secret" not in str(captured.value)
```

Cover missing Alembic table, no head, multiple heads, driver failure, read transaction, close behavior, and no migration call.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_database.py tests\infrastructure\operational\postgresql\test_schema.py -v -p no:cacheprovider
```

Expected: database and schema adapters are missing.

- [ ] **Step 3: Implement connection and schema readers**

```python
def build_operational_engine(config: PostgreSQLConfig, resolver: SecretResolver) -> Engine:
    secret = resolver.resolve(config.secret)
    url = inject_password_without_logging(config.target, secret)
    return create_engine(url, pool_pre_ping=True)

def schema_is_compatible(required: str, current: tuple[str, ...], policy: SchemaCompatibilityPolicy) -> bool:
    return policy is SchemaCompatibilityPolicy.EXACT_REVISION and current == (required,)
```

Dispose secret-bearing URL objects after engine creation and sanitize all adapter errors.

- [ ] **Step 4: Run GREEN and security regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_database.py tests\infrastructure\operational\postgresql\test_schema.py tests\infrastructure\operational\test_secrets.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/infrastructure/operational/postgresql/database.py src/orchestrator/infrastructure/operational/postgresql/schema.py tests/infrastructure/operational/postgresql/test_database.py tests/infrastructure/operational/postgresql/test_schema.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational -q -m "not postgres_integration" -p no:cacheprovider
git commit -m "feat: verify operational database schema"
```

### Task 12: PostgreSQL Repositories and Unit of Work

**Files:**
- Create: `src/orchestrator/infrastructure/operational/postgresql/repositories.py`
- Create: `src/orchestrator/infrastructure/operational/postgresql/uow.py`
- Create: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`
- Create: `tests/infrastructure/operational/postgresql/test_uow_unit.py`

**Interfaces:**
- Consumes: Task 8 ports, Task 9 mappers, and an injected SQLAlchemy session factory.
- Produces: PostgreSQL repository implementations and `SqlAlchemyOperationalUnitOfWork`.

`QualificationRepository.claim(key, run_id, profile_version, started_at, lease_expires_at)` receives the profile version selected by `QualificationEngine` and persists that exact value in the new `QualificationRun`; it never derives, defaults, normalizes, or selects the version from `CapabilityKey`, `CapabilityRecord`, a catalog, or a constant. `CapabilityRecord.qualification_profile_version` may legitimately be `None` before qualification. This claim and `ReadinessRepository.claim(system_identity_id, worker_id, evaluation_id, operational_profile_id, operational_profile_version, started_at, lease_expires_at)` use `started_at` as both the new claim timestamp and the authoritative instant for evaluating an existing claim. Readiness orchestration selects and supplies both operational profile fields; the repository persists them verbatim without lookup, inference, default, or normalization. An existing lease is live when `lease_expires_at > started_at` and expired when `lease_expires_at <= started_at`; claim acquisition never reads an implicit clock. The later `require_owned_live_*_for_update(..., now)` operations keep their explicit `now` parameter.

Readiness claims serialize by `(system_identity_id, worker_id)` using the infrastructure-only PostgreSQL table `readiness_claim_locks` (two non-null UUID columns, composite primary key, no domain state or lease). Inside one operational UoW, `SqlReadinessRepository.claim()` inserts that key with `ON CONFLICT DO NOTHING`, locks its row with `FOR UPDATE`, and only then inspects or inserts the active evaluation. The caller supplies no pre-lock. A forward Alembic revision adds the table; exact schema-head compatibility remains required and startup never migrates automatically. Task 12 session doubles check requested operations and order, not actual PostgreSQL concurrency.

`ReadinessRepository.add_report(report)` persists the report row and its evidence JSON. `ReadinessRepository.add_checks(report_id, checks)` persists child rows using the supplied `report_id`; there is no `add_evidence` operation and no repository-local current-report context.

- [ ] **Step 1: Write session-double RED tests**

```python
def test_uow_commit_and_rollback_are_mutually_explicit(session_factory) -> None:
    with SqlAlchemyOperationalUnitOfWork(session_factory) as uow:
        uow.commit()
    assert session_factory.session.commits == 1
    assert session_factory.session.closed


def test_exit_without_commit_rolls_back(session_factory) -> None:
    with SqlAlchemyOperationalUnitOfWork(session_factory):
        pass
    assert session_factory.session.rollbacks == 1
```

Test all repository methods with fake SQLAlchemy result objects, mapper calls, typed errors, session ownership, and bootstrap repository exclusion. Pin claim liveness at both boundaries (`existing.lease_expires_at > started_at` rejects; equality and earlier expiry permit atomic replacement and mark the superseded row `ABANDONED`). Pin `add_report(report)` evidence persistence and `add_checks(report_id, checks)` association, and assert that no hidden last-report state or separate evidence-writing path exists.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py tests\infrastructure\operational\postgresql\test_uow_unit.py -v -p no:cacheprovider
```

Expected: repository and UoW adapters are missing.

- [ ] **Step 3: Implement minimal repositories and UoW**

```python
class SqlAlchemyOperationalUnitOfWork:
    def __enter__(self) -> Self:
        self.session = self._session_factory()
        self.capabilities = SqlCapabilityRepository(self.session)
        self.qualifications = SqlQualificationRepository(self.session)
        self.readiness = SqlReadinessRepository(self.session)
        self.ready_gate = SqlReadyGateRepository(self.session)
        self.audit = SqlOperationalAuditRepository(self.session)
        return self
```

Translate SQLAlchemy/driver errors once at the adapter boundary. Do not catch typed domain errors and rewrite them as generic failures.

Implement claim acquisition as one database-authoritative atomic operation: reject a live incompatible row using the incoming `started_at`, or replace an expired row while marking it `ABANDONED`, without reading a system clock. Persist report evidence only through `add_report(report)` and require the explicit `report_id` in `add_checks(report_id, checks)`.

The audit repository persists exactly the closed C6 taxonomy through the Task 9 mappers: it maps the ten `OperationalAuditEventType` values and the fifteen `OperationalAuditCode` values verbatim and introduces no additional event type, alias, generic publication-failure member, or nullable-ID relaxation.

The audit repository is append-only: it exposes append, get, and typed query/list only, and never update, delete, replace, or upsert. A retry with the same `audit_id` and identical canonical content may be idempotent; divergent content with the same ID is rejected.

- [ ] **Step 4: Run GREEN and regression tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py tests\infrastructure\operational\postgresql\test_uow_unit.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/infrastructure/operational/postgresql/repositories.py src/orchestrator/infrastructure/operational/postgresql/uow.py tests/infrastructure/operational/postgresql/test_repositories_unit.py tests/infrastructure/operational/postgresql/test_uow_unit.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql -q -m "not postgres_integration" -p no:cacheprovider
git commit -m "feat: persist operational state transactionally"
```

### Task 13: Persistence Concurrency Traceability Checkpoint

**Status:** `CLOSED BY SUPERSESSION`

**Files:**
- Modify: `docs/superpowers/plans/2026-09-15-orchestrator-v0.1-c-operational-core.md`

**Interfaces:**
- Consumes: completed Task 12 deterministic persistence contract and final verification.
- Produces: explicit ownership traceability from Task 12 to the real-PostgreSQL concurrency gate in Task 31; no production code or tests.

Task 12 already owns and verifies the deterministic repository semantics that the previous Task 13 text duplicated:

- revision-conditioned current-state updates;
- zero affected rows mapped to `OptimisticConcurrencyError`;
- exact `expected_revision + 1` advancement without retry or last-write-wins behavior;
- append-only insertion for histories, results, reports, explicitly report-associated checks, decisions, and audit records;
- canonical identical retry as a no-op and divergent same-ID content as `AppendOnlyConflictError`, with the original row unchanged;
- explicit readiness report/check association through `report_id`;
- deterministic qualification and readiness claim/lock ordering;
- immutable operational audit records with no update, replace, merge, or delete path;
- unit-of-work ownership of transaction control; and
- sanitized persistence failures without DSNs, SQL, credentials, driver details, or raw exception text.

Task 13 is therefore a documentation-only supersession checkpoint. It does not modify repositories or the unit of work, create `test_concurrency_unit.py` or `test_append_only_unit.py`, reimplement compare-and-swap or append-only behavior, or execute the real PostgreSQL gate.

Task 31 owns verification of those semantics under real PostgreSQL transactions and adversarial interleavings. It verifies Task 12 behavior without redefining it. If that gate exposes an implementation defect, stop Task 31 and return the focused correction to the task that owns the affected behavior; do not silently repair production code inside Task 31.

After this documentation checkpoint, Task 14 is the next implementation task.

### Task 14: Capability Registry State Transitions and Revocation

**Files:**
- Create: `src/orchestrator/operational/capability_registry.py`
- Create: `tests/operational/test_capability_registry.py`
- Modify: `src/orchestrator/operational/contracts/audit.py`
- Modify: `tests/operational/contracts/test_audit.py`

**Interfaces:**
- Consumes: canonical `CapabilityRecord` candidates from `CapabilityObservationIngestor`, `CapabilityKey`, `OperationalUnitOfWorkFactory`, system identity, and injected clock/UUID factories.
- Produces: deterministic durable ingestion, read access, explicit revocation/clear transitions, stable domain errors, and atomic C6 audit records.

The exact public surface is:

```python
class InvalidCapabilityTransition(RuntimeError): ...
class InvalidCapabilityCandidate(RuntimeError): ...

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

    def get_current(self, key: CapabilityKey) -> CapabilityRecord | None: ...

    def list_current(self, worker_id: UUID) -> tuple[CapabilityRecord, ...]: ...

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

- [ ] **Step 1: Write complete Registry and audit-taxonomy RED tests**

In `test_capability_registry.py`, cover every item below with controlled UoW/repository doubles and no PostgreSQL dependency:

- Registry accepts canonical records and never reinterprets raw snapshots or modifies `CapabilityObservationIngestor`.
- New `OBSERVED`, `DEGRADED`, and `UNAVAILABLE` candidates persist unchanged through `add`; `UNAVAILABLE` may validly retain `provider_fingerprint=None`. A new candidate requires revision 1 and rejects new `QUALIFIED`, `QUALIFICATION_PENDING`, and `REVOKED` states with `InvalidCapabilityCandidate`.
- Canonical equality compares every record field except revision. An unchanged candidate requires the durable revision and is no-op; a changed candidate requires `current.revision + 1` and calls `put(candidate, expected_revision=current.revision)`. Invalid revision cases raise the exact stable candidate errors before add/put.
- Candidate technical status/failure code, including a canonically preserved `QUALIFIED`, is never coerced. Durable `REVOKED` and `QUALIFICATION_PENDING` records remain entirely protected.
- Candidate processing uses `worker_id.bytes`, `capability_id`, `provider_reference`; one UoW and one commit cover a mutating batch, while an all-no-op batch need not commit. An intermediate failure leaves no partial durability.
- `get_current` returns record/`None`; `list_current` returns a tuple ordered by `capability_id`, `provider_reference`; neither commits.
- Every allowed source (`OBSERVED`, `QUALIFICATION_PENDING`, `QUALIFIED`, `DEGRADED`, and `UNAVAILABLE` with non-null fingerprint) revokes to a valid `REVOKED` record. Preserve the key and technical/history-bearing fields, keep `observed_at`, set `failure_code=ELIGIBILITY_REVOKED`, and clear `qualified_at`, `valid_until`, `qualification_profile_version`, and `dependency_fingerprint`.
- `UNAVAILABLE(provider_fingerprint=None)` fails exactly with `InvalidCapabilityTransition("revoke requires a capability with a provider fingerprint")` after `require_for_update` and before put/audit/commit. The durable record remains unchanged. Never synthesize a fingerprint.
- Repeated revoke is idempotent without put, revision increment, audit, or required commit. Every registry-created `REVOKED` has non-null fingerprint.
- Clear accepts only `REVOKED`, produces valid `OBSERVED`, preserves technical fields/fingerprint/evidence and `observed_at`, sets `failure_code=None`, and keeps all qualification-current fields and `dependency_fingerprint` in `None`. Other states raise `InvalidCapabilityTransition("clear_revocation requires REVOKED capability")` before put/audit/commit.
- Both real transitions use `put(..., expected_revision=current.revision)`, then `audit.append`, then one commit in the same UoW. Audit/commit failures roll back the transition; `OptimisticConcurrencyError` propagates without retry.
- Audit uses constructor `system_identity_id`, `uuid_factory()` audit ID, one `clock()` value, exact correlation, explicit causation or correlation fallback, `evidence_reference=None`, and exactly one provenance entry: `ProvenanceEntry(key="source", value="orchestrator.capability_registry.revoke")` or `ProvenanceEntry(key="source", value="orchestrator.capability_registry.clear_revocation")`.

In `test_audit.py`, add RED coverage for the exact closed taxonomy extension:

- `CAPABILITY_REVOKED = "capability.revoked"` and code `CAPABILITY_REVOKED`;
- revoke and clear both require `capability_id`, forbid report/decision/transition IDs, require non-null correlation/causation, and require `evidence_reference=None`;
- enum counts, event/code matrix, immutable fields, and sanitization remain exact.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_capability_registry.py tests\operational\contracts\test_audit.py -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task14-red
```

Expected: `CapabilityRegistry` is absent and the committed audit taxonomy lacks `CAPABILITY_REVOKED`; collection remains valid.

- [ ] **Step 3: Implement the minimum Registry and closed audit extension**

Keep `CapabilityRecordStatus` as the only status enum. `CapabilityObservationIngestor` remains the technical interpretation/merge owner and is not modified. Registry receives already-canonical `CapabilityRecord` candidates, validates their durable revision relationship, protects durable pending/revoked states, and uses only repositories exposed by its UoW.

`OperationalAuditRecord.causation_id` remains mandatory `UUID`. Resolve omitted method causation as `correlation_id`; never pass `None` into the audit contract. Extend the audit enums and event/code shape only for the approved `CAPABILITY_REVOKED` pair, retaining the existing clear pair. Use `audit.append()`, never `audit.add()`.

Do not modify `contracts/capabilities.py`, `capability_ingestion.py`, `test_capability_ingestion.py`, `ports/persistence.py`, PostgreSQL repositories/UoW, ORM, Alembic, or any Task 12 implementation. If GREEN appears to require a fifth file, stop and return to architectural Chat.

Keep enrollment, trust, authorization, and probes outside the registry.

- [ ] **Step 4: Run GREEN and ingestion regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_capability_registry.py tests\operational\contracts\test_audit.py tests\operational\test_capability_ingestion.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task14-focused
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts tests\operational\test_ports.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task14-contracts
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider --basetemp=.pytest_cache\temp\task14-full
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/capability_registry.py tests/operational/test_capability_registry.py src/orchestrator/operational/contracts/audit.py tests/operational/contracts/test_audit.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_capability_registry.py tests\operational\contracts\test_audit.py tests\operational\test_capability_ingestion.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task14-precommit
git commit -m "feat: manage operational capability state"
```

### Task 15: Operational and Qualification Profile Catalog

**Files:**
- Create: `src/orchestrator/operational/profiles.py`
- Create: `tests/operational/test_profiles.py`

**Interfaces:**
- Consumes: operational/qualification profile contracts.
- Produces: immutable `ProfileCatalog`, `create_initial_profile_catalog()`, initial `worker.windows.local@1` operational profile, nine exact qualification profiles and eighteen exact probe definitions.

- [ ] **Step 1: Write profile-content RED tests**

```python
def test_factory_returns_distinct_structurally_equivalent_catalogs() -> None:
    first = create_initial_profile_catalog()
    second = create_initial_profile_catalog()
    assert first is not second
    assert first == second


def test_initial_profile_has_exact_required_and_optional_sets() -> None:
    profile = catalog.operational("worker.windows.local", "1")
    assert required_ids(profile) == {
        "runtime.python", "vcs.git", "shell.powershell", "storage.local", "os.windows",
    }
    assert optional_ids(profile) == {
        "runtime.node", "runtime.npm", "editor.vscode", "container.docker",
    }


def test_initial_profile_ttls_are_explicit_per_capability() -> None:
    assert {capability_id: catalog.qualification(capability_id, "1").ttl_seconds for capability_id in ALL_CAPABILITY_IDS} == {
        "runtime.python": 86400, "vcs.git": 86400, "shell.powershell": 86400,
        "storage.local": 300, "os.windows": 86400, "runtime.node": 3600,
        "runtime.npm": 3600, "editor.vscode": 3600, "container.docker": 3600,
    }
```

The Task 15 public construction surface is exactly `ProfileCatalog`, `ProfileCatalogLookupError`, `InvalidProfileCatalog` and `create_initial_profile_catalog()`. There is no public `INITIAL_PROFILE_CATALOG`, and `ProfileCatalog()` does not silently load defaults. `ProfileCatalog` is frozen and slotted; its three public collections are tuples and it exposes no registration or mutation API. It stores only declarative contracts and no executable callable, engine policy or runner behavior.

Lookups are exact and have no fallback, latest, fuzzy matching or normalization. Unknown values raise `ProfileCatalogLookupError(LookupError)` with exact messages:

- `unknown operational profile: <profile_id>@<version>`;
- `unknown qualification profile: <capability_id>@<version>`;
- `unknown probe: <probe_id>`.

Construction raises `InvalidProfileCatalog(ValueError)` with the exact applicable message:

- `duplicate probe: <probe_id>`;
- `duplicate qualification profile: <capability_id>@<version>`;
- `duplicate operational profile: <profile_id>@<version>`;
- `unknown probe reference: <probe_id>`;
- `unknown dependency capability: <capability_id>`;
- `unknown qualification requirement: <capability_id>@<version>`;
- `probe capability mismatch: <probe_id>: expected <expected>, got <actual>`;
- `duplicate probe reference: <probe_id>`;
- `duplicate operational requirement: <capability_id>`.

RED covers each message and validates uniqueness of probes and profiles, existence and ownership of probe references, dependency capabilities, qualification requirements and duplicate capability requirements.

Assert this complete qualification profile matrix; every profile has version `"1"`, `optional_probe_ids=()`, `provider_constraints=()` and `optional_failure_effect=DEGRADE`:

| Capability | Required probes | Optional probes | Dependency |
|---|---|---|---|
| `runtime.python` | `runtime.python.presence`, `runtime.python.version`, `runtime.python.runtime_smoke` | none | none |
| `vcs.git` | `vcs.git.presence`, `vcs.git.version` | none | none |
| `shell.powershell` | `shell.powershell.presence`, `shell.powershell.version` | none | none |
| `storage.local` | `storage.local.resource_check`, `storage.local.self_cleaning_write` | none | none |
| `os.windows` | `os.windows.local_observation` | none | none |
| `runtime.node` | `runtime.node.presence`, `runtime.node.version` | none | none |
| `runtime.npm` | `runtime.npm.presence`, `runtime.npm.version` | none | `runtime.node` |
| `editor.vscode` | `editor.vscode.presence`, `editor.vscode.version` | none | none |
| `container.docker` | `container.docker.presence`, `container.docker.cli_version` | none | none |

`runtime.npm` stores exactly `dependency_requirements=("runtime.node",)`; the engine later enforces qualified, fresh and same-Worker semantics. Every other dependency tuple is empty. The only threshold is `ThresholdEntry(key="storage.local.minimum_free_bytes", value=104857600)` on `storage.local@1`; every other threshold tuple is empty.

Assert exactly these eighteen probes. All use `timeout_seconds=5` and `max_output_bytes=4096`. “same ID” means `command_id == probe_id`.

| Probe ID | Capability | ProbeType | ProbeSafetyClass | command_id | cwd policy | environment policy |
|---|---|---|---|---|---|---|
| `runtime.python.presence` | `runtime.python` | `PRESENCE` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `runtime.python.version` | `runtime.python` | `VERSION` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `runtime.python.runtime_smoke` | `runtime.python` | `READ_ONLY_OPERATION` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `vcs.git.presence` | `vcs.git` | `PRESENCE` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `vcs.git.version` | `vcs.git` | `VERSION` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `shell.powershell.presence` | `shell.powershell` | `PRESENCE` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `shell.powershell.version` | `shell.powershell` | `VERSION` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `storage.local.resource_check` | `storage.local` | `RESOURCE_CHECK` | `SAFE_READ_ONLY` | `None` | `NOT_APPLICABLE` | `NOT_APPLICABLE` |
| `storage.local.self_cleaning_write` | `storage.local` | `EPHEMERAL_SELF_CLEANING_PROBE` | `SANDBOXED_LOCAL_MUTATION` | same ID | `EPHEMERAL_TEMP` | `SANITIZED_MINIMAL` |
| `os.windows.local_observation` | `os.windows` | `READ_ONLY_OPERATION` | `LOCAL_OBSERVATION` | `None` | `NOT_APPLICABLE` | `NOT_APPLICABLE` |
| `runtime.node.presence` | `runtime.node` | `PRESENCE` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `runtime.node.version` | `runtime.node` | `VERSION` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `runtime.npm.presence` | `runtime.npm` | `PRESENCE` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `runtime.npm.version` | `runtime.npm` | `VERSION` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `editor.vscode.presence` | `editor.vscode` | `PRESENCE` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `editor.vscode.version` | `editor.vscode` | `VERSION` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `container.docker.presence` | `container.docker` | `PRESENCE` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |
| `container.docker.cli_version` | `container.docker` | `VERSION` | `SAFE_READ_ONLY` | same ID | `NO_WORKDIR` | `SANITIZED_MINIMAL` |

RED also pins: no PostgreSQL probe/profile/timeout assertion; fixed allowlisted and non-programmable Python smoke; Docker CLI-only with no daemon/Engine contact; catalog/engine/runner separation; no executable API or decision behavior on the catalog.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_profiles.py -v -p no:cacheprovider
```

Expected: profile catalog and initial profiles are absent.

- [ ] **Step 3: Implement the validated catalog and initial profiles**

```python
@dataclass(frozen=True, slots=True)
class ProfileCatalog:
    operational_profiles: tuple[OperationalProfile, ...]
    qualification_profiles: tuple[QualificationProfile, ...]
    probes: tuple[ProbeDefinition, ...]

    def operational(self, profile_id: str, version: str) -> OperationalProfile:
        ...

    def qualification(self, capability_id: str, version: str) -> QualificationProfile:
        ...

    def probe(self, probe_id: str) -> ProbeDefinition:
        ...


def create_initial_profile_catalog() -> ProfileCatalog:
    ...
```

Build fresh immutable tuples on every factory call and validate the complete graph at `ProfileCatalog` construction. Private read-only indexes are allowed; mutable public/backing state is not. Store declarative contracts only. `ProfileCatalog` owns definitions, dependency IDs, thresholds and constraints; `QualificationEngine` owns qualified/fresh/same-Worker evaluation, sequencing and decisions; `ProbeRunner` owns allowlisting, `shell=False`, timeout/output enforcement and ephemeral cleanup.

- [ ] **Step 4: Run GREEN and contract regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_profiles.py tests\operational\contracts -q -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/profiles.py tests/operational/test_profiles.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_profiles.py tests\operational\contracts -q -p no:cacheprovider
git commit -m "feat: define operational qualification profiles"
```

### Task 16: Minimal Probe Environment Policy

**Files:**
- Create: `src/orchestrator/operational/probe_environment.py`
- Create: `tests/operational/test_probe_environment.py`

**Interfaces:**
- Consumes: an injected host-environment mapping and an explicit tuple of required variable names.
- Produces: `MinimalProbeEnvironmentPolicy.build(host, required_names) -> tuple[EnvironmentEntry, ...]`.
- Public module surface: `EnvironmentEntry`, `ProbeConfigurationError`, `MinimalProbeEnvironmentPolicy`, and `WINDOWS_PROBE_ENVIRONMENT` only.
- Task 16 does not expose a mutable-mapping converter. Task 17 privately creates a fresh subprocess mapping immediately before each invocation.

- [ ] **Step 1: Write immutable entry and allowlist RED tests**

```python
def test_environment_entry_is_frozen_slotted_and_validated() -> None:
    entry = EnvironmentEntry(name="TEMP", value="")
    assert entry.name == "TEMP"
    assert entry.value == ""


def test_windows_probe_environment_copies_only_explicit_base_names() -> None:
    host = {"PATH": "p", "SYSTEMROOT": "s", "TOKEN": "secret", "API_KEY": "secret"}
    entries = policy.build(host, required_names=("PATH", "SYSTEMROOT"))
    assert entries == (EnvironmentEntry(name="PATH", value="p"), EnvironmentEntry(name="SYSTEMROOT", value="s"))
    assert "secret" not in repr(entries)


def test_unknown_environment_name_is_rejected() -> None:
    with pytest.raises(
        ProbeConfigurationError,
        match="^probe environment variable not allowed: HOME$",
    ):
        policy.build({"HOME": "x"}, required_names=("HOME",))
```

Pin `EnvironmentEntry` as a frozen, slotted dataclass with exact public fields `name: str` and `value: str`. Require these exact validation failures:

```text
environment entry name must be str
environment entry value must be str
environment entry name must be non-empty
```

An empty value is valid and preserved. `EnvironmentEntry` does not normalize names or inspect the process environment.

Pin the exact ordered tuple:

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

- [ ] **Step 2: Write policy canonicalization and privacy RED tests**

Test all observable behavior:

- `required_names=()` returns exactly `()` without copying host variables or evaluating irrelevant collisions;
- requested names use only `name.upper()` for canonicalization; whitespace is not stripped;
- host keys match requested allowlisted names using only `host_key.upper()`;
- output names use the uppercase spelling in `WINDOWS_PROBE_ENVIRONMENT`;
- duplicate requested names collapse to one entry;
- output order follows `WINDOWS_PROBE_ENVIRONMENT`, independent of requested-name and host insertion order;
- allowlisted but unrequested host variables are not copied;
- non-allowlisted and unrequested host variables are not copied;
- an empty host value is present and preserved;
- equivalent supplied mappings produce structurally equal tuples;
- the returned value is a tuple and its entries are immutable.

Require exact failures:

```text
probe environment variable not allowed: <CANONICAL_NAME>
required probe environment variable missing: <CANONICAL_NAME>
ambiguous probe environment variable: <CANONICAL_NAME>
```

For a requested name, two case-insensitive host matches are ambiguous even when their values are equal. A collision for an unrequested variable is ignored. Monkeypatch `os.environ` to prove that global values are never inherited and cannot satisfy a missing value in the injected `host` mapping.

Assert that Task 16 exposes no public `to_dict`, `as_env`, `build_dict`, `subprocess_environment`, or equivalent mutable-mapping converter.

- [ ] **Step 3: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_probe_environment.py -v -p no:cacheprovider
```

Expected: environment policy is missing.

- [ ] **Step 4: Implement the minimal immutable policy**

```python
@dataclass(frozen=True, slots=True)
class EnvironmentEntry:
    name: str
    value: str


class ProbeConfigurationError(ValueError):
    pass


WINDOWS_PROBE_ENVIRONMENT: tuple[str, ...] = (
    "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATHEXT",
)

class MinimalProbeEnvironmentPolicy:
    def build(
        self,
        host: Mapping[str, str],
        required_names: tuple[str, ...],
    ) -> tuple[EnvironmentEntry, ...]:
        ...
```

`build()` uses only the injected `host` mapping. It canonicalizes requests, rejects non-allowlisted requests before copying output, resolves requested host keys case-insensitively, rejects requested collisions, rejects missing required variables, and emits immutable entries in allowlist order. It does not read `os.environ`, substitute defaults, or copy unrequested variables.

Keep mutable mapping construction private inside the Task-17 subprocess adapter, immediately before invocation:

```python
subprocess_environment = {
    entry.name: entry.value
    for entry in environment
}
```

This mapping is fresh per invocation, is never merged with `os.environ`, and is not stored back in the profile catalog or Task-16 policy.

- [ ] **Step 5: Run GREEN and privacy regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_probe_environment.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\discovery\test_runner.py -q -p no:cacheprovider
git diff --check
```

- [ ] **Step 6: Commit**

```powershell
git add src/orchestrator/operational/probe_environment.py tests/operational/test_probe_environment.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_probe_environment.py tests\infrastructure\discovery\test_runner.py -q -p no:cacheprovider
git commit -m "feat: add minimal probe environment policy"
```

### Task 17: Safe Probe Runner

**Files:**
- Create: `src/orchestrator/operational/contracts/providers.py`
- Create: `tests/operational/contracts/test_providers.py`
- Create, then extend: `src/orchestrator/infrastructure/operational/probes.py`
- Create, then extend: `tests/infrastructure/operational/test_probe_runner.py`

**Interfaces:**
- `ProviderHandle(worker_id, provider_reference, executable_path, provider_kind)` preserves discovery's resolved absolute path association without encoding a path in `provider_reference`.
- `BoundedSubprocessExecutor.run(*, argv, cwd, env, timeout_seconds, max_output_bytes) -> SubprocessResult` is the concrete shell-free Windows-safe subprocess boundary.
- `SafeProbeRunner(executor, clock, uuid_factory).run(definition, provider, environment) -> ProbeResult` validates a complete static definition, serializes calls per runner, and constructs sanitized results.

- [ ] **Phase A, Step 1: Write ProviderKind and ProviderHandle RED tests**

Pin exact `__all__`, enum values, frozen/slotted field order and type hints. Validate UUID, non-empty string reference, `isinstance(path, Path)`, absolute path without literal `..`, exact `ProviderKind`, exact messages, and absence of filesystem access or path normalization. Include a concrete Windows `Path` acceptance case.

- [ ] **Phase A, Step 2: Run RED, implement only provider contracts, verify, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_providers.py -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task17-provider-red
```

Expected RED: provider module/symbols absent. Implement only `ProviderKind`, `ProviderHandle`, exact validation and exact `__all__`; do not implement subprocess or runner behavior.

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_providers.py tests\operational\contracts -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task17-provider-green
git diff --check
git add src/orchestrator/operational/contracts/providers.py tests/operational/contracts/test_providers.py
git diff --cached --check
git commit -m "feat: define executable provider handles"
```

Phase B must start at that exact commit.

- [ ] **Phase B, Step 1: Write bounded-executor RED tests**

Create `test_probe_runner.py` with only tests for `SubprocessResult`, both error types, `SubprocessExecutor` surface and `BoundedSubprocessExecutor`. Pin:

- `SubprocessResult` frozen/slotted fields and `type(...) is ...` validation, including rejection of bool, bytearray and memoryview;
- public `__all__` entries implemented in this phase;
- exact constructor `BoundedSubprocessExecutor(popen_factory=subprocess.Popen, monotonic=time.monotonic)`;
- input validation for positive timeout/output limit;
- sequence argv, `shell=False`, `stdin=DEVNULL`, binary pipes, caller `cwd`/`env`;
- two reader threads, combined bound, exact-at-limit success and discarded overshoot;
- constants 4096-byte chunk, 0.01-second poll, 0.5-second terminate grace;
- sanitized timeout and mandatory terminate/wait/kill/wait/join/close;
- reader failure on either pipe, discarded partial output and fixed sanitized error;
- event precedence: output limit, reader failure, timeout, completion;
- no unbounded `communicate()` capture and no leakage of path, argv, env, output or exception text.

- [ ] **Phase B, Step 2: Run RED, implement the executor only, verify, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\test_probe_runner.py -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task17-executor-red
```

Implement `SubprocessExecutor`, `SubprocessResult`, `ProbeOutputLimitExceeded`, `ProbeExecutionError` and `BoundedSubprocessExecutor`. Leave `SafeProbeRunner` behavior absent; do not add runner/parser tests.

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\test_probe_runner.py tests\operational\contracts\test_providers.py tests\operational\test_probe_environment.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task17-executor-green
git diff --check
git add src/orchestrator/infrastructure/operational/probes.py tests/infrastructure/operational/test_probe_runner.py
git diff --cached --check
git commit -m "feat: add bounded subprocess executor"
```

Phase C must start at that exact commit.

- [ ] **Phase C, Step 1: Extend RED tests for SafeProbeRunner**

Pin the exact API:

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

The runner owns one private `threading.Lock`; none of its dependencies has a default, and no lock, registry or parser is injectable. Extend the same test file to cover every contract below.

The complete private static allowlist contains exactly these shapes; in all rows `command_id == probe_id`, timeout is 5, max output is 4096, cwd policy is `"NO_WORKDIR"`, and environment policy is `"SANITIZED_MINIMAL"`:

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

Validation while holding the lock is ordered: exact environment tuple; exact `EnvironmentEntry` elements; ownership; command present; command known; command equals probe ID; complete definition equality; provider kind/extension; CMD compatibility; and, for subprocess only, canonical environment validation. Configuration failures consume zero clocks, UUIDs and executor calls. Their exact messages are those in the design spec.

For subprocess, environment names must be from `WINDOWS_PROBE_ENVIRONMENT`, exactly canonical, case-insensitively unique and in allowlist order before constructing a fresh dict. Presence and CMD version only validate structural tuple/entries. Never merge `os.environ`.

Pin provider behavior: `EXECUTABLE` rejects `.cmd/.bat`; `CMD_WRAPPER` accepts only `.cmd`; presence returns `PASS` without subprocess; CMD version returns `UNSUPPORTED/VERSION_UNAVAILABLE`; CMD smoke fails configuration. Task 18/internal probes are rejected as not owned.

Pin exact argv:

- Python version `(path, "--version")`.
- Python smoke `(path, "-I", "-c", "import sys; print(sys.version_info.major); print('ORCHESTRATOR_PROBE_OK')")`.
- Git, Node, npm, VS Code and Docker version `(path, "--version")`.
- PowerShell `(path, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.ToString()")`.

Pin the exact anchored regexes, stdout/stderr line counts and source order from the design spec. A nonzero or negative returncode is `FAIL/PROBE_EXECUTION_FAILED` and never reaches parsing. Successful malformed output is `FAIL/INVALID_OUTPUT`.

Pin exception mapping: missing → `ERROR/EXECUTABLE_NOT_FOUND`; permission → `ERROR/PERMISSION_DENIED`; timeout → `TIMEOUT/TIMEOUT`; bounded overflow → `ERROR/OUTPUT_LIMIT_EXCEEDED`; unexpected `Exception` → `ERROR/PROBE_EXECUTION_FAILED`; re-raise `ProbeExecutionError`; never catch `BaseException`.

Pin the exact digest framing, UTF-8 replacement decoding, fixed diagnostics, 512-character excerpt, evidence/provenance, two clocks plus one UUID, backward-clock failure, raw-output lifetime and complete per-runner serialization.

- [ ] **Phase C, Step 2: Run RED, implement SafeProbeRunner, verify, and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\test_probe_runner.py -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task17-runner-red
```

Implement only `SafeProbeRunner`, its private immutable definition allowlist, fixed parsers and private helpers.

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\test_probe_runner.py tests\operational\contracts\test_providers.py tests\operational\test_profiles.py tests\operational\test_probe_environment.py tests\operational\contracts -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task17-runner-green
git diff --check
git add src/orchestrator/infrastructure/operational/probes.py tests/infrastructure/operational/test_probe_runner.py
git diff --cached --check
git commit -m "feat: add safe probe runner"
```

Phase D must start at that exact commit.

- [ ] **Phase D: Verify closure without modifying or committing files**

Run the complete Task-17 suite, Task-15/16 regressions and the full non-PostgreSQL suite with fresh worktree-local basetemps. Statically verify absence of `shell=True`, `cmd.exe /c`, COMSPEC wrapping, `os.environ` inheritance, dynamic `eval`/`exec`, dynamic command construction and unbounded `communicate()` capture.

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_providers.py tests\infrastructure\operational\test_probe_runner.py tests\operational\test_profiles.py tests\operational\test_probe_environment.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task17-final-focused
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider --basetemp=.pytest_cache\temp\task17-final-full
git diff --check
git status --porcelain --untracked-files=all
```

Expected: all pass, tree clean, no Phase-D commit, Task 18 still not started.

### Task 18: Local Storage Self-Cleaning Probe

**Files:**
- Create: `src/orchestrator/infrastructure/operational/storage_probe.py`
- Create: `tests/infrastructure/operational/test_storage_probe.py`

**Interfaces:**
- Consumes: configured Orchestrator state directory, thresholds, injected filesystem operations, clock/ID factories.
- Produces: `LocalStorageProbe.resource_check() -> ProbeResult` and `LocalStorageProbe.self_cleaning_write() -> ProbeResult` for the two required `storage.local` probes.

- [ ] **Step 1: Write safe-mutation RED tests**

```python
def test_storage_probe_creates_reads_and_deletes_only_own_temp_file(tmp_path) -> None:
    result = probe_for(tmp_path).self_cleaning_write()
    assert result.outcome is ProbeOutcome.PASS
    assert tuple(tmp_path.iterdir()) == ()


def test_storage_probe_rejects_path_outside_configured_root(tmp_path) -> None:
    with pytest.raises(ProbeConfigurationError):
        probe_for(tmp_path, requested_path=tmp_path.parent / "user-file").self_cleaning_write()


def test_resource_check_requires_exactly_100_mib_free(tmp_path) -> None:
    result = probe_for(tmp_path, free_bytes=104857599).resource_check()
    assert result.outcome is ProbeOutcome.FAIL
    assert result.failure_code is ProbeFailureCode.RESOURCE_INSUFFICIENT
```

Cover read-back mismatch, permission denied, insufficient free bytes, cleanup after read/write failure, cleanup failure as `ERROR`, generated filenames, symlink/reparse escape rejection, and no user path in evidence.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\test_storage_probe.py -v -p no:cacheprovider
```

Expected: local storage probe is absent.

- [ ] **Step 3: Implement controlled create/read/delete**

```python
def self_cleaning_write(self) -> ProbeResult:
    root = self._validated_application_root()
    temporary = root / self._generated_filename()
    try:
        self._write_new(temporary, self._sentinel)
        self._verify_read_back(temporary, self._sentinel)
        return self._pass_result()
    finally:
        self._remove_probe_file(temporary)
```

Implement `resource_check()` separately to validate the application data directory, accessibility, and `minimum_free_bytes=104857600` from the `storage.local` profile. The self-cleaning method owns its generated path and file and verifies cleanup. Neither method receives an arbitrary target from an agent or user payload.

- [ ] **Step 4: Run GREEN and privacy regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\test_storage_probe.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\persistence -q -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/infrastructure/operational/storage_probe.py tests/infrastructure/operational/test_storage_probe.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\test_storage_probe.py tests\infrastructure\persistence -q -p no:cacheprovider
git commit -m "feat: qualify local storage safely"
```

### Task 19: PostgreSQL Transaction-Rollback Integrity Probe

Task 19 owns the missing schema prerequisite and is split into a forward-schema phase, probe phase and read-only closure. Task 10 remains closed and its committed migrations are never rewritten. The actual Alembic head before Task 19 is `0002_v01c_readiness_claim_locks`; the new revision is `0003_v01c_operational_healthcheck` with that exact `down_revision`.

The new revision ID is 33 characters, so the forward migration widens Alembic's version column to `VARCHAR(64)`. `PostgreSQLConfig.required_revision` must accept the exact current head and other valid revision IDs up to 64 characters while retaining its credential-free target and identifier validation. Correct the earlier 32-character config/test bound in its owning Task 1 files as a separate regression fix before the Task 31 gate closes.

**Phase A files:**
- Modify: `src/orchestrator/infrastructure/operational/postgresql/models.py`
- Modify: `tests/infrastructure/operational/postgresql/test_mappers.py`
- Modify: `tests/infrastructure/operational/postgresql/test_migration_metadata.py`
- Create: `migrations/versions/0003_v01c_operational_healthcheck.py`

**Phase B files:**
- Create: `src/orchestrator/infrastructure/operational/postgresql/integrity_probe.py`
- Create: `tests/infrastructure/operational/postgresql/test_integrity_probe_unit.py`

**Interfaces:**

```python
class PostgreSQLIntegrityProbeError(RuntimeError):
    pass


class PostgreSQLIntegrityProbe:
    def __init__(
        self,
        connection_factory: Callable[[], Connection],
        clock: Callable[[], datetime],
        uuid_factory: Callable[[], UUID],
    ) -> None: ...

    def run(
        self,
        *,
        worker_id: UUID,
        provider_reference: str,
    ) -> ProbeResult: ...
```

No constructor dependency has a default. There is no DSN, password, `SecretReference`, `Session` or public timeout argument. Each run returning a result uses two fresh connections, exactly two clock calls and two UUID calls. `sentinel_id` is the `probe_result_id`; the second UUID is `sentinel_value` and is never exposed.

- [ ] **Phase A, Step 1: Write relation/migration RED tests**

Extend the existing metadata tests to require exactly `orchestrator_healthcheck.integrity_sentinels` in canonical `Base.metadata`, represented by a SQLAlchemy Core `Table` rather than a mapped ORM class. Pin exactly `sentinel_id UUID NOT NULL PRIMARY KEY` followed by `sentinel_value UUID NOT NULL`, no foreign keys, checks, extra unique constraints or indexes. Pin revision `0003_v01c_operational_healthcheck`, parent `0002_v01c_readiness_claim_locks`, schema creation before table creation, table drop before schema drop, and a single Alembic head.

Run RED with a fresh local basetemp. Expected: the Core table and forward migration are absent; all previously committed metadata/migration tests still pass.

- [ ] **Phase A, Step 2: Add the forward schema contract**

Attach the Core table to the existing `Base.metadata`; do not create another registry and do not add an ORM row class. Add only the new forward migration. Upgrade creates schema `orchestrator_healthcheck` and the exact two-column table. Downgrade drops the table and then the schema. Do not add role-specific GRANTs, runtime DDL, `create_all` or startup migration behavior.

Run the complete metadata/mapper/migration unit suite and the full non-PostgreSQL suite. Stage exactly the four Phase-A files and commit:

```text
feat: add postgresql healthcheck relation
```

- [ ] **Phase B, Step 1: Write complete integrity-probe RED tests**

Pin the API above and exact sequencing. The PASS primary connection does `open -> begin -> SET LOCAL statement_timeout = 10000 -> INSERT sentinel -> SELECT sentinel_value -> explicit rollback -> close`. Only after primary rollback/close, a new connection does `open -> begin -> SET LOCAL statement_timeout = 10000 -> SELECT 1 by sentinel_id -> require zero rows -> rollback -> close`. Confirming through the primary connection is invalid. No path executes COMMIT, DELETE, UPDATE, TRUNCATE, runtime DDL or a business/operational table.

Cover begin/write/read/value-mismatch/primary-rollback/primary-close/confirmation-open/confirmation-read/sentinel-survives/confirmation-rollback/confirmation-close failures; independent confirmation after primary rollback or close failure where technically possible; cleanup-failure precedence; two concurrent runs with distinct IDs; and exact two-clock/two-UUID lifecycle. A backwards clock raises exactly `PostgreSQLIntegrityProbeError("postgresql integrity probe clock moved backwards")`.

Classify SQLSTATE `57014` as `TIMEOUT/TIMEOUT` with `postgresql integrity probe timed out`, and `42501` as `ERROR/PERMISSION_DENIED` with `postgresql integrity permission denied`, without inspecting exception text. Pin the fixed phase diagnostics and semantic matrix from the design spec. No exception text, SQL, DSN, credential, sentinel ID/value or raw database response may escape.

Every returned result has the exact worker/provider arguments and one evidence item with `source="postgresql_integrity_probe"`, `key="postgresql.integrity"`, matching normalized value/diagnostic, no digest, `observed_at=completed_at` and provenance `(source, orchestrator.postgresql_integrity_probe)`.

Run RED with a fresh local basetemp. Expected: `integrity_probe.py` and its public symbols are absent while all Phase-A tests remain green.

- [ ] **Phase B, Step 2: Implement the rollback probe**

Implement only the closed contract using SQLAlchemy Core operations against `orchestrator_healthcheck.integrity_sentinels`. PASS uses `normalized_value="postgresql-integrity-ok"`; all failures use `None`. Never commit and never delete a surviving sentinel. Missing runtime permissions are returned as the fixed permission-denied result rather than repaired.

Run the focused integrity, database, metadata and PostgreSQL infrastructure unit suites, then the full non-PostgreSQL suite. Stage exactly the two Phase-B files and commit:

```text
feat: add postgresql integrity probe
```

- [ ] **Phase C: Verify closure without changing files**

With fresh local basetemps, run the complete Task-19 unit scope and full non-PostgreSQL suite. Statically verify permitted SQL only, no COMMIT/DELETE/runtime DDL, no startup migration, no DSN/secret/sentinel leakage, one canonical metadata registry, exact migration chain `0001 -> 0002 -> 0003`, and clean working tree. Real PostgreSQL concurrency, privileges and surviving-row verification remain mandatory Task-31 gates.

### Task 20: Deterministic Qualification Policy

**Precondition:** Tasks 18 and 19 are both closed. Task 18 may proceed independently after the Task-19 documentation correction, but Task 20 must not start while either prerequisite remains open.

**Files:**
- Create: `src/orchestrator/operational/qualification_policy.py`
- Create: `tests/operational/test_qualification_policy.py`

**Interfaces:**
- Consumes: `QualificationProfile`, canonical `ProbeResult` tuples, and current record.
- Produces: `DeterministicQualificationPolicy.evaluate(profile, results, current) -> QualificationDecision`.

- [ ] **Step 1: Write the complete decision-table RED tests**

```python
def test_all_required_pass_qualifies() -> None:
    decision = policy.evaluate(PROFILE, required_pass_results(PROFILE), OBSERVED_RECORD)
    assert decision.status is CapabilityRecordStatus.QUALIFIED


def test_required_presence_missing_is_unavailable() -> None:
    result = failed_result("presence", ProbeFailureCode.EXECUTABLE_NOT_FOUND)
    assert policy.evaluate(PROFILE, (result,), OBSERVED_RECORD).status is CapabilityRecordStatus.UNAVAILABLE


def test_required_unsupported_degrades_and_optional_policy_is_explicit() -> None:
    assert policy.evaluate(PROFILE, (unsupported_required(),), OBSERVED_RECORD).status is CapabilityRecordStatus.DEGRADED
    assert policy.evaluate(IGNORE_OPTIONAL_PROFILE, required_pass_plus_optional_fail(), OBSERVED_RECORD).status is CapabilityRecordStatus.QUALIFIED


def test_npm_cmd_presence_pass_and_unsupported_version_is_degraded() -> None:
    results = (npm_presence_pass(), npm_version_unsupported())
    assert policy.evaluate(NPM_PROFILE, results, OBSERVED_NPM).status is CapabilityRecordStatus.DEGRADED
```

Test missing/duplicate/foreign results, canonical order independence, `REVOKED` short-circuit, future `IGNORE`, initial `DEGRADE`, per-profile TTL output, npm and VS Code `.CMD` presence/version behavior, and identical-input determinism. A degraded optional capability becomes a readiness warning in Task 26 and never a blocker by itself.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_qualification_policy.py -v -p no:cacheprovider
```

Expected: policy and immutable internal decision are absent.

- [ ] **Step 3: Implement a pure decision function**

```python
class DeterministicQualificationPolicy:
    def evaluate(self, profile: QualificationProfile, results: tuple[ProbeResult, ...], current: CapabilityRecord) -> QualificationDecision:
        canonical = validate_and_index_results(profile, results)
        if current.status is CapabilityRecordStatus.REVOKED:
            return revoked_decision(current)
        return decide_from_required_then_optional(profile, canonical)
```

No clock, database, runner, LLM, environment, or exception text enters the policy.

- [ ] **Step 4: Run GREEN and repeat determinism tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_qualification_policy.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\operational\test_qualification_policy.py -q -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/qualification_policy.py tests/operational/test_qualification_policy.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_qualification_policy.py tests\operational\contracts\test_qualification.py -q -p no:cacheprovider
git commit -m "feat: evaluate qualification deterministically"
```

### Task 21: Qualification Claim and Start Transaction

**Files:**
- Create: `src/orchestrator/operational/qualification_engine.py`
- Create: `tests/operational/test_qualification_claim.py`

**Interfaces:**
- Consumes: UoW factory, profile catalog, registry record, injected clock/run-ID factory.
- Produces: `QualificationEngine.start(key, profile_version) -> QualificationRun` with a fixed 120-second lease and no renewal subsystem.

- [ ] **Step 1: Write claim ownership RED tests**

```python
def test_start_commits_claim_run_and_pending_before_any_probe() -> None:
    run = engine.start(PYTHON_KEY, "1")
    assert run.status is QualificationRunStatus.CLAIMED
    assert uow.committed
    assert repository.require(PYTHON_KEY).status is CapabilityRecordStatus.QUALIFICATION_PENDING
    runner.assert_not_called()


def test_active_claim_rejects_second_run_without_consuming_probe_ids() -> None:
    with pytest.raises(ClaimUnavailableError):
        engine.start(PYTHON_KEY, "1")
    assert probe_id_factory.calls == 0
```

Test revoked short-circuit, expected revision, expired-claim replacement, `ABANDONED` predecessor, `lease_expires_at == started_at + 120 seconds`, rollback, and exact ID/clock consumption.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_qualification_claim.py -v -p no:cacheprovider
```

Expected: qualification engine is absent.

- [ ] **Step 3: Implement the short start UoW**

```python
def start(self, key: CapabilityKey, profile_version: str) -> QualificationRun:
    now = self._utc_clock()
    with self._uow_factory() as uow:
        current = uow.capabilities.require_for_update(key)
        run = uow.qualifications.claim(
            key,
            self._run_id_factory(),
            profile_version,
            now,
            self._lease_until(now),
        )
        uow.capabilities.put(to_pending(current), expected_revision=current.revision)
        uow.commit()
        return run
```

Do not execute probes before the first commit. There is no lease-renewal subsystem in V0.1-C; completion must prove ownership of the same run ID and an unexpired lease.

- [ ] **Step 4: Run GREEN and repository regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_qualification_claim.py tests\operational\test_capability_registry.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/qualification_engine.py tests/operational/test_qualification_claim.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_qualification_claim.py tests\operational\test_capability_registry.py -q -p no:cacheprovider
git commit -m "feat: claim capability qualification runs"
```

### Task 22: Qualification Execution Lifecycle

Task 22 keeps `QualificationEngine.start(...)` as the Task-21 claim owner and adds a separate `QualificationExecutor.execute(run_id)`. The durable run remains `CLAIMED` throughout external execution. Normal results terminalize `CLAIMED -> COMPLETED`; an unexpected internal execution exception terminalizes owned/live `CLAIMED -> FAILED`; a later atomic `claim()` replacement alone performs `CLAIMED -> ABANDONED`. Task 22 never persists `RUNNING` and introduces no reconciler, renewal, heartbeat, reclaim, generic status setter or standalone abandonment.

**Final file ownership:**

- Modify: `src/orchestrator/operational/ports/persistence.py`
- Modify: `src/orchestrator/infrastructure/operational/postgresql/repositories.py`
- Modify: `tests/operational/test_ports.py`
- Modify: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`
- Modify: `src/orchestrator/operational/qualification_engine.py`
- Modify: `tests/operational/test_qualification_claim.py`
- Create: `src/orchestrator/operational/ports/qualification_execution.py`
- Create: `tests/operational/test_qualification_execution_ports.py`
- Create: `src/orchestrator/infrastructure/operational/qualification_dispatch.py`
- Create: `tests/infrastructure/operational/test_qualification_dispatch.py`
- Create: `src/orchestrator/operational/qualification_execution.py`
- Create: `tests/operational/test_qualification_execution.py`

Task 22 must not create `qualification_reconciler.py` or `test_qualification_reconciler.py`.

#### Phase A — persistence lifecycle

Extend `QualificationRepository` with exactly:

```python
def require(self, run_id: UUID) -> QualificationRun: ...

def fail(
    self,
    run: QualificationRun,
    completed_at: datetime,
) -> QualificationRun: ...
```

`require()` is read-only and non-locking: no `FOR UPDATE`, mutation, status change or lease change. Missing records use the existing sanitized `OperationalPersistenceError` require convention.

`fail()` is called only after `require_owned_live_run_for_update(run_id, now)` in the same UoW. It accepts only `CLAIMED` or `RUNNING`, writes `FAILED` with the exact `completed_at`, advances revision once, preserves immutable identity/profile/lease fields and never commits, retries, renews, replaces or abandons. Terminal states are rejected. `complete()` must support an owned/live `CLAIMED -> COMPLETED` terminalization without requiring `RUNNING`.

RED must prove:

- exact signatures and final repository surface;
- `require()` emits no `FOR UPDATE`, mutation or lease extension;
- `require_owned_live_run_for_update()` still locks;
- `fail()` supports `CLAIMED -> FAILED` and `RUNNING -> FAILED`;
- terminal sources cannot fail again;
- exact completion timestamp and unchanged lease;
- no internal commit;
- rollback preserves the prior durable run;
- no `start_execution`, `mark_running`, `abandon`, `renew`, `heartbeat`, `reclaim` or generic status update.

Run focused RED/GREEN, repository regression and the full non-PostgreSQL suite, then commit:

```text
feat: extend qualification persistence lifecycle
```

#### Phase B — required Task-21 replacement recovery

The current `start()` always calls `capabilities.put(_pending(current))`. Correct only the already-pending replacement case:

- successful expired-claim replacement while current status is `QUALIFICATION_PENDING`;
- preserve the existing pending record;
- no capability `put()`;
- no capability revision increment;
- no `PENDING -> OBSERVED -> PENDING`;
- preserve the exact `QualificationEngine` constructor and every unrelated Task-21 behavior.

Only these files may change in Phase B:

- `src/orchestrator/operational/qualification_engine.py`
- `tests/operational/test_qualification_claim.py`

RED must prove the prior run becomes `ABANDONED` only inside replacement `claim()`, the new run is `CLAIMED`, the pending record is unchanged, and no qualification reconciler or runtime reconcile call exists. Commit:

```text
fix: preserve pending capability on replacement claim
```

#### Phase C — execution ports and deterministic dispatcher

Introduce:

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

The concrete dispatcher has a fixed ownership matrix:

- Task-17 approved safe-command probe IDs -> `SafeProbeRunner.run(definition, provider, environment)`;
- `storage.local.resource_check` -> `LocalStorageProbe.resource_check()`;
- `storage.local.self_cleaning_write` -> `LocalStorageProbe.self_cleaning_write()`;
- `postgresql.integrity` -> `PostgreSQLIntegrityProbe.run(*, worker_id, provider_reference)`.

Unknown IDs raise a sanitized `QualificationExecutionError` with no fallback. Internal probes never route through `SafeProbeRunner`. There is no `dict[str, Callable]`, arbitrary plugin or model-selected routing. `provider_reference` is lookup identity only; paths come from the resolved `ProviderHandle`. Environment comes from the context provider, and the executor never reads `os.environ`.

RED must prove exact protocol signatures, fixed ownership, no universal SafeProbeRunner, unknown-ID failure, no path reconstruction, immutable environment delivery and retention of ProbeResult ID ownership by each concrete adapter. Commit:

```text
feat: add qualification probe dispatcher
```

#### Phase D — QualificationExecutor

Implement:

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

The executor has no run-ID or ProbeResult-ID factory. Its transaction boundaries are mandatory:

1. initial short read UoW: `qualifications.require(run_id)`, resolve the exact durable profile version, load the current exact capability and same-worker dependency records, then close;
2. outside every UoW: take one dependency snapshot time, evaluate dependencies and, when satisfied, dispatch probes sequentially;
3. final short UoW: obtain one final clock value, reacquire with `require_owned_live_run_for_update`, lock the exact capability, revalidate run key/profile, add real results, add one assessment, complete or fail the run, update capability under its observed revision, and commit once.

Dependencies are checked in declared order against the same worker, exact capability ID, `QUALIFIED` status and non-null `valid_until > dependency_check_time`. An absent, stale or unqualified dependency executes zero probes, persists zero ProbeResults, completes the run normally, and records `DEGRADED / QUALIFICATION_DEGRADED` with `qualified_at`, `valid_until`, `qualification_profile_version` and `dependency_fingerprint` cleared. It does not fabricate a result or persist `DEPENDENCY_MISSING`.

Required probes run one at a time in declared order. The first `FAIL`, `UNSUPPORTED`, `TIMEOUT` or `ERROR` stops later required probes. Optional probes retain their declared order and committed semantics. Real non-PASS results are normal qualification outcomes: they are persisted and use `complete()`, not `fail()`.

An unexpected executor/dispatcher exception other than `OperationalPersistenceError`, `OptimisticConcurrencyError` or `ClaimUnavailableError` opens one short failure UoW. It reacquires owned/live state, locks the capability, persists only real results already completed, adds one failure assessment, calls `fail(owned_run, failure_now)`, writes `DEGRADED / QUALIFICATION_FAILED` with qualification-current fields cleared and commits once. It fabricates no result for the throwing probe. A failure during this terminalization propagates without another recovery transaction.

If final ownership or lease validation fails, persist no results, assessment, completion/failure or capability update; propagate the typed error and do not retry.

Mandatory RED matrix:

- start persists `CLAIMED`; Task 22 never persists `RUNNING`;
- normal owned/live `CLAIMED -> COMPLETED`;
- internal owned/live `CLAIMED -> FAILED`;
- terminal states never reactivate;
- initial UoW closes before dependency or probe work;
- profile selection uses the durable run version;
- one dependency timestamp, same worker, exact ID, qualified and fresh only;
- dependency failure means zero dispatches, zero results, no synthetic `DEPENDENCY_MISSING`, normal `complete()` and `DEGRADED / QUALIFICATION_DEGRADED`;
- exact sequential profile order and no parallel execution;
- first required non-PASS stops later required probes;
- normal `FAIL/UNSUPPORTED/TIMEOUT/ERROR` uses `complete()`;
- internal exception preserves partial real results, fabricates none, creates one assessment, uses `fail()` and commits once;
- persistence and ownership errors propagate and never convert to `FAILED`;
- lost lease persists nothing and never retries;
- assessment IDs come only from `assessment_id_factory`;
- ProbeResult IDs remain owned by concrete probe adapters;
- no UoW or row lock spans external execution.

Run focused RED/GREEN, all qualification and dispatcher regressions, the full non-PostgreSQL suite and `git diff --check`, then commit:

```text
feat: execute capability qualification runs
```

No Task-22 phase may add a schema change, migration, UoW API change, reconciler, durable `RUNNING` transition, dynamic dispatch, provider path reconstruction, parallel probe execution or lost-claim retry.

### Task 23: Qualification Freshness and Requalification Triggers

**Files:**
- Create: `src/orchestrator/operational/qualification_freshness.py`
- Create: `tests/operational/test_qualification_freshness.py`

**Interfaces:**
- Consumes: `CapabilityRecord`, current provider/dependency/Worker fingerprints, profile version, UTC now.
- Produces: pure `is_qualification_fresh()` and `requalification_reasons()`.

- [ ] **Step 1: Write freshness matrix RED tests**

```python
@pytest.mark.parametrize("change", ["ttl", "provider", "dependency", "worker", "profile"])
def test_each_material_change_requires_requalification(change) -> None:
    current = changed_freshness_input(change)
    assert not is_qualification_fresh(**current)
    assert requalification_reasons(**current)


def test_freshness_query_never_mutates_qualified_record() -> None:
    before = QUALIFIED_RECORD.model_dump_json()
    assert is_qualification_fresh(QUALIFIED_RECORD, CURRENT_FACTS, UTC_NOW)
    assert QUALIFIED_RECORD.model_dump_json() == before
```

Test `now < valid_until`, equality as expired, explicit requalification, prior degraded, revoked exclusion, and canonical reason order.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_qualification_freshness.py -v -p no:cacheprovider
```

Expected: freshness functions are missing.

- [ ] **Step 3: Implement pure freshness comparison**

```python
def is_qualification_fresh(record: CapabilityRecord, facts: CurrentQualificationFacts, now: datetime) -> bool:
    require_utc_datetime(now)
    return (
        record.status is CapabilityRecordStatus.QUALIFIED
        and now < record.valid_until
        and record.qualification_profile_version == facts.profile_version
        and record.provider_fingerprint == facts.provider_fingerprint
        and record.dependency_fingerprint == facts.dependency_fingerprint
        and record.worker_fingerprint == facts.worker_fingerprint
    )
```

No repository write occurs during freshness evaluation.

- [ ] **Step 4: Run GREEN and qualification regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_qualification_freshness.py tests\operational\test_qualification_policy.py -q -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/qualification_freshness.py tests/operational/test_qualification_freshness.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_qualification_freshness.py tests\operational\test_qualification_policy.py -q -p no:cacheprovider
git commit -m "feat: derive qualification freshness"
```

### Task 24: Readiness Policy and Local Checks

**Files:**
- Create: `src/orchestrator/operational/readiness_policy.py`
- Create: `src/orchestrator/operational/readiness_checks.py`
- Create: `tests/operational/test_readiness_policy.py`
- Create: `tests/operational/test_readiness_local_checks.py`

**Interfaces:**
- Consumes: identity snapshot, security context, Worker, `HealthState`, EventBus current-run state, config, profile catalog.
- Produces: initial `OperationalReadinessPolicy`, pure report-status derivation, and checks for identity, security, worker continuity, worker health, event pipeline, and configuration integrity.

- [ ] **Step 1: Write required-check and status RED tests**

```python
def test_policy_has_exact_eleven_required_checks() -> None:
    assert INITIAL_READINESS_POLICY.required_check_ids == (
        "configuration_integrity", "database_connectivity", "database_schema",
        "event_pipeline", "identity", "persistence_integrity",
        "qualification_freshness", "required_capabilities", "security",
        "worker_continuity", "worker_health",
    )


def test_initial_readiness_report_ttl_is_120_seconds() -> None:
    assert INITIAL_READINESS_POLICY.report_ttl_seconds == 120


def test_worker_warning_passes_but_degraded_fails() -> None:
    assert worker_health_check(worker_with(HealthState.WARNING)).status is ReadinessCheckStatus.PASS
    assert worker_health_check(worker_with(HealthState.DEGRADED)).status is ReadinessCheckStatus.FAIL
```

Test revoked trust, low non-revoked trust, duplicate Worker, identity mismatch, zero subscribers, partial publication failure, invalid profile/config, and unexpected-check error mapping without exception text.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_policy.py tests\operational\test_readiness_local_checks.py -v -p no:cacheprovider
```

Expected: readiness policy and checks are absent.

- [ ] **Step 3: Implement initial policy and focused check functions**

```python
def derive_overall_status(checks: tuple[ReadinessCheck, ...]) -> OperationalReadinessStatus:
    if any(check.requirement is RequirementLevel.REQUIRED and check.status is ReadinessCheckStatus.FAIL for check in checks):
        return OperationalReadinessStatus.NOT_READY
    if any(check.requirement is RequirementLevel.OPTIONAL and check.status is ReadinessCheckStatus.WARNING for check in checks):
        return OperationalReadinessStatus.READY_WITH_WARNINGS
    return OperationalReadinessStatus.READY_ELIGIBLE
```

Each check receives only its required inputs and one injected evaluation timestamp. Event pipeline checks current-run delivery state and never includes `runtime.ready`.

- [ ] **Step 4: Run GREEN and V0.1-B health/event regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_policy.py tests\operational\test_readiness_local_checks.py tests\workers\test_health.py tests\infrastructure\events\test_bus.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/readiness_policy.py src/orchestrator/operational/readiness_checks.py tests/operational/test_readiness_policy.py tests/operational/test_readiness_local_checks.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_policy.py tests\operational\test_readiness_local_checks.py tests\workers\test_health.py tests\infrastructure\events\test_bus.py -q -p no:cacheprovider
git commit -m "feat: evaluate local readiness checks"
```

### Task 25: Database Readiness Checks

**Files:**
- Modify: `src/orchestrator/operational/readiness_checks.py`
- Create: `tests/operational/test_readiness_database_checks.py`

**Interfaces:**
- Consumes: connection probe, schema reader/policy, rollback integrity probe, UTC timestamp.
- Produces: `database_connectivity`, `database_schema`, and `persistence_integrity` checks.

- [ ] **Step 1: Write database-check RED tests**

```python
def test_connectivity_requires_real_transactional_read_and_close() -> None:
    check = database_connectivity_check(SUCCESSFUL_CONNECTION_PROBE, UTC_NOW)
    assert check.status is ReadinessCheckStatus.PASS
    assert SUCCESSFUL_CONNECTION_PROBE.calls == ("connect", "begin", "select", "rollback", "close")


def test_schema_mismatch_and_integrity_failure_are_distinct() -> None:
    assert database_schema_check(("wrong",), POLICY, UTC_NOW).failure_code is ReadinessFailureCode.SCHEMA_INCOMPATIBLE
    assert persistence_integrity_check(FAILED_ROLLBACK_PROBE, UTC_NOW).failure_code is ReadinessFailureCode.PERSISTENCE_INTEGRITY_FAILED
```

Test TCP-only success rejection, unavailable database, missing/multiple revisions, no auto-migration, rollback failure, and secret sanitization.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_database_checks.py -v -p no:cacheprovider
```

Expected: database check functions are missing.

- [ ] **Step 3: Implement exact fail-closed adapters**

```python
def database_schema_check(reader: SchemaRevisionReader, required: str, now: datetime) -> ReadinessCheck:
    current = reader.current_revision()
    passed = schema_is_compatible(required, current, SchemaCompatibilityPolicy.EXACT_REVISION)
    return required_check("database_schema", passed, ReadinessFailureCode.SCHEMA_INCOMPATIBLE, now)
```

All external failures become stable readiness codes; never expose driver text or run Alembic.

- [ ] **Step 4: Run GREEN and database unit regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_database_checks.py tests\infrastructure\operational\postgresql -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/readiness_checks.py tests/operational/test_readiness_database_checks.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_database_checks.py tests\infrastructure\operational\postgresql -q -m "not postgres_integration" -p no:cacheprovider
git commit -m "feat: verify database readiness"
```

### Task 26: Capability Readiness Checks and Report Assembly

**Files:**
- Modify: `src/orchestrator/operational/readiness_checks.py`
- Create: `src/orchestrator/operational/readiness_report.py`
- Create: `tests/operational/test_readiness_capabilities.py`
- Create: `tests/operational/test_readiness_report.py`

**Interfaces:**
- Consumes: operational profile, current provider records, freshness function, readiness policy, ID/clock factories.
- Produces: required capability/freshness checks, optional capability checks, and canonical immutable report assembly.

- [ ] **Step 1: Write required/optional matrix RED tests**

```python
def test_every_required_capability_must_be_qualified_and_fresh() -> None:
    checks = capability_checks(PROFILE, records_with_expired_python(), FACTS, UTC_NOW)
    assert find_check(checks, "qualification_freshness").status is ReadinessCheckStatus.FAIL


def test_optional_problem_yields_warning_not_blocker() -> None:
    report = assemble_report(checks=required_passes_plus_optional_docker_warning())
    assert report.overall_status is OperationalReadinessStatus.READY_WITH_WARNINGS
    assert report.blockers == ()
    assert report.warnings == ("optional_capability.container.docker",)
```

Test every non-qualified status, historical-but-absent provider, multiple providers, expired boundary, sorted checks/evidence, blockers/warnings projections, report TTL, and policy/profile versions.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_capabilities.py tests\operational\test_readiness_report.py -v -p no:cacheprovider
```

Expected: capability checks and report assembler are absent.

- [ ] **Step 3: Implement exact checks and assembler**

```python
def assemble_report(inputs: ReadinessReportInputs) -> OperationalReadinessReport:
    checks = tuple(sorted(inputs.checks, key=lambda check: check.check_id))
    blockers = tuple(check.check_id for check in checks if check.requirement is RequirementLevel.REQUIRED and check.status is ReadinessCheckStatus.FAIL)
    warnings = tuple(check.check_id for check in checks if check.requirement is RequirementLevel.OPTIONAL and check.status is ReadinessCheckStatus.WARNING)
    return OperationalReadinessReport(
        report_id=inputs.report_id,
        system_identity_id=inputs.system_identity_id,
        worker_id=inputs.worker_id,
        evaluation_started_at=inputs.started_at,
        evaluation_completed_at=inputs.completed_at,
        policy_version=inputs.policy.policy_version,
        operational_profile_id=inputs.profile.profile_id,
        operational_profile_version=inputs.profile.profile_version,
        overall_status=derive_overall_status(checks),
        valid_until=inputs.completed_at + timedelta(seconds=inputs.policy.report_ttl_seconds),
        checks=checks, blockers=blockers, warnings=warnings,
        evidence=canonical_evidence(inputs.evidence),
    )
```

- [ ] **Step 4: Run GREEN and policy regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_capabilities.py tests\operational\test_readiness_report.py tests\operational\test_readiness_policy.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/readiness_checks.py src/orchestrator/operational/readiness_report.py tests/operational/test_readiness_capabilities.py tests/operational/test_readiness_report.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_capabilities.py tests\operational\test_readiness_report.py tests\operational\test_readiness_policy.py -q -p no:cacheprovider
git commit -m "feat: assemble operational readiness reports"
```

### Task 27: Operational Readiness Verifier and Claims

**Files:**
- Create: `src/orchestrator/operational/readiness_verifier.py`
- Create: `tests/operational/test_readiness_verifier.py`
- Create: `tests/operational/test_readiness_database_unavailable.py`

**Interfaces:**
- Consumes: all readiness checks, UoW, EventBus, policy/profile, runtime snapshot, repositories, ID/clock factories.
- Produces: `OperationalReadinessVerifier.evaluate(context) -> OperationalReadinessReport` with persisted or explicit transient behavior.

- [ ] **Step 1: Write staged-transaction and outage RED tests**

```python
def test_verifier_commits_claim_before_running_checks_and_persists_report_after() -> None:
    report = verifier.evaluate(CONTEXT)
    assert lifecycle.calls == ("claim_commit", "checks_without_claim_transaction", "report_commit")
    assert readiness_repository.exists(report.report_id)


def test_database_outage_returns_transient_not_ready_and_never_invokes_gate() -> None:
    report = unavailable_verifier.evaluate(CONTEXT)
    assert report.overall_status is OperationalReadinessStatus.NOT_READY
    assert not readiness_repository.exists(report.report_id)
    ready_gate.assert_not_called()
    assert published.event_type == "operational.readiness.unavailable"
```

Test duplicate active evaluation, `lease_expires_at == started_at + 120 seconds`, expired claim abandonment, lost/replaced claim before final commit, all eleven checks, optional checks, sanitized outage event, event failure logging once, and report-ID repository confirmation. There is no readiness lease-renewal subsystem.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_verifier.py tests\operational\test_readiness_database_unavailable.py -v -p no:cacheprovider
```

Expected: verifier is missing.

- [ ] **Step 3: Implement the verifier without repair behavior**

```python
def evaluate(self, context: ReadinessContext) -> OperationalReadinessReport:
    started_at = self._utc_clock()
    if not self._database_probe.available():
        return self._transient_database_unavailable_report(context, started_at)
    run = self._claim_and_commit(context, started_at)
    checks = self._run_checks_without_claim_transaction(context)
    report = self._assemble(context, run, checks)
    self._persist_if_still_owner(run, report)
    return report
```

Do not qualify, migrate, elevate trust, transition state, authorize, or repair.

- [ ] **Step 4: Run GREEN and all readiness tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_verifier.py tests\operational\test_readiness_database_unavailable.py tests\operational\test_readiness_policy.py tests\operational\test_readiness_local_checks.py tests\operational\test_readiness_database_checks.py tests\operational\test_readiness_capabilities.py tests\operational\test_readiness_report.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/readiness_verifier.py tests/operational/test_readiness_verifier.py tests/operational/test_readiness_database_unavailable.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_readiness_verifier.py tests\operational\test_readiness_database_unavailable.py tests\operational\test_readiness_policy.py tests\operational\test_readiness_local_checks.py tests\operational\test_readiness_database_checks.py tests\operational\test_readiness_capabilities.py tests\operational\test_readiness_report.py -q -p no:cacheprovider
git commit -m "feat: verify operational readiness"
```

### Task 28: FoundationRuntime READY Transition Extension

**Files:**
- Modify: `src/orchestrator/runtime/bootstrap.py`
- Modify: `tests/runtime/test_bootstrap.py`

**Interfaces:**
- Consumes: existing V0.1-B `FoundationRuntime.transition_to()`.
- Produces: the single new allowed transition `INITIALIZING -> READY`; no other transition changes.

- [ ] **Step 1: Add a precise RED transition-table test**

```python
def test_v01c_adds_only_initializing_to_ready() -> None:
    runtime = FoundationRuntime()
    runtime.transition_to(SystemState.INITIALIZING)
    runtime.transition_to(SystemState.READY)
    assert runtime.state is SystemState.READY

    for source in (SystemState.CREATED, SystemState.DEGRADED, SystemState.LOCKED, SystemState.FAILED):
        runtime = runtime_in_state(source)
        with pytest.raises(RuntimeError):
            runtime.transition_to(SystemState.READY)
```

Retain every V0.1-B transition test, including same-state behavior and terminal states.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\runtime\test_bootstrap.py::test_v01c_adds_only_initializing_to_ready -v -p no:cacheprovider
```

Expected: `INITIALIZING -> READY` raises the existing invalid-transition `RuntimeError`.

- [ ] **Step 3: Add only READY to the INITIALIZING target set**

```python
SystemState.INITIALIZING: frozenset(
    {SystemState.DEGRADED, SystemState.LOCKED, SystemState.FAILED, SystemState.READY},
),
```

Do not add any other transition or direct `_state` write.

- [ ] **Step 4: Run GREEN and runtime regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\runtime\test_bootstrap.py tests\runtime\test_local_runtime.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/runtime/bootstrap.py tests/runtime/test_bootstrap.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\runtime\test_bootstrap.py tests\runtime\test_local_runtime.py -q -p no:cacheprovider
git commit -m "feat: permit gated runtime readiness"
```

### Task 29: READY Gate Decisions, Events, and Transition Application

**Files:**
- Create: `src/orchestrator/operational/ready_gate.py`
- Create: `tests/operational/test_ready_gate.py`
- Create: `tests/operational/test_ready_gate_failures.py`

**Interfaces:**
- Consumes: persisted readiness report, FoundationRuntime, EventBus, UoW, active policy/profile/identities, injected ID/clock factories.
- Produces: `ReadyGate.evaluate(report, context) -> ReadyGateDecision` and the only runtime transition request.

- [ ] **Step 1: Write precondition, denial, grant, and ordering RED tests**

```python
def test_invalid_runtime_state_has_zero_side_effects() -> None:
    with pytest.raises(RuntimeError):
        gate.evaluate(ELIGIBLE_REPORT, context_with_state(SystemState.READY))
    assert id_factory.calls == clock.calls == 0
    assert uow_factory.calls == event_bus.calls == 0


def test_grant_orders_persistence_event_transition_application_and_ready_event() -> None:
    decision = gate.evaluate(ELIGIBLE_REPORT, INITIALIZING_CONTEXT)
    assert decision.outcome is ReadyGateOutcome.GRANTED
    assert lifecycle.calls == (
        "decision_pending_commit", "ready_gate.evaluated", "ready_gate.granted",
        "transition_ready", "transition_applied_commit", "runtime.ready",
    )
```

Test every denial code and canonical order, stale report boundary, identity/Worker/profile/policy mismatch, unpersisted report rejection before grant, zero subscribers, partial delivery, decision persistence failure, failed transition, both publication-incident flows (GRANTED: `ready_gate.granted.publication_failed`/`GATE_GRANTED_EVENT_PUBLICATION_FAILED` with a required `transition_id`; DENIED: `ready_gate.denied.publication_failed`/`GATE_DENIED_EVENT_PUBLICATION_FAILED` with `transition_id=None` and the durable `DENIED` decision neither changed nor invalidated), APPLIED persistence failure (`ready_transition.applied_persistence_failed`/`TRANSITION_APPLIED_PERSISTENCE_FAILED` with `READY` intact, no rollback, and the row possibly left `PENDING`, never falsely `FAILED`), and `runtime.ready` publication failure (`runtime.ready.publication_failed`/`RUNTIME_READY_EVENT_PUBLICATION_FAILED` with the row already durably `APPLIED`) without rollback.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_ready_gate.py tests\operational\test_ready_gate_failures.py -v -p no:cacheprovider
```

Expected: ReadyGate service is absent.

- [ ] **Step 3: Implement the exact gate flow**

```python
def evaluate(self, report: OperationalReadinessReport, context: ReadyGateContext) -> ReadyGateDecision:
    self._require_initializing_before_effects(context.foundation_runtime)
    decision_time = self._utc_clock()
    reasons = self._evaluate_report(report, context, decision_time)
    if reasons:
        return self._persist_and_publish_denial(report, context, decision_time, reasons)
    decision, transition = self._persist_grant_and_pending(report, context, decision_time)
    self._publish_pre_transition_events(decision, context)
    context.foundation_runtime.transition_to(SystemState.READY)
    self._mark_applied(transition)
    self._publish_runtime_ready(decision, transition, context)
    return decision
```

Event payloads use `primary_reason_code` and `reason_code_count`; they include no evidence or secrets. Publication failure before READY marks transition failed. Failure after APPLIED never rolls READY back.

The gate appends the matching C6 audit records for its own outcomes: `ready_gate.granted`/`GATE_GRANTED`, `ready_gate.denied`/the matching `GATE_DENIED_*` code, `ready_transition.applied`/`TRANSITION_APPLIED`, and `ready_transition.failed`/`TRANSITION_FAILED_EVENT_PUBLICATION`. The publication-failure incidents are distinct and never substituted for each other: `READY_GATE_GRANTED_PUBLICATION_FAILED`/`GATE_GRANTED_EVENT_PUBLICATION_FAILED` (durable `GRANTED` decision, `PENDING` transition exists, the GRANTED flow cannot publish its decision event, `READY` not applied, `transition_id` required, `causation_id` = the attempted `ready_gate.granted` event) and `READY_GATE_DENIED_PUBLICATION_FAILED`/`GATE_DENIED_EVENT_PUBLICATION_FAILED` (durable `DENIED` decision, no transition row exists, `ready_gate.denied` cannot be published, `transition_id=None`, `causation_id` = the attempted `ready_gate.denied` event, and the `DENIED` decision is neither changed nor invalidated). `RUNTIME_READY_PUBLICATION_FAILED`/`RUNTIME_READY_EVENT_PUBLICATION_FAILED` is reserved for `READY` already applied with the record already durably `APPLIED`, where only `runtime.ready` cannot be published (no rollback, no `FAILED`, no return to `PENDING`). `READY_TRANSITION_APPLIED_PERSISTENCE_FAILED`/`TRANSITION_APPLIED_PERSISTENCE_FAILED` describes a successful `transition_to(READY)` whose durable `PENDING -> APPLIED` update failed: `READY` stays intact, `causation_id` is the `transition_id`, and the row may remain `PENDING` without being falsely marked `FAILED`. Incident records carry IDs, codes, and evidence references only: never exception text, stack traces, paths, DSNs, or raw EventBus failure payloads. A failure that no C6 `event_type`/`code` can express stops the task for an architectural decision instead of inventing a code.

- [ ] **Step 4: Run GREEN and runtime/event regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_ready_gate.py tests\operational\test_ready_gate_failures.py tests\runtime\test_bootstrap.py tests\infrastructure\events\test_bus.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/ready_gate.py tests/operational/test_ready_gate.py tests/operational/test_ready_gate_failures.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest tests\operational\test_ready_gate.py tests\operational\test_ready_gate_failures.py tests\runtime\test_bootstrap.py tests\infrastructure\events\test_bus.py -q -p no:cacheprovider
git commit -m "feat: gate operational ready transition"
```

### Task 30: Pending Transition Reconciliation and Operational Wiring

**Files:**
- Create: `src/orchestrator/operational/ready_transition_reconciler.py`
- Create: `src/orchestrator/operational/runtime.py`
- Modify: `src/orchestrator/runtime/local_runtime.py`
- Create: `tests/operational/test_ready_transition_reconciler.py`
- Create: `tests/operational/test_operational_runtime.py`
- Modify: `tests/runtime/test_local_runtime.py`

**Interfaces:**
- Consumes: LocalRuntimeSnapshot, ingestor, registry, reconcilers, qualification engine, readiness verifier, ReadyGate, UoW, factories.
- Produces: `OperationalRuntime.evaluate(snapshot) -> OperationalReadinessReport` and productive construction without a second state machine.

- [ ] **Step 1: Write two-phase runtime and reconciliation RED tests**

```python
def test_previous_boot_pending_is_abandoned_and_never_applied() -> None:
    reconciler.reconcile(current_boot_id=NEW_BOOT_ID)
    assert repository.require(OLD_TRANSITION_ID).status is ReadyTransitionStatus.ABANDONED
    foundation.transition_to.assert_not_called()


def test_operational_runtime_orders_ingest_qualify_verify_gate() -> None:
    report = runtime.evaluate(LOCAL_SNAPSHOT)
    assert lifecycle.calls == (
        "reconcile", "ingest", "qualify_required", "verify_readiness", "ready_gate",
    )
    assert report.overall_status in {
        OperationalReadinessStatus.READY_ELIGIBLE,
        OperationalReadinessStatus.READY_WITH_WARNINGS,
    }
```

Test no prior READY inheritance, database-unavailable short circuit before gate, optional qualification warnings, failure propagation without unauthorized state writes, factory injection, and preserved V0.1-B LocalRuntime behavior.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_ready_transition_reconciler.py tests\operational\test_operational_runtime.py -v -p no:cacheprovider
```

Expected: reconciler and operational runtime are absent.

- [ ] **Step 3: Implement orchestration and productive factory boundary**

```python
def evaluate(self, snapshot: LocalRuntimeSnapshot) -> OperationalReadinessReport:
    self._transition_reconciler.reconcile(self._boot_id)
    records = self._capability_registry.ingest(snapshot)
    self._qualify_required_and_due_optional(records)
    report = self._readiness_verifier.evaluate(self._context(snapshot))
    if self._readiness_repository.exists(report.report_id):
        self._ready_gate.evaluate(report, self._gate_context(snapshot))
    return report
```

`_qualify_required_and_due_optional(records)` uses the closed Task-22 lifecycle for each selected capability: `run = QualificationEngine.start(...)` followed by `QualificationExecutor.execute(run.qualification_run_id)`. It has no qualification reconciler dependency or periodic abandoned-run sweep. Recovery after a crash begins with a later `start()/claim()`, whose atomic replacement marks the expired prior run `ABANDONED`.

Wire operational services after successful LocalRuntime bootstrap. Keep FoundationRuntime as sole state owner and preserve JSON identity/Worker repositories.

Reconciliation appends `ready_transition.abandoned`/`TRANSITION_ABANDONED_RESTART_RECONCILIATION` for each previous-boot `PENDING` record it abandons. The audit record never applies `READY`, never reuses a previous report, and never replaces `ReadyTransitionRecord`, which remains authoritative for the row status. A `PENDING` row left by an APPLIED persistence failure is reconciled exactly like any other previous-boot `PENDING`: the new boot starts operationally from `INITIALIZING`, runs readiness again, and never inherits a historical `READY`. A `RUNTIME_READY_PUBLICATION_FAILED` incident leaves no `PENDING` row to reconcile, because its record is already durably `APPLIED`; the reconciler must never create, re-apply, or roll back such a row, and it never marks a row `FAILED` merely because an APPLIED update could not be confirmed.

- [ ] **Step 4: Run GREEN and all non-PostgreSQL regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\operational\test_ready_transition_reconciler.py tests\operational\test_operational_runtime.py tests\runtime\test_local_runtime.py tests\integration\test_two_boot.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/operational/ready_transition_reconciler.py src/orchestrator/operational/runtime.py src/orchestrator/runtime/local_runtime.py tests/operational/test_ready_transition_reconciler.py tests/operational/test_operational_runtime.py tests/runtime/test_local_runtime.py
git diff --cached --check
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
git commit -m "feat: integrate operational readiness runtime"
```

### Task 31: Real PostgreSQL, Two-Boot READY, and Failure-Injection Gate

**Files:**
- Create: `tests/integration/postgresql/conftest.py`
- Create: `tests/integration/postgresql/test_migrations.py`
- Create: `tests/integration/postgresql/test_repositories.py`
- Create: `tests/integration/postgresql/test_concurrency.py`
- Create: `tests/integration/test_v01c_two_boot_ready.py`
- Create: `tests/integration/test_v01c_failure_injection.py`
- Create: `scripts/verify_v01c.py`

**Interfaces:**
- Consumes: complete V0.1-C production wiring and `ORCHESTRATOR_TEST_POSTGRES_DSN`.
- Produces: mandatory real-PostgreSQL contract gate, Two-Boot READY proof, and final failure matrix.

- [ ] **Step 1: Write the mandatory PostgreSQL fixtures and failing contract tests**

```python
@pytest.fixture(scope="session")
def postgres_dsn() -> str:
    value = os.environ.get("ORCHESTRATOR_TEST_POSTGRES_DSN")
    if not value:
        pytest.fail("ORCHESTRATOR_TEST_POSTGRES_DSN is required for the V0.1-C gate")
    return value


@pytest.mark.postgres_integration
def test_real_postgresql_migration_uow_concurrency_and_rollback(postgres_dsn) -> None:
    database = migrated_isolated_database(postgres_dsn)
    assert database.current_revision() == ("0003_v01c_operational_healthcheck",)
    assert_real_repository_contracts(database)
    assert_claim_contention_and_lease_recovery(database)
    assert_integrity_probe_leaves_no_sentinel(database)
```

The real migration gate also verifies that schema `orchestrator_healthcheck` and table `integrity_sentinels` exist with exactly the two UUID columns and primary key from Task 19; the runtime role has only the required schema usage and table select/insert capabilities; the probe uses an independent confirmation connection; concurrent probes use distinct sentinel IDs; successful and normally interrupted runs leave zero committed sentinel rows; no DELETE masks rollback defects; no business/operational table is touched; and no SQL, DSN, credential or sentinel value leaks through results, evidence or public errors. Task 31 verifies this relation and behavior but never creates or repairs them.

The fixture creates an isolated schema/database namespace and cleans it without logging the DSN. RED must reflect missing or incorrect real adapter behavior, never SQLite success.

The `postgres_integration` concurrency gate must also include these named tests against real PostgreSQL transactions and two independent sessions (never SQLite):

- `test_concurrent_claims_with_no_existing_run_create_exactly_one_active_run`: start with one `CapabilityRecord` and no active run; concurrently call `claim()` for the same `CapabilityKey` with distinct run IDs and overlapping live leases. One transaction creates and commits the run; the other waits on the parent `CapabilityRecordRow FOR UPDATE` lock, then observes the live run and receives `ClaimUnavailableError`. Exactly one active run persists.
- `test_concurrent_claims_replacing_expired_run_create_exactly_one_new_active_run`: start with one `CapabilityRecord` and one expired run; concurrently claim with distinct new run IDs. The old run becomes `ABANDONED` exactly once; one new active run persists; the competing claim waits, observes it, and receives `ClaimUnavailableError`.
- `test_concurrent_first_readiness_claims_create_exactly_one_active_evaluation`: start with no readiness evaluation for a `(system_identity_id, worker_id)` pair. Two independent PostgreSQL transactions claim concurrently with different evaluation IDs and overlapping live leases. Exactly one active evaluation persists; the competitor waits on the `readiness_claim_locks` row, observes the committed live evaluation, and receives `ClaimUnavailableError`.
- `test_concurrent_readiness_claims_replace_expired_evaluation_exactly_once`: start with one expired evaluation for the same pair. Two concurrent replacements use distinct IDs; the old row becomes `ABANDONED` once, exactly one new active row persists, and the competitor receives `ClaimUnavailableError`.
- `test_readiness_claims_for_different_keys_do_not_share_serialization_lock`: verify that distinct `(system_identity_id, worker_id)` keys can progress independently.

The gate also verifies the deterministic semantics owned by Task 12 under real PostgreSQL transactions and adversarial interleavings:

- two concurrent `CapabilityRepository.put()` calls using the same expected revision result in exactly one success and one `OptimisticConcurrencyError`, and the durable revision advances exactly once;
- two concurrent `ReadyGateRepository.put_transition()` calls using the same expected revision result in exactly one success and one `OptimisticConcurrencyError`, and the durable revision advances exactly once;
- append-only uniqueness races cover capability assessments, qualification results, qualification assessments, readiness reports, readiness checks associated through an explicit `report_id`, READY decisions, and operational audit records;
- concurrent identical retries are idempotent: exactly one durable row remains and its canonical content is unchanged;
- concurrent divergent retries for the same ID raise `AppendOnlyConflictError`; the original durable row remains unchanged and no update, replacement, merge, or delete occurs;
- adversarial PostgreSQL interleavings and driver failures remain sanitized: public errors expose no DSN, SQL, credentials, driver details, or raw exception text; and
- the existing qualification/readiness claim races, first-claim no-row cases, expired-claim replacements, and distinct key/pair isolation remain mandatory.

Task 31 verifies these Task 12 guarantees; it does not redefine them. If real PostgreSQL exposes a defect, stop the gate and route a focused correction to the task that owns the affected implementation instead of silently fixing it in Task 31.

Session doubles in Task 12 verify lock request and ordering only; they are not proof of PostgreSQL concurrency behavior.

- [ ] **Step 2: Write Two-Boot READY and failure-injection tests before fixes**

```python
@pytest.mark.postgres_integration
def test_two_boot_rechecks_and_reaches_ready_twice(shared_bootstrap_state, postgres_dsn) -> None:
    boot1 = run_complete_boot(shared_bootstrap_state, postgres_dsn)
    boot2 = run_complete_boot(shared_bootstrap_state, postgres_dsn)
    assert boot1.system_identity_id == boot2.system_identity_id
    assert boot1.worker_id == boot2.worker_id
    assert boot1.report_id != boot2.report_id
    assert boot1.final_state is boot2.final_state is SystemState.READY
    assert boot2.reused_ready is False


@pytest.mark.postgres_integration
@pytest.mark.parametrize("failure", V01C_FAILURE_MATRIX)
def test_failure_matrix_never_grants_false_ready(failure, postgres_dsn) -> None:
    outcome = run_with_injected_failure(failure, postgres_dsn)
    assert outcome.false_ready is False
    assert outcome.secrets_exposed is False
```

The matrix contains database outage, secret resolution failure, wrong schema, UoW commit/rollback failure, revision conflict, lost lease, timeout, output overflow, storage permission/cleanup failure, unconfirmed PostgreSQL rollback, required unavailable/revoked/expired capability, blocking health, event zero/partial/failure policy, stale/mismatched report, crash after PENDING, APPLIED persistence failure, and `runtime.ready` failure.

- [ ] **Step 3: Run RED against a real PostgreSQL instance**

```powershell
if (-not $env:ORCHESTRATOR_TEST_POSTGRES_DSN) { throw "ORCHESTRATOR_TEST_POSTGRES_DSN is required." }
.\.venv\Scripts\python.exe -m pytest tests\integration\postgresql tests\integration\test_v01c_two_boot_ready.py tests\integration\test_v01c_failure_injection.py -v -m postgres_integration -p no:cacheprovider
```

Expected: tests fail only at uncovered integration boundaries; a missing DSN is a hard failure, not a skip.

- [ ] **Step 4: Classify any unexpected integration failure before editing production**

Every production behavior exercised here must already belong to Tasks 1–30. If a new integration test exposes a missing contract, architecture decision, or production behavior absent from those tasks, stop and amend this plan before editing. If it exposes an implementation defect within an already specified task, pause Task 31, return to that owning task with a focused RED test, commit the correction using that task's exact file list, and then restart the Task 31 gate. Do not mix production corrections into the final-gate commit. Do not weaken assertions, add SQLite, auto-migrate at startup, assume Docker, expose secrets, or bypass claims/gate checks.

- [ ] **Step 5: Run the complete final gate**

```powershell
if (-not $env:ORCHESTRATOR_TEST_POSTGRES_DSN) { throw "ORCHESTRATOR_TEST_POSTGRES_DSN is required." }
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\integration\postgresql tests\integration\test_v01c_two_boot_ready.py tests\integration\test_v01c_failure_injection.py -q -m postgres_integration -p no:cacheprovider
.\.venv\Scripts\python.exe scripts\verify_v01c.py
git diff --check
git status --short
```

`scripts/verify_v01c.py` verifies the DSN exists, invokes both pytest gates, checks Alembic exact revision, confirms no sentinel remains, and exits non-zero on any failure. Expected: every command exits zero and status lists only the seven Task 31 files.

- [ ] **Step 6: Review scope and commit the final gate**

```powershell
git diff --check
git add tests/integration/postgresql/conftest.py tests/integration/postgresql/test_migrations.py tests/integration/postgresql/test_repositories.py tests/integration/postgresql/test_concurrency.py tests/integration/test_v01c_two_boot_ready.py tests/integration/test_v01c_failure_injection.py scripts/verify_v01c.py
git diff --cached --check
if (-not $env:ORCHESTRATOR_TEST_POSTGRES_DSN) { throw "ORCHESTRATOR_TEST_POSTGRES_DSN is required." }
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\integration\postgresql tests\integration\test_v01c_two_boot_ready.py tests\integration\test_v01c_failure_injection.py -q -m postgres_integration -p no:cacheprovider
.\.venv\Scripts\python.exe scripts\verify_v01c.py
git commit -m "test: verify operational readiness and failures"
```

## Requirement Traceability

| Spec area | Primary plan tasks | Final evidence |
|---|---|---|
| C1 Capability Registry | 1–2, 7–14 | Contract, mapper, repository, transition, concurrency, and revocation tests |
| C2 Qualification Registry | 3, 15 | Profile catalog, versioning, validation, and immutable contract tests |
| C3 Qualification Engine | 16–23 | Environment, runner, controlled probes, deterministic policy, claims, leases, completion, and freshness tests |
| C4 Operational Readiness | 4, 24–27 | Policy, eleven fixed checks, optional capability checks, persisted reports, claims, and transient outage tests |
| C5 READY Gate | 5, 28–30 | FoundationRuntime transition, decision/event behavior, gate state machine, reconciliation, and wiring tests |
| C6 Operational Audit | 5, 12–14, 29–30 | Closed audit taxonomy, append-only audit contract tests, revocation audit, and publication-incident audit behavior |
| Cross-component and failure proof | 31 | Real PostgreSQL contracts, Two-Boot READY, failure injection, verification script, and clean-tree gate |

## V0.1-C Completion Gate

After Task 31, verify from `feature/v0.1-c-operational-core`:

```powershell
if (-not $env:ORCHESTRATOR_TEST_POSTGRES_DSN) { throw "ORCHESTRATOR_TEST_POSTGRES_DSN is required." }
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider
.\.venv\Scripts\python.exe -m pytest tests\integration\postgresql tests\integration\test_v01c_two_boot_ready.py tests\integration\test_v01c_failure_injection.py -q -m postgres_integration -p no:cacheprovider
.\.venv\Scripts\python.exe scripts\verify_v01c.py
git diff --check
git status --short
git log --oneline --decorate -35
```

The milestone closes only when the real PostgreSQL schema and repositories, claims/leases, qualification, freshness, all readiness checks, report persistence, READY gate, closed operational audit taxonomy, reconciliation, Two-Boot READY proof, and failure matrix pass; `git status --short` is empty; `main` remains `031f93b`; V0.1-B remains `70ab5e4`; and no path equates READY with authorization or execution.
