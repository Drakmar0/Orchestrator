# Orchestrator V0.1-C Task 12 PostgreSQL Repositories and UoW Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the five PostgreSQL operational repository adapters and one SQLAlchemy operational unit of work behind the committed V0.1-C ports, without exposing infrastructure types, secrets, migration behavior, or Task 13 semantics.

**Architecture:** Every repository receives the single SQLAlchemy `Session` owned by `SqlAlchemyOperationalUnitOfWork` and maps only through the explicit Task 9 mappers. Task 12 establishes repository wiring, claim and lease behavior, explicit readiness associations, deterministic reads, sanitized infrastructure boundaries, and transaction ownership with session doubles. Task 13 retains exhaustive compare-and-swap and canonical append-only retry behavior; real PostgreSQL concurrency proof remains an integration gate.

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

1. **Claim boundary and hidden time:** Task 2 test `test_qualification_claim_uses_incoming_started_at_at_both_lease_boundaries` proves `>` rejects, `<=` replaces, and no clock is consulted.
2. **Readiness association ambiguity:** Task 3 test `test_readiness_report_owns_evidence_and_checks_require_explicit_report_id` proves relationships never depend on call order or repository-local state.
3. **Persisted-data corruption and sensitive errors:** Task 7 test `test_mapper_failure_is_sanitized_without_sql_dsn_or_credentials` proves malformed rows cannot leak infrastructure material.
4. **Partial transaction after commit failure:** Task 6 test `test_commit_failure_rolls_back_closes_and_raises_sanitized_error` proves rollback and close after a failed shared transaction.
5. **Audit determinism under tied timestamps:** Task 5 test `test_audit_query_combines_filters_and_orders_ties_by_audit_id` proves AND filters and `occurred_at ASC, audit_id ASC`.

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

Session doubles verify mapper selection, predicates, ordering, requested row locks, claim decisions, explicit report association, one shared session, transaction calls, sanitization, and absence of forbidden behavior. They do not prove PostgreSQL lock scheduling, isolation, uniqueness races, affected-row concurrency, or driver-specific exceptions.

Task 12 adds no Docker, PostgreSQL fixture, SQLite, or integration harness. Real PostgreSQL tests remain `postgres_integration` and later prove competing claims, `FOR UPDATE`, revision-conditioned affected rows, duplicate races, and transaction durability.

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

Also pin composite-key predicates, `get -> None`, stable missing-record error, explicit mapper calls, `session.add` for new records/assessments, no commit, domain return types, and successful `put` statement shape with expected-revision predicate and exact `revision + 1`. Stale-row behavior remains Task 13.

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

`require_for_update` adds `with_for_update()`. `list_current` orders `capability_id ASC, provider_reference ASC`. Helpers translate unexpected SQLAlchemy/driver or mapping failures to stable messages with `from None`, while preserving typed persistence errors. Repositories never commit.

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
- Consumes: qualification/probe contracts, rows, mappers, `CapabilityKey`.
- Produces: `SqlQualificationRepository.claim`, `require_owned_live_run_for_update`, `add_results`, `add_assessment`, `complete`.

- [ ] **Step 1: Write qualification RED tests**

```python
def test_qualification_claim_uses_incoming_started_at_at_both_lease_boundaries() -> None:
    with pytest.raises(ClaimUnavailableError):
        repository_with_expiry(STARTED_AT + SECOND).claim(
            KEY, NEW_RUN_ID, STARTED_AT, LEASE_EXPIRES_AT,
        )
    repository = repository_with_expiry(STARTED_AT)
    claimed = repository.claim(KEY, NEW_RUN_ID, STARTED_AT, LEASE_EXPIRES_AT)
    assert repository.superseded_status is QualificationRunStatus.ABANDONED
    assert claimed.qualification_run_id == NEW_RUN_ID


def test_owned_live_run_locks_and_rejects_expiry_equality() -> None:
    repository = repository_with_claim(lease_expires_at=NOW)
    with pytest.raises(ClaimUnavailableError):
        repository.require_owned_live_run_for_update(RUN_ID, NOW)
    assert repository.session.last_statement._for_update_arg is not None
```

Also test no hidden clock, missing/wrong/terminal claim, live ownership, exact creation values, `revision=1`, replacement under one session, tuple results, assessment mapper, completion, no expected-revision parameter, no renew method, and no auto-commit.

- [ ] **Step 2: Run RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\infrastructure\operational\postgresql\test_repositories_unit.py -k qualification -v -p no:cacheprovider --basetemp=.pytest_cache\temp\task12-qualification-red
```

- [ ] **Step 3: Implement claim operations**

```python
existing = self._session.scalar(_active_qualification_for_key(key).with_for_update())
if existing is not None and existing.lease_expires_at > started_at:
    raise ClaimUnavailableError("qualification claim unavailable")
if existing is not None:
    _mark_qualification_abandoned(existing, completed_at=started_at)
self._session.add(QualificationRunMapper.to_row(new_claim))
```

Only incoming `started_at` decides acquisition liveness. The later ownership method uses explicit `now`. `complete` updates the already locked/validated run in the caller transaction and never renews, reacquires, or commits.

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

Also test claim `>`/`<=` boundaries, pair predicates, no hidden clock, locked ownership at equality, missing/replaced/terminal rejection, `get` loading checks by `check_id ASC`, `exists`, full materialization after close, no `add_evidence`, explicit child association, complete linking report ID, and no auto-commit.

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

Do not insert checks from `add_report`; evidence stays on the report row. `get` loads and maps report plus checks before returning. Claim behavior mirrors qualification.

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

- [ ] **Step 1: Write RED tests** for decision/transition insert/get, missing `require`, pending filters, `created_at ASC, transition_id ASC`, mapper materialization, no auto-commit, and successful transition update statement with expected revision and exact increment.

```python
def test_pending_transitions_are_deterministically_ordered() -> None:
    repository = SqlReadyGateRepository(session_with_scalars(ROW_B, ROW_A))
    assert repository.list_pending(SYSTEM_ID, WORKER_ID) == (TRANSITION_A, TRANSITION_B)
```

Duplicate decisions, stale revisions, and divergent retries remain Task 13.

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

Use explicit mapper-based reads/inserts and a revision-conditioned successful update. Do not add gate policy, runtime transitions, events, or retries.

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

Also test empty tuple, omitted `None` filters, append uses `session.add` without commit/update/delete, get or `None`, closed enums, and fully materialized domain objects. Canonical duplicate behavior remains Task 13.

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

Add parametrized coverage for each persisted domain type: UUID, enum, tuple, aware datetime, revision, and fully materialized return. Assert raw mapper/driver errors and sensitive text never escape. Static tests forbid repository `commit`, `create_all`, Alembic commands, `SecretResolver`, bootstrap repositories, and public ORM/session return annotations.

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

Task 12 must not create `test_concurrency_unit.py` or `test_append_only_unit.py`, and must not claim these are fully proven:

- zero-row stale handling for capability and transition `expected_revision` updates;
- affected-row CAS under competing writers and exact concurrent revision progression;
- identical canonical append-only retries as no-op;
- divergent same-ID append-only retries as `AppendOnlyConflictError`;
- uniqueness-race classification after PostgreSQL constraint failures;
- no-mutation proof for every append-only row family;
- concurrency matrices for assessments, results, reports, checks, decisions, transitions, and audit.

Task 12 establishes statement shape, mapper use, successful-path behavior, claims, deterministic reads, and transaction ownership. Task 13 owns dedicated adversarial tests and corrections. Real PostgreSQL scheduling/locking proof remains in the `postgres_integration` gate.

## Task 8: Final Task 12 Verification

**Files:**
- Verify: the four Task 12 implementation/test files.
- Verify unchanged: ports, mappers, models, database/schema, migrations, spec, and master plan.

**Interfaces:**
- Consumes: completed Task 12 commits.
- Produces: fresh evidence and a clean checkpoint; no code changes.

- [ ] **Step 1: Verify exact scope**

```powershell
git status --porcelain --untracked-files=all
git diff --check
git diff --name-only 806fc41..HEAD
```

Expected implementation paths are exactly `repositories.py`, `uow.py`, `test_repositories_unit.py`, and `test_uow_unit.py`. Stop if a spec, plan, port, mapper, model, migration, configuration, Task 13 test, or unrelated file appears.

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

- [ ] **Step 6: Review the Task 13 boundary and history**

Confirm no Task 13 test files, renewal/reconciliation API, standalone evidence API, hidden report context, migration/schema creation, secrets, DSNs, audit-taxonomy changes, SQLite, merge, amend, push, or PR. Confirm `main` remains `031f93b` and V0.1-B remains `70ab5e4`. Stop after reporting; do not create a verification-only commit when the tree is clean.
