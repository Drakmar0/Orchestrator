"""Decision-table tests for Task 20: deterministic qualification policy.

The production module ``orchestrator.operational.qualification_policy`` does
not exist during the RED phase, so it is resolved lazily inside test
execution. Every test fails with ModuleNotFoundError until GREEN implements
the policy.

The policy is pure: it reads no clock, no environment, no filesystem, no
database and no subprocess, and it depends only on the declarative profile,
the canonical probe results and the current capability record.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
import textwrap
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import pytest

from orchestrator.contracts.security import ProvenanceEntry
from orchestrator.operational.contracts.capabilities import (
    CapabilityFailureCode,
    CapabilityRecord,
    CapabilityRecordStatus,
)
from orchestrator.operational.contracts.common import EvidenceEntry
from orchestrator.operational.contracts.qualification import (
    OptionalFailureEffect,
    ProbeFailureCode,
    ProbeOutcome,
    ProbeResult,
    QualificationProfile,
)
from orchestrator.operational.profiles import create_initial_profile_catalog

POLICY_MODULE = "orchestrator.operational.qualification_policy"

OBSERVED_AT = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)
STARTED_AT = OBSERVED_AT
COMPLETED_AT = datetime(2026, 9, 15, 12, 0, 5, tzinfo=timezone.utc)

WORKER_ID = UUID("00000000-0000-0000-0000-000000000201")
OTHER_WORKER_ID = UUID("00000000-0000-0000-0000-000000000202")

PYTHON_PROVIDER = "C:/Python314/python.exe"
NPM_PROVIDER = "C:/Program Files/nodejs/npm.CMD"
VSCODE_PROVIDER = "C:/Program Files/Microsoft VS Code/bin/code.CMD"

PROBE_FINGERPRINT = "provider-fingerprint-1"
WORKER_FINGERPRINT = "worker-fingerprint-1"

SECRET_PROSE = "s3cr3t-dsn-user:password@example.invalid"

DECISION_FIELDS = ("status", "failure_code", "ttl_seconds")

NON_PASS_CASES: tuple[tuple[ProbeOutcome, ProbeFailureCode], ...] = (
    (ProbeOutcome.FAIL, ProbeFailureCode.VERSION_UNAVAILABLE),
    (ProbeOutcome.FAIL, ProbeFailureCode.PERMISSION_DENIED),
    (ProbeOutcome.FAIL, ProbeFailureCode.DEPENDENCY_MISSING),
    (ProbeOutcome.FAIL, ProbeFailureCode.INVALID_OUTPUT),
    (ProbeOutcome.FAIL, ProbeFailureCode.OUTPUT_LIMIT_EXCEEDED),
    (ProbeOutcome.FAIL, ProbeFailureCode.RESOURCE_INSUFFICIENT),
    (ProbeOutcome.FAIL, ProbeFailureCode.TIMEOUT),
    (ProbeOutcome.UNSUPPORTED, ProbeFailureCode.VERSION_UNAVAILABLE),
    (ProbeOutcome.UNSUPPORTED, ProbeFailureCode.UNSUPPORTED_PLATFORM),
    (ProbeOutcome.TIMEOUT, ProbeFailureCode.TIMEOUT),
    (ProbeOutcome.ERROR, ProbeFailureCode.PROBE_EXECUTION_FAILED),
    (ProbeOutcome.ERROR, ProbeFailureCode.DEPENDENCY_MISSING),
)

FORBIDDEN_ERROR_MESSAGES = (
    "qualification result references an unknown probe",
    "qualification result is missing a required probe",
    "qualification result is missing a requested optional probe",
    "qualification result is duplicated for a probe",
    "qualification result belongs to another capability",
    "qualification result belongs to another worker",
    "qualification result belongs to another provider reference",
    "qualification profile does not match the current capability record",
)

FORBIDDEN_IMPORT_ROOTS = frozenset(
    {
        "asyncio",
        "builtins",
        "datetime",
        "http",
        "importlib",
        "logging",
        "multiprocessing",
        "os",
        "pathlib",
        "random",
        "secrets",
        "shutil",
        "socket",
        "sqlalchemy",
        "ssl",
        "subprocess",
        "sys",
        "tempfile",
        "time",
        "urllib",
        "uuid",
    },
)

FORBIDDEN_ATTRIBUTE_NAMES = frozenset(
    {
        "connect",
        "eval",
        "exec",
        "getenv",
        "input",
        "now",
        "open",
        "print",
        "run",
        "sleep",
        "urlopen",
        "utcnow",
    },
)


def _module() -> Any:
    """Resolve the production module lazily so RED fails during execution."""
    return importlib.import_module(POLICY_MODULE)


def _error_type() -> type:
    return _module().QualificationPolicyError


def _catalog_profile(capability_id: str) -> QualificationProfile:
    catalog = create_initial_profile_catalog()
    return catalog.qualification(capability_id, "1")


def python_profile() -> QualificationProfile:
    return _catalog_profile("runtime.python")


def npm_profile() -> QualificationProfile:
    return _catalog_profile("runtime.npm")


def vscode_profile() -> QualificationProfile:
    return _catalog_profile("editor.vscode")


def _result_id(index: int) -> UUID:
    return UUID(f"00000000-0000-0000-0000-00000000{index:04d}")


def _evidence(
    *,
    probe_id: str,
    normalized_value: Any,
    diagnostic: str | None,
) -> EvidenceEntry:
    return EvidenceEntry(
        source="orchestrator.safe_probe_runner",
        key=probe_id,
        normalized_value=normalized_value,
        output_digest=None,
        diagnostic_excerpt=diagnostic,
        observed_at=COMPLETED_AT,
        provenance=(
            ProvenanceEntry(
                key="source",
                value="orchestrator.safe_probe_runner",
            ),
        ),
    )


def _result(
    probe_id: str,
    *,
    index: int = 1,
    capability_id: str | None = None,
    worker_id: UUID = WORKER_ID,
    provider_reference: str = PYTHON_PROVIDER,
    outcome: ProbeOutcome = ProbeOutcome.PASS,
    failure_code: ProbeFailureCode | None = None,
    normalized_value: Any = "probe-ok",
    diagnostic: str | None = None,
) -> ProbeResult:
    return ProbeResult(
        probe_result_id=_result_id(index),
        probe_id=probe_id,
        capability_id=(
            capability_id if capability_id is not None else "runtime.python"
        ),
        worker_id=worker_id,
        provider_reference=provider_reference,
        started_at=STARTED_AT,
        completed_at=COMPLETED_AT,
        outcome=outcome,
        normalized_value=normalized_value,
        failure_code=failure_code,
        evidence=(
            _evidence(
                probe_id=probe_id,
                normalized_value=normalized_value,
                diagnostic=diagnostic,
            ),
        ),
    )


def _passing(
    probe_id: str,
    *,
    index: int = 1,
    capability_id: str | None = None,
    provider_reference: str = PYTHON_PROVIDER,
) -> ProbeResult:
    return _result(
        probe_id,
        index=index,
        capability_id=capability_id,
        provider_reference=provider_reference,
    )


def _presence(index: int = 1, provider_reference: str = PYTHON_PROVIDER):
    return _result(
        "runtime.python.presence",
        index=index,
        provider_reference=provider_reference,
    )


def _version(index: int = 2, provider_reference: str = PYTHON_PROVIDER):
    return _result(
        "runtime.python.version",
        index=index,
        provider_reference=provider_reference,
    )


def _smoke(index: int = 3, provider_reference: str = PYTHON_PROVIDER):
    return _result(
        "runtime.python.runtime_smoke",
        index=index,
        provider_reference=provider_reference,
    )


def _python_record(
    **overrides: Any,
) -> CapabilityRecord:
    fields: dict[str, Any] = {
        "capability_id": "runtime.python",
        "worker_id": WORKER_ID,
        "status": CapabilityRecordStatus.OBSERVED,
        "provider_reference": PYTHON_PROVIDER,
        "provider_fingerprint": PROBE_FINGERPRINT,
        "observed_at": OBSERVED_AT,
        "qualified_at": None,
        "valid_until": None,
        "qualification_profile_version": None,
        "dependency_fingerprint": None,
        "worker_fingerprint": WORKER_FINGERPRINT,
        "evidence": (),
        "failure_code": None,
        "revision": 1,
        "provenance": (),
    }
    fields.update(overrides)
    return CapabilityRecord(**fields)


def _revoked_record() -> CapabilityRecord:
    return _python_record(
        status=CapabilityRecordStatus.REVOKED,
        failure_code=CapabilityFailureCode.ELIGIBILITY_REVOKED,
    )


def _policy() -> Any:
    return _module().DeterministicQualificationPolicy()


def _evaluate(profile: Any, results: Any, current: Any) -> Any:
    return _policy().evaluate(profile, results, current)


def _optional_profile(
    effect: OptionalFailureEffect,
    *,
    capability_id: str = "runtime.python",
) -> QualificationProfile:
    return QualificationProfile(
        capability_id=capability_id,
        profile_version="2",
        required_probe_ids=(
            "runtime.python.presence",
            "runtime.python.version",
        ),
        optional_probe_ids=("runtime.python.optional_probe",),
        ttl_seconds=4242,
        dependency_requirements=(),
        operational_thresholds=(),
        provider_constraints=(),
        optional_failure_effect=effect,
    )


def _optional_failure(
    effect: OptionalFailureEffect,
    *,
    outcome: ProbeOutcome = ProbeOutcome.FAIL,
    failure_code: ProbeFailureCode = ProbeFailureCode.INVALID_OUTPUT,
) -> Any:
    profile = _optional_profile(effect)
    results = (
        _presence(),
        _version(),
        _result(
            "runtime.python.optional_probe",
            index=9,
            outcome=outcome,
            failure_code=failure_code,
            normalized_value=None,
            diagnostic="sanitized diagnostic",
        ),
    )
    return _evaluate(profile, results, _python_record())


# --- required outcome table ------------------------------------------------


def test_all_required_pass_qualifies() -> None:
    decision = _evaluate(
        python_profile(),
        (_presence(), _version(), _smoke()),
        _python_record(),
    )
    assert decision.status is CapabilityRecordStatus.QUALIFIED
    assert decision.failure_code is None
    assert decision.ttl_seconds == 86400


def test_required_presence_executable_not_found_is_unavailable() -> None:
    results = (
        _result(
            "runtime.python.presence",
            outcome=ProbeOutcome.FAIL,
            failure_code=ProbeFailureCode.EXECUTABLE_NOT_FOUND,
            normalized_value=None,
        ),
        _version(),
        _smoke(),
    )
    decision = _evaluate(python_profile(), results, _python_record())
    assert decision.status is CapabilityRecordStatus.UNAVAILABLE
    assert decision.failure_code is not None
    assert decision.failure_code is not (
        CapabilityFailureCode.ELIGIBILITY_REVOKED
    )
    assert decision.ttl_seconds is None


@pytest.mark.parametrize(
    ("outcome", "failure_code"),
    NON_PASS_CASES,
    ids=[f"{o.value}-{c.value}" for o, c in NON_PASS_CASES],
)
def test_other_required_non_pass_is_degraded(
    outcome: ProbeOutcome,
    failure_code: ProbeFailureCode,
) -> None:
    results = (
        _presence(),
        _result(
            "runtime.python.version",
            outcome=outcome,
            failure_code=failure_code,
            normalized_value=None,
            diagnostic="sanitized diagnostic",
        ),
        _smoke(),
    )
    decision = _evaluate(python_profile(), results, _python_record())
    assert decision.status is CapabilityRecordStatus.DEGRADED
    assert decision.ttl_seconds is None


def test_missing_executable_outranks_other_required_failures() -> None:
    results = (
        _result(
            "runtime.python.presence",
            outcome=ProbeOutcome.FAIL,
            failure_code=ProbeFailureCode.EXECUTABLE_NOT_FOUND,
            normalized_value=None,
        ),
        _result(
            "runtime.python.version",
            outcome=ProbeOutcome.ERROR,
            failure_code=ProbeFailureCode.PROBE_EXECUTION_FAILED,
            normalized_value=None,
        ),
        _smoke(),
    )
    decision = _evaluate(python_profile(), results, _python_record())
    assert decision.status is CapabilityRecordStatus.UNAVAILABLE


def test_capability_failure_uses_existing_taxonomy() -> None:
    degraded = _evaluate(
        python_profile(),
        (
            _presence(),
            _result(
                "runtime.python.version",
                outcome=ProbeOutcome.TIMEOUT,
                failure_code=ProbeFailureCode.TIMEOUT,
                normalized_value=None,
            ),
            _smoke(),
        ),
        _python_record(),
    )
    assert degraded.failure_code in set(CapabilityFailureCode)
    probe_codes = set(ProbeFailureCode)
    assert degraded.failure_code not in probe_codes
    assert degraded.failure_code is (
        CapabilityFailureCode.QUALIFICATION_DEGRADED
    )


# --- optional failure effect ----------------------------------------------


def test_optional_degrade_effect_degrades() -> None:
    decision = _optional_failure(OptionalFailureEffect.DEGRADE)
    assert decision.status is CapabilityRecordStatus.DEGRADED
    assert decision.ttl_seconds is None


def test_optional_ignore_effect_preserves_qualified() -> None:
    decision = _optional_failure(OptionalFailureEffect.IGNORE)
    assert decision.status is CapabilityRecordStatus.QUALIFIED
    assert decision.failure_code is None
    assert decision.ttl_seconds == 4242


def test_initial_catalog_optional_policy_is_degrade() -> None:
    catalog = create_initial_profile_catalog()
    for profile in catalog.qualification_profiles:
        assert profile.optional_failure_effect is OptionalFailureEffect.DEGRADE


def test_optional_failure_ignores_capability_taxonomy_leak() -> None:
    decision = _optional_failure(
        OptionalFailureEffect.IGNORE,
        outcome=ProbeOutcome.UNSUPPORTED,
        failure_code=ProbeFailureCode.VERSION_UNAVAILABLE,
    )
    assert decision.status is CapabilityRecordStatus.QUALIFIED


# --- fail-closed result validation ----------------------------------------


def test_missing_required_result_raises() -> None:
    with pytest.raises(_error_type()) as excinfo:
        _evaluate(
            python_profile(),
            (_presence(), _version()),
            _python_record(),
        )
    assert str(excinfo.value) == (
        "qualification result is missing a required probe"
    )


def test_missing_requested_optional_result_raises() -> None:
    with pytest.raises(_error_type()) as excinfo:
        _evaluate(
            _optional_profile(OptionalFailureEffect.IGNORE),
            (_presence(), _version()),
            _python_record(),
        )
    assert str(excinfo.value) == (
        "qualification result is missing a requested optional probe"
    )


def test_empty_result_tuple_raises() -> None:
    with pytest.raises(_error_type()) as excinfo:
        _evaluate(python_profile(), (), _python_record())
    assert str(excinfo.value) == (
        "qualification result is missing a required probe"
    )


def test_duplicate_result_raises() -> None:
    results = (
        _presence(index=1),
        _presence(index=2),
        _version(),
        _smoke(),
    )
    with pytest.raises(_error_type()) as excinfo:
        _evaluate(python_profile(), results, _python_record())
    assert str(excinfo.value) == (
        "qualification result is duplicated for a probe"
    )


def test_unknown_probe_id_raises() -> None:
    results = (
        _presence(),
        _version(),
        _smoke(),
        _result("runtime.python.unregistered_probe", index=7),
    )
    with pytest.raises(_error_type()) as excinfo:
        _evaluate(python_profile(), results, _python_record())
    assert str(excinfo.value) == (
        "qualification result references an unknown probe"
    )


def test_foreign_capability_raises() -> None:
    results = (
        _presence(),
        _result("runtime.python.version", index=2, capability_id="vcs.git"),
        _smoke(),
    )
    with pytest.raises(_error_type()) as excinfo:
        _evaluate(python_profile(), results, _python_record())
    assert str(excinfo.value) == (
        "qualification result belongs to another capability"
    )


def test_foreign_worker_raises() -> None:
    results = (
        _presence(),
        _result("runtime.python.version", index=2, worker_id=OTHER_WORKER_ID),
        _smoke(),
    )
    with pytest.raises(_error_type()) as excinfo:
        _evaluate(python_profile(), results, _python_record())
    assert str(excinfo.value) == (
        "qualification result belongs to another worker"
    )


def test_foreign_provider_reference_raises() -> None:
    results = (
        _presence(),
        _version(provider_reference="C:/Python312/python.exe"),
        _smoke(),
    )
    with pytest.raises(_error_type()) as excinfo:
        _evaluate(python_profile(), results, _python_record())
    assert str(excinfo.value) == (
        "qualification result belongs to another provider reference"
    )


def test_profile_for_other_capability_raises() -> None:
    with pytest.raises(_error_type()) as excinfo:
        _evaluate(
            python_profile(),
            (_presence(), _version(), _smoke()),
            _python_record(capability_id="vcs.git"),
        )
    assert str(excinfo.value) == (
        "qualification profile does not match the current capability record"
    )


@pytest.mark.parametrize("message", FORBIDDEN_ERROR_MESSAGES)
def test_policy_errors_are_stable_and_sanitized(message: str) -> None:
    assert message in FORBIDDEN_ERROR_MESSAGES
    assert SECRET_PROSE not in message
    assert PYTHON_PROVIDER not in message
    assert "Traceback" not in message


def test_policy_error_never_echoes_probe_evidence() -> None:
    results = (
        _result(
            "runtime.python.unregistered_probe",
            index=4,
            outcome=ProbeOutcome.FAIL,
            failure_code=ProbeFailureCode.PROBE_EXECUTION_FAILED,
            normalized_value=None,
            diagnostic=SECRET_PROSE,
        ),
    )
    with pytest.raises(_error_type()) as excinfo:
        _evaluate(python_profile(), results, _python_record())
    rendered = str(excinfo.value)
    assert rendered == "qualification result references an unknown probe"
    assert SECRET_PROSE not in rendered
    assert "unregistered_probe" not in rendered


# --- ordering, purity and determinism -------------------------------------


def test_result_order_does_not_change_the_decision() -> None:
    forward = (_presence(), _version(), _smoke())
    backward = (_smoke(), _version(), _presence())
    current = _python_record()
    assert _evaluate(python_profile(), forward, current) == _evaluate(
        python_profile(),
        backward,
        current,
    )


def test_optional_result_order_does_not_change_the_decision() -> None:
    profile = _optional_profile(OptionalFailureEffect.IGNORE)
    current = _python_record()
    optional = _result(
        "runtime.python.optional_probe",
        index=9,
        outcome=ProbeOutcome.FAIL,
        failure_code=ProbeFailureCode.INVALID_OUTPUT,
        normalized_value=None,
    )
    assert _evaluate(
        profile,
        (_presence(), _version(), optional),
        current,
    ) == _evaluate(
        profile,
        (optional, _presence(), _version()),
        current,
    )


def test_results_are_not_mutated() -> None:
    profile = python_profile()
    current = _python_record()
    results = (_presence(), _version(), _smoke())
    before = tuple(result.model_dump() for result in results)
    profile_before = profile.model_dump()
    record_before = current.model_dump()
    _evaluate(profile, results, current)
    assert tuple(result.model_dump() for result in results) == before
    assert profile.model_dump() == profile_before
    assert current.model_dump() == record_before


def test_decision_is_frozen_and_slotted() -> None:
    decision = _evaluate(
        python_profile(),
        (_presence(), _version(), _smoke()),
        _python_record(),
    )
    with pytest.raises(Exception):
        decision.status = CapabilityRecordStatus.REVOKED  # type: ignore[misc]
    assert not hasattr(decision, "__dict__")
    assert tuple(f.name for f in dataclasses.fields(decision)) == (
        DECISION_FIELDS
    )


def test_decision_does_not_carry_timestamps_or_identifiers() -> None:
    decision = _evaluate(
        python_profile(),
        (_presence(), _version(), _smoke()),
        _python_record(),
    )
    for name in DECISION_FIELDS:
        value = getattr(decision, name)
        assert not isinstance(value, datetime)
        assert not isinstance(value, UUID)
        assert not name.endswith("_id")
        assert not name.endswith("_at")


def test_identical_inputs_produce_equal_decisions() -> None:
    profile = python_profile()
    current = _python_record()
    first = _evaluate(
        profile,
        (_presence(), _version(), _smoke()),
        current,
    )
    second = _evaluate(
        profile,
        (_presence(), _version(), _smoke()),
        current,
    )
    assert first == second
    assert first is not second
    assert hash(first) == hash(second)


def test_revoked_short_circuits_without_using_results() -> None:
    decision = _evaluate(python_profile(), (), _revoked_record())
    assert decision.status is CapabilityRecordStatus.REVOKED
    assert decision.failure_code is (
        CapabilityFailureCode.ELIGIBILITY_REVOKED
    )
    assert decision.ttl_seconds is None


def test_revoked_short_circuits_despite_invalid_results() -> None:
    results = (
        _result(
            "runtime.python.unregistered_probe",
            index=5,
            outcome=ProbeOutcome.FAIL,
            failure_code=ProbeFailureCode.PROBE_EXECUTION_FAILED,
            normalized_value=None,
        ),
        _result(
            "runtime.python.presence",
            index=6,
            worker_id=OTHER_WORKER_ID,
        ),
    )
    decision = _evaluate(python_profile(), results, _revoked_record())
    assert decision.status is CapabilityRecordStatus.REVOKED
    assert decision.failure_code is (
        CapabilityFailureCode.ELIGIBILITY_REVOKED
    )


def test_profile_specific_ttl_is_preserved() -> None:
    catalog = create_initial_profile_catalog()
    for capability_id in ("runtime.python", "storage.local", "runtime.npm"):
        profile = catalog.qualification(capability_id, "1")
        provider = f"provider-for-{capability_id}"
        current = _python_record(
            capability_id=capability_id,
            provider_reference=provider,
        )
        results = tuple(
            _passing(
                probe_id,
                index=index,
                capability_id=capability_id,
                provider_reference=provider,
            )
            for index, probe_id in enumerate(profile.required_probe_ids, 1)
        )
        decision = _evaluate(profile, results, current)
        assert decision.status is CapabilityRecordStatus.QUALIFIED
        assert decision.ttl_seconds == profile.ttl_seconds


def test_there_is_no_global_qualification_ttl() -> None:
    ttls = {
        profile.ttl_seconds
        for profile in create_initial_profile_catalog().qualification_profiles
    }
    assert len(ttls) > 1
    decision = _evaluate(
        python_profile(),
        (_presence(), _version(), _smoke()),
        _python_record(),
    )
    assert decision.ttl_seconds == 86400
    storage_provider = "storage-provider"
    storage = _evaluate(
        _catalog_profile("storage.local"),
        (
            _passing(
                "storage.local.resource_check",
                index=1,
                capability_id="storage.local",
                provider_reference=storage_provider,
            ),
            _passing(
                "storage.local.self_cleaning_write",
                index=2,
                capability_id="storage.local",
                provider_reference=storage_provider,
            ),
        ),
        _python_record(
            capability_id="storage.local",
            provider_reference=storage_provider,
        ),
    )
    assert storage.ttl_seconds == 300


# --- pinned npm and VS Code CMD-wrapper semantics --------------------------


def test_npm_cmd_presence_pass_and_unsupported_version_is_degraded() -> None:
    current = _python_record(
        capability_id="runtime.npm",
        provider_reference=NPM_PROVIDER,
    )
    results = (
        _passing(
            "runtime.npm.presence",
            index=1,
            capability_id="runtime.npm",
            provider_reference=NPM_PROVIDER,
        ),
        _result(
            "runtime.npm.version",
            index=2,
            capability_id="runtime.npm",
            provider_reference=NPM_PROVIDER,
            outcome=ProbeOutcome.UNSUPPORTED,
            failure_code=ProbeFailureCode.VERSION_UNAVAILABLE,
            normalized_value=None,
            diagnostic="provider wrapper version cannot be queried safely",
        ),
    )
    decision = _evaluate(npm_profile(), results, current)
    assert decision.status is CapabilityRecordStatus.DEGRADED
    assert decision.failure_code is (
        CapabilityFailureCode.QUALIFICATION_DEGRADED
    )
    assert decision.ttl_seconds is None


def test_npm_cmd_presence_pass_and_passing_version_qualifies() -> None:
    current = _python_record(
        capability_id="runtime.npm",
        provider_reference=NPM_PROVIDER,
    )
    results = (
        _passing(
            "runtime.npm.presence",
            index=1,
            capability_id="runtime.npm",
            provider_reference=NPM_PROVIDER,
        ),
        _passing(
            "runtime.npm.version",
            index=2,
            capability_id="runtime.npm",
            provider_reference=NPM_PROVIDER,
        ),
    )
    assert _evaluate(npm_profile(), results, current).status is (
        CapabilityRecordStatus.QUALIFIED
    )


def test_npm_cmd_absent_executable_is_unavailable() -> None:
    current = _python_record(
        capability_id="runtime.npm",
        provider_reference=NPM_PROVIDER,
    )
    results = (
        _result(
            "runtime.npm.presence",
            index=1,
            capability_id="runtime.npm",
            provider_reference=NPM_PROVIDER,
            outcome=ProbeOutcome.FAIL,
            failure_code=ProbeFailureCode.EXECUTABLE_NOT_FOUND,
            normalized_value=None,
        ),
        _passing(
            "runtime.npm.version",
            index=2,
            capability_id="runtime.npm",
            provider_reference=NPM_PROVIDER,
        ),
    )
    assert _evaluate(npm_profile(), results, current).status is (
        CapabilityRecordStatus.UNAVAILABLE
    )


def test_vscode_cmd_presence_pass_and_unsupported_version_degrades() -> None:
    current = _python_record(
        capability_id="editor.vscode",
        provider_reference=VSCODE_PROVIDER,
    )
    results = (
        _passing(
            "editor.vscode.presence",
            index=1,
            capability_id="editor.vscode",
            provider_reference=VSCODE_PROVIDER,
        ),
        _result(
            "editor.vscode.version",
            index=2,
            capability_id="editor.vscode",
            provider_reference=VSCODE_PROVIDER,
            outcome=ProbeOutcome.UNSUPPORTED,
            failure_code=ProbeFailureCode.VERSION_UNAVAILABLE,
            normalized_value=None,
            diagnostic="provider wrapper version cannot be queried safely",
        ),
    )
    decision = _evaluate(vscode_profile(), results, current)
    assert decision.status is CapabilityRecordStatus.DEGRADED
    assert decision.ttl_seconds is None


def test_vscode_cmd_presence_pass_and_passing_version_qualifies() -> None:
    current = _python_record(
        capability_id="editor.vscode",
        provider_reference=VSCODE_PROVIDER,
    )
    results = (
        _passing(
            "editor.vscode.presence",
            index=1,
            capability_id="editor.vscode",
            provider_reference=VSCODE_PROVIDER,
        ),
        _passing(
            "editor.vscode.version",
            index=2,
            capability_id="editor.vscode",
            provider_reference=VSCODE_PROVIDER,
        ),
    )
    assert _evaluate(vscode_profile(), results, current).status is (
        CapabilityRecordStatus.QUALIFIED
    )


# --- production purity boundary -------------------------------------------


def test_module_imports_no_clock_database_runner_or_environment() -> None:
    source = textwrap.dedent(inspect.getsource(_module()))
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                imported.add(f".{node.module or ''}")
            elif node.module:
                imported.add(node.module)
    assert imported
    for name in imported:
        root = name.split(".")[0]
        assert root not in FORBIDDEN_IMPORT_ROOTS, name
        assert not name.startswith("orchestrator.infrastructure"), name
        assert not name.startswith("sqlalchemy"), name


def test_module_defines_no_execution_surface() -> None:
    for name in dir(_module()):
        if name.startswith("__"):
            continue
        value = getattr(_module(), name)
        assert name not in FORBIDDEN_ATTRIBUTE_NAMES, name
        if not inspect.isclass(value) and not inspect.isfunction(value):
            continue
        if inspect.isclass(value) and value.__module__ != POLICY_MODULE:
            continue
        source = textwrap.dedent(inspect.getsource(value))
        for forbidden in (
            "datetime",
            "uuid",
            "subprocess",
            "sqlalchemy",
            "getenv",
            "environ",
            "urllib",
            "socket",
            "logging",
        ):
            assert forbidden not in source, f"{name}:{forbidden}"


def test_policy_is_callable_without_external_collaborators() -> None:
    policy = _module().DeterministicQualificationPolicy
    assert inspect.isclass(policy)
    parameters = inspect.signature(policy.evaluate).parameters
    assert tuple(parameters) == ("self", "profile", "results", "current")
