# Orchestrator V0.1-C Task 12 PostgreSQL Repositories and UoW Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the five PostgreSQL operational repository adapters and one SQLAlchemy operational unit of work behind the committed V0.1-C ports, without exposing infrastructure types, secrets, or migration behavior, and without implementing Task 13 adversarial/concurrent verification.

**Architecture:** Every repository receives the single SQLAlchemy `Session` owned by `SqlAlchemyOperationalUnitOfWork` and maps only through the explicit Task 9 mappers. Task 12 establishes the complete deterministic public contract with session doubles: repository wiring, claim and lease behavior, explicit readiness associations, revision-conditioned updates, canonical append-only retries, deterministic reads, sanitized infrastructure boundaries, and transaction ownership. Task 13 adds adversarial and concurrent verification of that already-complete contract; real PostgreSQL contention remains an integration gate.

**Tech Stack:** Python 3.14.x, SQLAlchemy 2.x, Psycopg 3, PostgreSQL, Pydantic 2.13.5, pytest 9.1.1, PowerShell.

**Spec:** `docs/superpowers/specs/2026-09-14-orchestrator-v0.1-c-operational-core-design.md`

## Global Constraints

- Work only on `feature/v0.1-c-operational-core`; never modify `main` or V0.1-B.
- PostgreSQL is the only production operational authority; never use SQLite as a substitute.
- One operational UoW coordinates exactly capabilities, qualifications, readiness, ready gate, and audit through one `Session` and one transaction.
- Commit is explicit. Exit without commit, exit with an exception, and commit failure roll back; commit failure becomes sanitized `OperationalPersistenceError`.
- Repositories accept and return domain contracts only. Never expose ORM rows, `Session`, `Connection`, SQLAlchemy results, or lazy proxies.
- Use the committed explicit mappers. Mapping failures become sanitized `OperationalPersistenceError`.
- `claim(...)` receives no `now`; incoming `started_at` is the acquisition-time liveness instant.
- `ReadinessRepository.claim(system_identity_id, worker_id, evaluation_id, operational_profile_id, operational_profile_version, started_at, lease_expires_at)` receives both profile values explicitly from orchestration and persists them verbatim; no repository default, lookup, derivation, or normalization is allowed.
- Readiness claims serialize by `(system_identity_id, worker_id)` in one UoW: `INSERT ... ON CONFLICT DO NOTHING` into infrastructure-only `readiness_claim_locks`, then `SELECT ... FOR UPDATE` of that exact row before evaluating or inserting a readiness run. This coordination table has only two non-null UUID columns forming its composite primary key. The caller does not pre-lock.
- `SqlQualificationRepository.claim()` itself serializes by `CapabilityKey`: lock the parent `CapabilityRecordRow` selected by `(worker_id, capability_id, provider_reference)` with `FOR UPDATE` before inspecting or inserting any `QualificationRunRow`, even if no active run exists. The caller supplies no pre-lock. A missing parent raises sanitized `OperationalPersistenceError` and inserts no run.
- Existing lease `> started_at` is live; existing lease `<= started_at` is expired and may be replaced as `ABANDONED`.
- `require_owned_live_*_for_update(..., now)` keeps explicit `now`, obtains a row lock, and rejects missing, replaced, terminal, or expired ownership.
- No heartbeat, renewal, extension, general reclaim, standalone abandon, or background reconciliation API.
- `add_report(report)` persists report evidence. `add_checks(report_id, checks)` owns the explicit child association. No `add_evidence` or hidden current-report state exists.
- Only `CapabilityRepository.put(..., expected_revision=...)` and `ReadyGateRepository.put_transition(..., expected_revision=...)` expose optimistic revision input.
- Repositories never commit or publish external events.
- No bootstrap persistence, WorkerRegistry, identity authority, external execution, distributed transaction, or migration belongs here.
- Never call `metadata.create_all`, Alembic `command.upgrade`, or automatic schema repair.
- Driver, SQL, DSN, credentials, resolved secrets, paths, commands, exception text, stdout, and stderr must not cross the boundary.
- Use `.\.venv\Scripts\python.exe -m pytest` with unique local `--basetemp=.pytest_cache\temp\task12-...` paths.

## Review Focus

1. **Stale revision and silent overwrite:** Task 1 test `test_capability_put_zero_rows_raises_without_retry_or_overwrite` and the equivalent Task 4 transition test prove zero affected rows raise `OptimisticConcurrencyError`, exactly one statement is attempted, and a successful update advances revision by exactly one.
2. **Canonical append equivalence and divergence:** Task 5 test `test_audit_append_identical_retry_is_noop_and_divergent_retry_conflicts`, plus the same three-case matrix for every append-only method owned by Tasks 1–4, proves new-ID insert, identical retry without mutation, and divergent same-ID `AppendOnlyConflictError`.
3. **Claim lease boundary and hidden time:** Task 2 test `test_qualification_claim_uses_incoming_started_at_at_both_lease_boundaries` proves `>` rejects, `<=` replaces, and no clock is consulted; Task 3 applies the same rule to readiness.
4. **Partial transaction after commit failure:** Task 6 test `test_commit_failure_rolls_back_closes_and_raises_sanitized_error` proves rollback and close after a failed shared transaction.
5. **Mapping and persistence sanitization:** Task 7 test `test_mapper_failure_is_sanitized_without_sql_dsn_or_credentials` proves malformed rows and persistence failures cannot leak SQL, DSNs, credentials, driver exceptions, or sensitive parameters.

---

## File Map

### Create

- `src/orchestrator/infrastructure/operational/postgresql/repositories.py` — five SQL repository adapters and small sanitized mapping/execution helpers; no session ownership.
- `src/orchestrator/infrastructure/operational/postgresql/uow.py` — `SqlAlchemyOperationalUnitOfWork` and its factory; owns one session and transaction.
- `tests/infrastructure/operational/postgresql/test_repositories_unit.py` — session-double tests for repositories, claims, mapping, ordering, and sanitization.
- `tests/infrastructure/operational/postgresql/test_uow_unit.py` — session/factory transaction tests and forbidden-surface guards.

### Consume Without Modification

- `src/orchestrator/operational/ports/persistence.py`
- `src/orchestrator/infrastructure/operational/postgresql/models.py`
- `src/orchestrator/infrastructure/operational/postgresql/mappers.py`
- `src/orchestrator/infrastructure/operational/postgresql/database.py`
- existing operational port, mapper, database, schema, migration, and secret tests.

If implementation requires any spec, master plan, port, mapper, model, migration, configuration, or package-export change, stop before editing and return to Chat arquitectónico.

## Test Boundary

Session doubles verify mapper selection, predicates, ordering, requested row locks, claim decisions, explicit report association, deterministic affected-row handling, exact revision progression, canonical append-only equivalence/divergence, one shared session, transaction calls, sanitization, and absence of forbidden behavior. They do not prove PostgreSQL lock scheduling, isolation, uniqueness races, real competing-writer interleavings, or driver-specific constraint timing.

Task 12 adds no Docker, PostgreSQL fixture, SQLite, or integration harness. Task 13 and the `postgres_integration` gate later stress the same contract with competing claims, `FOR UPDATE`, two writers, uniqueness races, concurrent identical/divergent retries, timing/interleavings, and transaction durability; they do not define the deterministic semantics for the first time.

## Task 1: Capability Repository and Shared Adapter Boundary

**Files:**
- Create: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`
- Create: `src/orchestrator/infrastructure/operational/postgresql/repositories.py`
- Test: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`

**Interfaces:**
- Consumes: `CapabilityRepository`, `CapabilityKey`, capability mappers/rows, injected `Session`.
- Produces: `SqlCapabilityRepository.get`, `require`, `require_for_update`, `list_current`, `add`, `put`, `add_assessment`.

- [ ] **Step 1: Write capability RED tests**

```python
def test_capability_reads_map_rows_in_canonical_order() -> None:
    repository = SqlCapabilityRepository(session_with_scalars(ROW_B, ROW_A))
    assert repository.get(KEY_A) == RECORD_A
    assert repository.list_current(WORKER_ID) == (RECORD_A, RECORD_B)


def test_capability_require_for_update_requests_row_lock() -> None:
    session = recording_session_returning(ROW_A)
    assert SqlCapabilityRepository(session).require_for_update(KEY_A) == RECORD_A
    assert session.last_statement._for_update_arg is not None
```

Also pin composite-key predicates, `get -> None`, stable missing-record error, explicit mapper calls, `session.add` for new records/assessments, no commit, and domain return types. For `put`, test a successful expected-revision update advances exactly to `expected_revision + 1`; zero affected rows raise `OptimisticConcurrencyError`; neither path retries, silently overwrites, nor accepts an arbitrary revision jump. For append-only `add_assessment`, test the full deterministic matrix: a new ID inserts once, an identical canonical retry succeeds without a second insert or mutation, and divergent content with the same ID raises `AppendOnlyConflictError` while the existing row remains unchanged.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-capability-red
```

Expected: import failure because `repositories.py` or `SqlCapabilityRepository` is absent.

- [ ] **Step 3: Implement the minimal capability adapter**

```python
class SqlCapabilityRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, key: CapabilityKey) -> CapabilityRecord | None:
        row = self._session.scalar(_capability_by_key(key))
        return None if row is None else _map_from_row(
            "capability record mapping failed",
            CapabilityRecordMapper.from_row,
            row,
        )
```

`require_for_update` adds `with_for_update()`. `list_current` orders `capability_id ASC, provider_reference ASC`. `put` uses one revision-conditioned `UPDATE`; rowcount `1` returns revision `expected_revision + 1`, while rowcount `0` raises `OptimisticConcurrencyError` without retry or mutation. `add_assessment` compares canonical domain content for an existing ID and never updates or replaces that row. Helpers translate unexpected SQLAlchemy/driver or mapping failures to stable messages with `from None`, while preserving typed persistence errors. Repositories never commit.

- [ ] **Step 4: Run GREEN and regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-capability-green
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_mappers.py tests\operational\test_ports.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-capability-regression
git diff --check
```

- [ ] **Step 5: Review and commit**

```powershell
git add src/orchestrator/infrastructure/operational/postgresql/repositories.py tests/infrastructure/operational/postgresql/test_repositories_unit.py
git diff --cached --check
git commit -m "feat: add operational capability repository"
```

## Task 2: Qualification Claims and Completion

**Files:**
- Modify: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`
- Modify: `src/orchestrator/infrastructure/operational/postgresql/repositories.py`
- Test: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`

**Interfaces:**
- Consumes: qualification/probe contracts, rows, mappers, `CapabilityKey`, and the exact `profile_version` selected by `QualificationEngine`.
- Produces: `SqlQualificationRepository.claim`, `require_owned_live_run_for_update`, `add_results`, `add_assessment`, `complete`. The exact claim signature is `claim(key, run_id, profile_version, started_at, lease_expires_at) -> QualificationRun`; no `now` or default profile version is permitted.

- [ ] **Step 1: Write qualification RED tests**

```python
def test_qualification_claim_uses_incoming_started_at_at_both_lease_boundaries() -> None:
    with pytest.raises(ClaimUnavailableError):
        repository_with_expiry(STARTED_AT + SECOND).claim(
            KEY, NEW_RUN_ID, PROFILE_VERSION, STARTED_AT, LEASE_EXPIRES_AT,
        )
    repository = repository_with_expiry(STARTED_AT)
    claimed = repository.claim(
        KEY, NEW_RUN_ID, PROFILE_VERSION, STARTED_AT, LEASE_EXPIRES_AT,
    )
    assert repository.superseded_status is QualificationRunStatus.ABANDONED
    assert claimed.qualification_run_id == NEW_RUN_ID
    assert claimed.profile_version == PROFILE_VERSION
    assert claimed.revision == 1


def test_owned_live_run_locks_and_rejects_expiry_equality() -> None:
    repository = repository_with_claim(lease_expires_at=NOW)
    with pytest.raises(ClaimUnavailableError):
        repository.require_owned_live_run_for_update(RUN_ID, NOW)
    assert repository.session.last_statement._for_update_arg is not None
```

Also test no hidden clock, missing/wrong/terminal claim, live ownership, exact creation values, exact preservation of the supplied `profile_version`, `revision=1`, replacement under one session, tuple results, assessment mapper, completion, no expected-revision parameter, no renew method, no profile catalog lookup/default/constant/derivation, and no auto-commit. Apply the append-only three-case matrix independently to `add_results` (for every `ProbeResult` ID) and `add_assessment`: new IDs insert once; identical canonical retries are no-ops; divergent same-ID retries raise `AppendOnlyConflictError`; no existing result or assessment is updated, deleted, or replaced.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -k qualification -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-qualification-red
```

- [ ] **Step 3: Implement claim operations**

```python
capability = _fetch_row(_QUALIFICATION_READ_FAILED, self._session, _capability_by_key(key).with_for_update())
if capability is None:
    raise OperationalPersistenceError("qualification capability record not found")
existing = self._session.scalar(_active_qualification_for_key(key).with_for_update())
if existing is not None and existing.lease_expires_at > started_at:
    raise ClaimUnavailableError("qualification claim unavailable")
if existing is not None:
    _mark_qualification_abandoned(existing, completed_at=started_at)
self._session.add(QualificationRunMapper.to_row(new_claim))
```

Only incoming `started_at` decides acquisition liveness. The supplied `profile_version` is persisted exactly in the new `QualificationRun`, whose initial `revision` is `1`; the repository never derives or selects the version. The later ownership method uses explicit `now`. `complete` updates the already locked/validated run in the caller transaction and never renews, reacquires, or commits. Result and assessment inserts use canonical equality for deterministic idempotent retries and raise `AppendOnlyConflictError` on same-ID divergence without mutating the persisted row.

- [ ] **Step 4: Run GREEN and regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -k qualification -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-qualification-green
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_qualification.py tests\operational\test_ports.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-qualification-regression
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/infrastructure/operational/postgresql/repositories.py tests/infrastructure/operational/postgresql/test_repositories_unit.py
git diff --cached --check
git commit -m "feat: persist qualification claims"
```

## Task 3: Readiness Claims and Explicit Report Associations

**Files:**
- Modify: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`
- Modify: `src/orchestrator/infrastructure/operational/postgresql/repositories.py`
- Test: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`

**Interfaces:**
- Consumes: readiness contracts, rows, and mappers.
- Produces: `SqlReadinessRepository.claim`, `require_owned_live_claim_for_update`, `add_report`, `add_checks`, `complete`, `get`, `exists`.
- The exact claim argument order is `system_identity_id, worker_id, evaluation_id, operational_profile_id, operational_profile_version, started_at, lease_expires_at`; the selected profile belongs to orchestration, not this repository. Claim first ensures and locks the `(system_identity_id, worker_id)` coordination row, then inspects the active evaluation under the same transaction. An existing lease `> started_at` rejects; `<= started_at` abandons and replaces. No implicit clock or caller-side lock.

- [ ] **Step 1: Write readiness RED tests**

```python
def test_readiness_report_owns_evidence_and_checks_require_explicit_report_id() -> None:
    repository = SqlReadinessRepository(recording_session())
    repository.add_report(REPORT)
    repository.add_checks(REPORT.report_id, REPORT.checks)
    assert repository.session.added_report.evidence == EXPECTED_EVIDENCE_JSON
    assert {row.report_id for row in repository.session.added_checks} == {REPORT.report_id}
    assert not hasattr(repository, "_current_report_id")
```

Also test claim `>`/`<=` boundaries, pair predicates, no hidden clock, locked ownership at equality, missing/replaced/terminal rejection, `get` loading checks by `check_id ASC`, `exists`, full materialization after close, no `add_evidence`, explicit child association, complete linking report ID, and no auto-commit. Apply the append-only three-case matrix independently to `add_report` and every `(report_id, check_id)` written by `add_checks`: a new identity inserts once, an identical canonical retry is a no-op, divergent content under the same identity raises `AppendOnlyConflictError`, and the persisted report/check remains unchanged.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -k readiness -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-readiness-red
```

- [ ] **Step 3: Implement readiness persistence**

```python
def add_report(self, report: OperationalReadinessReport) -> None:
    report_row, _ = OperationalReadinessReportMapper.to_row(report)
    self._session.add(report_row)

def add_checks(self, report_id: UUID, checks: tuple[ReadinessCheck, ...]) -> None:
    self._session.add_all(
        ReadinessCheckMapper.to_row(check, report_id=report_id)
        for check in checks
    )
```

Do not insert checks from `add_report`; evidence stays on the report row. `get` loads and maps report plus checks before returning. Report and check retries compare canonical persisted content and never update, replace, or delete existing evidence. Claim behavior mirrors qualification.

- [ ] **Step 4: Run GREEN and regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -k readiness -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-readiness-green
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_readiness.py tests\operational\test_ports.py tests\infrastructure\operational\postgresql\test_mappers.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-readiness-regression
git diff --check
```

- [ ] **Step 5: Commit**

```powershell
git add src/orchestrator/infrastructure/operational/postgresql/repositories.py tests/infrastructure/operational/postgresql/test_repositories_unit.py
git diff --cached --check
git commit -m "feat: persist readiness claims and reports"
```

## Task 4: READY Gate Repository

**Files:**
- Modify: `src/orchestrator/infrastructure/operational/postgresql/repositories.py`
- Modify: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`
- Test: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`

**Interfaces:**
- Consumes: ready-gate contracts, rows, and mappers.
- Produces: all seven committed `ReadyGateRepository` methods.

- [ ] **Step 1: Write RED tests** for decision/transition insert/get, missing `require`, pending filters, `created_at ASC, transition_id ASC`, mapper materialization, no auto-commit, and the complete deterministic contracts: `add_decision` uses the append-only three-case matrix; successful `put_transition` advances exactly to `expected_revision + 1`; zero affected rows raise `OptimisticConcurrencyError`; no update retries, overwrites silently, or permits an arbitrary revision jump.

```python
def test_pending_transitions_are_deterministically_ordered() -> None:
    repository = SqlReadyGateRepository(session_with_scalars(ROW_B, ROW_A))
    assert repository.list_pending(SYSTEM_ID, WORKER_ID) == (TRANSITION_A, TRANSITION_B)
```

Task 12 proves decision duplicates and stale revisions deterministically with session doubles. Task 13 retains only concurrent duplicate races, two-writer contention, and adversarial interleavings.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -k ready_gate -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-ready-gate-red
```

- [ ] **Step 3: Implement the READY gate adapter**

```python
def list_pending(
    self,
    system_identity_id: UUID,
    worker_id: UUID,
) -> tuple[ReadyTransitionRecord, ...]:
    statement = (
        select(ReadyTransitionRecordRow)
        .join(
            ReadyGateDecisionRow,
            ReadyGateDecisionRow.decision_id == ReadyTransitionRecordRow.decision_id,
        )
        .where(
            ReadyGateDecisionRow.system_identity_id == system_identity_id,
            ReadyGateDecisionRow.worker_id == worker_id,
            ReadyTransitionRecordRow.status == ReadyTransitionStatus.PENDING,
        )
        .order_by(
            ReadyTransitionRecordRow.created_at.asc(),
            ReadyTransitionRecordRow.transition_id.asc(),
        )
    )
    return tuple(ReadyTransitionRecordMapper.from_row(row) for row in self._session.scalars(statement))
```

Use explicit mapper-based reads/inserts and one revision-conditioned transition update. Rowcount `1` returns revision `expected_revision + 1`; rowcount `0` raises `OptimisticConcurrencyError` without retry. Decision retries compare canonical domain content: identical content is a no-op and divergent same-ID content raises `AppendOnlyConflictError` without mutation. Do not add gate policy, runtime transitions, events, or automatic retries.

- [ ] **Step 4: Run GREEN and regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -k ready_gate -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-ready-gate-green
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_ready_gate.py tests\operational\test_ports.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-ready-gate-regression
git diff --check
```

- [ ] **Step 5: Review and commit**

```powershell
git diff -- src/orchestrator/infrastructure/operational/postgresql/repositories.py tests/infrastructure/operational/postgresql/test_repositories_unit.py
git add src/orchestrator/infrastructure/operational/postgresql/repositories.py tests/infrastructure/operational/postgresql/test_repositories_unit.py
git diff --cached --check
git commit -m "feat: persist ready gate records"
```

## Task 5: Operational Audit Repository

**Files:**
- Modify: `src/orchestrator/infrastructure/operational/postgresql/repositories.py`
- Modify: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`
- Test: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`

**Interfaces:**
- Consumes: closed C6 contracts, audit mapper/row.
- Produces: `append`, `get`, and typed `query`.

- [ ] **Step 1: Write audit RED tests**

```python
def test_audit_query_combines_filters_and_orders_ties_by_audit_id() -> None:
    repository = SqlOperationalAuditRepository(session_with_scalars(ROW_B, ROW_A))
    records = repository.query(
        event_type=EVENT_TYPE, code=CODE, system_identity_id=SYSTEM_ID,
        worker_id=WORKER_ID, correlation_id=CORRELATION_ID,
        capability_id=CAPABILITY_ID,
    )
    assert records == (AUDIT_A, AUDIT_B)
    assert repository.session.uses_all_filters_with_and()
    assert repository.session.ordering == ("occurred_at ASC", "audit_id ASC")
```

Also test empty tuple, omitted `None` filters, get or `None`, closed enums, and fully materialized domain objects. `append` must pass the complete deterministic matrix: a new `audit_id` inserts once; an identical canonical retry succeeds without another insert, update, delete, replacement, or mutation; divergent content with the same ID raises `AppendOnlyConflictError`; the original row remains unchanged.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -k audit -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-audit-red
```

- [ ] **Step 3: Implement query construction and mapping**

```python
statement = select(OperationalAuditRecordRow)
for predicate in _audit_predicates(filters):
    statement = statement.where(predicate)
statement = statement.order_by(
    OperationalAuditRecordRow.occurred_at.asc(),
    OperationalAuditRecordRow.audit_id.asc(),
)
return tuple(OperationalAuditMapper.from_row(row) for row in self._session.scalars(statement))
```

`append` first resolves an existing ID through the same mapper/canonical contract boundary. It inserts only a new ID, treats canonically identical content as an idempotent success, and raises `AppendOnlyConflictError` for divergent content without issuing update, delete, replace, merge, or upsert.

- [ ] **Step 4: Run GREEN and regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -k audit -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-audit-green
.\.venv\Scripts\python.exe -m pytest tests\operational\contracts\test_audit.py tests\operational\test_ports.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-audit-regression
git diff --check
```

- [ ] **Step 5: Review and commit**

```powershell
git diff -- src/orchestrator/infrastructure/operational/postgresql/repositories.py tests/infrastructure/operational/postgresql/test_repositories_unit.py
git add src/orchestrator/infrastructure/operational/postgresql/repositories.py tests/infrastructure/operational/postgresql/test_repositories_unit.py
git diff --cached --check
git commit -m "feat: query operational audit records"
```

## Task 6: Operational Unit of Work and Factory

**Files:**
- Create: `tests/infrastructure/operational/postgresql/test_uow_unit.py`
- Create: `src/orchestrator/infrastructure/operational/postgresql/uow.py`
- Test: `tests/infrastructure/operational/postgresql/test_uow_unit.py`

**Interfaces:**
- Consumes: callable session factory and all five SQL adapters.
- Produces: `SqlAlchemyOperationalUnitOfWork` and `SqlAlchemyOperationalUnitOfWorkFactory`.

- [ ] **Step 1: Write UoW RED tests**

```python
def test_five_repositories_share_exactly_one_session() -> None:
    with SqlAlchemyOperationalUnitOfWork(SESSION_FACTORY) as uow:
        assert {repo._session for repo in (
            uow.capabilities, uow.qualifications, uow.readiness,
            uow.ready_gate, uow.audit,
        )} == {SESSION}


def test_commit_failure_rolls_back_closes_and_raises_sanitized_error() -> None:
    session = failing_commit_session("postgresql://user:secret@host/db SELECT password")
    with pytest.raises(OperationalPersistenceError) as captured:
        with SqlAlchemyOperationalUnitOfWork(factory_for(session)) as uow:
            uow.commit()
    assert session.rollbacks == 1 and session.closed
    assert "secret" not in str(captured.value) and "SELECT" not in str(captured.value)
```

Also test explicit commit once, no-commit rollback, exception rollback, close once, explicit rollback, distinct factory sessions, repository construction after enter, no public session/connection property, and append plus mutable update sharing one transaction.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_uow_unit.py -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-uow-red
```

- [ ] **Step 3: Implement UoW ownership**

```python
def __enter__(self) -> Self:
    session = self._session_factory()
    self._session = session
    self.capabilities = SqlCapabilityRepository(session)
    self.qualifications = SqlQualificationRepository(session)
    self.readiness = SqlReadinessRepository(session)
    self.ready_gate = SqlReadyGateRepository(session)
    self.audit = SqlOperationalAuditRepository(session)
    return self
```

`commit` translates failure after rollback; `__exit__` rolls back without successful commit or on exception and always closes. The factory returns a fresh UoW and never resolves secrets, builds an engine, connects early, or migrates.

- [ ] **Step 4: Run GREEN and database/port regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_uow_unit.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-uow-green
.\.venv\Scripts\python.exe -m pytest tests\operational\test_ports.py tests\infrastructure\operational\postgresql\test_database.py tests\infrastructure\operational\postgresql\test_schema.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-uow-regression
git diff --check
```

- [ ] **Step 5: Review and commit**

```powershell
git diff -- src/orchestrator/infrastructure/operational/postgresql/uow.py tests/infrastructure/operational/postgresql/test_uow_unit.py
git add src/orchestrator/infrastructure/operational/postgresql/uow.py tests/infrastructure/operational/postgresql/test_uow_unit.py
git diff --cached --check
git commit -m "feat: coordinate operational transactions"
```

## Task 7: Mapper Failure Sanitization and Forbidden Infrastructure Guards

**Files:**
- Modify: `src/orchestrator/infrastructure/operational/postgresql/repositories.py`
- Modify: `src/orchestrator/infrastructure/operational/postgresql/uow.py`
- Modify: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`
- Modify: `tests/infrastructure/operational/postgresql/test_uow_unit.py`
- Test: `tests/infrastructure/operational/postgresql/test_repositories_unit.py`
- Test: `tests/infrastructure/operational/postgresql/test_uow_unit.py`

**Interfaces:**
- Consumes: all explicit mappers and stable persistence errors.
- Produces: uniform sanitized boundaries and static guards against leakage, auto-commit, and migration.

- [ ] **Step 1: Write security RED tests**

```python
def test_mapper_failure_is_sanitized_without_sql_dsn_or_credentials() -> None:
    repository = repository_returning_malformed_row(
        driver_text="postgresql://user:secret@host/db SELECT password",
    )
    with pytest.raises(OperationalPersistenceError) as captured:
        repository.get(KEY)
    assert str(captured.value) == "capability record mapping failed"
```

Add parametrized coverage for each persisted domain type: UUID, enum, tuple, aware datetime, revision, and fully materialized return. Assert raw mapper/driver errors and sensitive text never escape. Add a cross-repository table-driven guard covering every Task 12 append-only method — capability assessment; qualification results and assessment; readiness report and checks; READY decision; operational audit — and require the same new/identical/divergent/no-mutation outcomes. Static tests forbid repository `commit`, `create_all`, Alembic commands, `SecretResolver`, bootstrap repositories, and public ORM/session return annotations.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py tests\infrastructure\operational\postgresql\test_uow_unit.py -k "sanitized or mapper or migration or secret or leakage" -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-security-red
```

- [ ] **Step 3: Complete the sanitized boundary**

```python
def _map_from_row(message: str, mapper: Callable[[RowT], DomainT], row: RowT) -> DomainT:
    try:
        return mapper(row)
    except OperationalPersistenceError:
        raise
    except Exception:
        raise OperationalPersistenceError(message) from None
```

Use stable operation-specific messages, preserve typed persistence errors, and never log the caught value.

- [ ] **Step 4: Run GREEN and infrastructure regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py tests\infrastructure\operational\postgresql\test_uow_unit.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-security-green
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_mappers.py tests\infrastructure\operational\postgresql\test_database.py tests\infrastructure\operational\postgresql\test_schema.py tests\infrastructure\operational\postgresql\test_migration_metadata.py tests\infrastructure\operational\test_secrets.py tests\operational\test_ports.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-security-regression
git diff --check
```

- [ ] **Step 5: Review and commit**

```powershell
git add src/orchestrator/infrastructure/operational/postgresql/repositories.py src/orchestrator/infrastructure/operational/postgresql/uow.py tests/infrastructure/operational/postgresql/test_repositories_unit.py tests/infrastructure/operational/postgresql/test_uow_unit.py
git diff --cached --check
git commit -m "fix: sanitize operational persistence boundaries"
```

## Deferred to Task 13

Task 12 must not create `test_concurrency_unit.py` or `test_append_only_unit.py`. Its deterministic public contract is already complete before Task 13 begins. Task 13 adds only adversarial and concurrent proof:

- two writers contending on capability and transition `expected_revision` updates;
- real affected-row CAS contention and concurrent revision progression;
- uniqueness races and PostgreSQL constraint-failure classification;
- concurrent identical and divergent retries for append-only row families;
- timing-sensitive interleavings, lock scheduling, and isolation behavior;
- no-mutation verification under races for assessments, results, reports, checks, decisions, and audit.

Task 13 must not redefine zero-row `OptimisticConcurrencyError`, exact `revision + 1`, canonical equality, idempotent identical retry, divergent same-ID `AppendOnlyConflictError`, or unchanged-row behavior. Those semantics, along with claims, deterministic reads, mapping, and transaction ownership, are implemented and proven with session doubles in Task 12. Real PostgreSQL scheduling and locking remain in the `postgres_integration` gate.

## Task 8: Final Task 12 Verification

**Files:**
- Verify: the four Task 12 implementation/test files.
- Verify: the frozen approved Task 12 history and its prerequisite changes.
- Verify unchanged after their approved commits: ports, mappers, models, database/schema, migrations, spec, and master plan.

**Interfaces:**
- Consumes: completed Task 12 commits.
- Produces: fresh evidence and a clean checkpoint; no code changes.

- [ ] **Step 1: Verify the three closed provenance and scope gates**

The former assumption that `git diff --name-only 806fc41..HEAD` contains only
four paths is obsolete. Approved planning, contractual, schema, and Internal
Task 1-2 work was committed after `806fc41`. Do not rewrite that history.

### Gate A — approved historical provenance

The range `806fc41..bb142c6` is the frozen approved pre-Internal-Task-3 Task 12
history. Its ordered full-hash manifest is exactly:

| Order | Commit | Classification |
| --- | --- | --- |
| 1 | `8e8a971752c593231c60a3a41ec65b3a4e250727 docs: plan task 12 postgresql repositories and uow` | PLAN/DOCUMENTATION |
| 2 | `b359b6a07c4cbce775d10268beb26c17726e60ea docs: clarify task 12 and task 13 persistence boundary` | PLAN/DOCUMENTATION |
| 3 | `93b95264edad019775483f9606a11c917ec0fe67 feat: add operational capability repository` | INTERNAL TASK 1 IMPLEMENTATION/CORRECTION |
| 4 | `b6ef9b4658a6a8b5b0a66c061aa0a60f51c0a0e5 fix: pass qualification profile version into claims` | CONTRACT/ARCHITECTURAL PREREQUISITE |
| 5 | `8113f1decb233a38e102d9884304153b25d6110e feat: persist qualification claims` | INTERNAL TASK 2 IMPLEMENTATION/CORRECTION |
| 6 | `1cef1ca8a96a8a72dd016ba3e7cfcd47b9cab024 fix: serialize qualification claims by capability` | INTERNAL TASK 2 IMPLEMENTATION/CORRECTION |
| 7 | `6da8f5b0e150accc0cbee08e19d17929c4a16b1f fix: pass operational profile into readiness claims` | CONTRACT/ARCHITECTURAL PREREQUISITE |
| 8 | `bb142c64fdaae1312a650640c91e705a2e3ff5b4 feat: add readiness claim serialization key` | SCHEMA PREREQUISITE |

Run and compare the complete ordered output to this manifest. No unknown,
missing, reordered, or rewritten commit is allowed.

```powershell
git log --reverse --format="%H %s" 806fc41..bb142c6
```

### Gate B — strict implementation paths

The frozen post-prerequisite implementation range is
`bb142c6..4ba2f062b0446d684610138efa421394f0f72b9f`. Compare paths as a set;
output ordering is irrelevant. The set must equal exactly:

```text
src/orchestrator/infrastructure/operational/postgresql/repositories.py
src/orchestrator/infrastructure/operational/postgresql/uow.py
tests/infrastructure/operational/postgresql/test_repositories_unit.py
tests/infrastructure/operational/postgresql/test_uow_unit.py
```

```powershell
git diff --name-only bb142c6..4ba2f062b0446d684610138efa421394f0f72b9f
```

No additional path is allowed and no expected path may be absent. Confirm the
focused tests include revision-conditioned zero-row/success behavior and the
append-only new/identical/divergent/no-mutation matrix for every method owned
by Task 12.

### Gate C — Task 8 documentation correction

The range `4ba2f062b0446d684610138efa421394f0f72b9f..HEAD` must contain exactly
one commit:

```text
docs: align task 12 final verification baselines
```

and exactly one changed path:

```text
docs/superpowers/plans/2026-09-20-orchestrator-v0.1-c-task-12-postgresql-repositories-uow.md
```

```powershell
git log --reverse --format="%H %s" 4ba2f062b0446d684610138efa421394f0f72b9f..HEAD
git diff --name-only 4ba2f062b0446d684610138efa421394f0f72b9f..HEAD
```

Task 8 may proceed only when Gates A, B, and C all pass. Neither gate replaces
another. Stop on any unknown, missing, reordered, rewritten, additional, or
absent entry.

Finally confirm the checkpoint is clean:

```powershell
git status --porcelain --untracked-files=all
git diff --check
```

- [ ] **Step 2: Run focused Task 12 tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py tests\infrastructure\operational\postgresql\test_uow_unit.py -q -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-final-focused
```

- [ ] **Step 3: Run affected Task 10/11, ports, migration, and security regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql tests\infrastructure\operational\test_secrets.py tests\operational\test_ports.py -q -m "not postgres_integration" -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-final-infrastructure
```

- [ ] **Step 4: Run the complete non-PostgreSQL suite**

```powershell
.\.venv\Scripts\python.exe -m pytest -q -m "not postgres_integration" -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-final-full
```

Record the actual count; do not infer it from the previous baseline.

- [ ] **Step 5: Re-run static safety checks**

```powershell
rg -n "command\.upgrade|metadata\.create_all|SecretResolver|WorkerRegistry|datetime\.now|utcnow|CURRENT_TIMESTAMP" src\orchestrator\infrastructure\operational\postgresql\repositories.py src\orchestrator\infrastructure\operational\postgresql\uow.py
rg -n "commit\(" src\orchestrator\infrastructure\operational\postgresql\repositories.py
git diff --check
git status --porcelain --untracked-files=all
```

Expected searches return no forbidden repository/UoW matches and no repository commit calls.

- [ ] **Step 6: Review the Task 12/13 boundary and history**

Confirm Task 12 owns and passes the complete deterministic revision, append-only, claim, and UoW contract. Confirm Task 13 is limited to two-writer contention, uniqueness races, concurrent identical/divergent retries, timing/interleavings, and real PostgreSQL concurrency. Confirm no Task 13 test files, renewal/reconciliation API, standalone evidence API, hidden report context, migration/schema creation, secrets, DSNs, audit-taxonomy changes, SQLite, merge, amend, push, or PR. Confirm `main` remains `031f93b` and V0.1-B remains `70ab5e4`. Stop after reporting; do not create a verification-only commit when the tree is clean.

Task 8 is verification-only after the documentation correction commit. It
must not modify production code, tests, schema or migrations, public ports,
or history; create a verification commit; or start Task 13. The session-double
and non-PostgreSQL suites do not prove real PostgreSQL concurrency. That proof
remains exclusively in the Task 13 `postgres_integration` gate.
