"""RED tests for Task 15: operational and qualification profile catalog.

The production module ``orchestrator.operational.profiles`` does not exist
during the RED phase, so it is resolved lazily inside test execution. Every
test must fail with ModuleNotFoundError until GREEN implements the catalog.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
from typing import Any

import pytest

from orchestrator.operational.contracts.capabilities import (
    OperationalCapabilityRequirement,
    OperationalProfile,
)
from orchestrator.operational.contracts.common import (
    RequirementLevel,
    ThresholdEntry,
)
from orchestrator.operational.contracts.qualification import (
    OptionalFailureEffect,
    ProbeDefinition,
    ProbeSafetyClass,
    ProbeType,
    QualificationProfile,
)

PROFILE_MODULE = "orchestrator.operational.profiles"

PUBLIC_COLLECTIONS = ("operational_profiles", "qualification_profiles", "probes")
LOOKUP_METHODS = ("operational", "qualification", "probe")
MUTATION_APIS = ("register", "add", "update", "remove", "replace", "clear")
ENGINE_DECISION_APIS = ("execute", "run", "decide", "evaluate", "qualify", "assess")

WORKER_PROFILE_ID = "worker.windows.local"
INITIAL_VERSION = "1"

REQUIRED_CAPABILITIES = (
    "runtime.python",
    "vcs.git",
    "shell.powershell",
    "storage.local",
    "os.windows",
)
OPTIONAL_CAPABILITIES = (
    "runtime.node",
    "runtime.npm",
    "editor.vscode",
    "container.docker",
)
INITIAL_CAPABILITIES = REQUIRED_CAPABILITIES + OPTIONAL_CAPABILITIES

TTL_MATRIX = (
    ("runtime.python", 86400),
    ("vcs.git", 86400),
    ("shell.powershell", 86400),
    ("storage.local", 300),
    ("os.windows", 86400),
    ("runtime.node", 3600),
    ("runtime.npm", 3600),
    ("editor.vscode", 3600),
    ("container.docker", 3600),
)

PROBE_MATRIX_BY_CAPABILITY = (
    (
        "runtime.python",
        (
            "runtime.python.presence",
            "runtime.python.version",
            "runtime.python.runtime_smoke",
        ),
    ),
    ("vcs.git", ("vcs.git.presence", "vcs.git.version")),
    (
        "shell.powershell",
        ("shell.powershell.presence", "shell.powershell.version"),
    ),
    (
        "storage.local",
        (
            "storage.local.resource_check",
            "storage.local.self_cleaning_write",
        ),
    ),
    ("os.windows", ("os.windows.local_observation",)),
    ("runtime.node", ("runtime.node.presence", "runtime.node.version")),
    ("runtime.npm", ("runtime.npm.presence", "runtime.npm.version")),
    ("editor.vscode", ("editor.vscode.presence", "editor.vscode.version")),
    (
        "container.docker",
        ("container.docker.presence", "container.docker.cli_version"),
    ),
)

DEPENDENCY_MATRIX = (
    ("runtime.python", ()),
    ("vcs.git", ()),
    ("shell.powershell", ()),
    ("storage.local", ()),
    ("os.windows", ()),
    ("runtime.node", ()),
    ("runtime.npm", ("runtime.node",)),
    ("editor.vscode", ()),
    ("container.docker", ()),
)

# Closed policy literals: the committed contract fields are plain str.
NO_WORKDIR = "NO_WORKDIR"
EPHEMERAL_TEMP = "EPHEMERAL_TEMP"
SANITIZED_MINIMAL = "SANITIZED_MINIMAL"
NOT_APPLICABLE = "NOT_APPLICABLE"
POLICY_LITERALS = (NO_WORKDIR, EPHEMERAL_TEMP, SANITIZED_MINIMAL, NOT_APPLICABLE)

STORAGE_THRESHOLD = ThresholdEntry(
    key="storage.local.minimum_free_bytes",
    value=104857600,
)


def _module() -> Any:
    """Resolve the production module lazily so RED fails during execution."""
    return importlib.import_module(PROFILE_MODULE)


def _catalog_type() -> type:
    return _module().ProfileCatalog


def _initial() -> Any:
    return _module().create_initial_profile_catalog()


P = ProbeType
S = ProbeSafetyClass

# probe_id, capability_id, probe_type, safety_class, command_id, cwd, env
PROBE_MATRIX: tuple[tuple[Any, ...], ...] = (
    ("runtime.python.presence", "runtime.python", P.PRESENCE, S.SAFE_READ_ONLY, "runtime.python.presence", NO_WORKDIR, SANITIZED_MINIMAL),
    ("runtime.python.version", "runtime.python", P.VERSION, S.SAFE_READ_ONLY, "runtime.python.version", NO_WORKDIR, SANITIZED_MINIMAL),
    ("runtime.python.runtime_smoke", "runtime.python", P.READ_ONLY_OPERATION, S.SAFE_READ_ONLY, "runtime.python.runtime_smoke", NO_WORKDIR, SANITIZED_MINIMAL),
    ("vcs.git.presence", "vcs.git", P.PRESENCE, S.SAFE_READ_ONLY, "vcs.git.presence", NO_WORKDIR, SANITIZED_MINIMAL),
    ("vcs.git.version", "vcs.git", P.VERSION, S.SAFE_READ_ONLY, "vcs.git.version", NO_WORKDIR, SANITIZED_MINIMAL),
    ("shell.powershell.presence", "shell.powershell", P.PRESENCE, S.SAFE_READ_ONLY, "shell.powershell.presence", NO_WORKDIR, SANITIZED_MINIMAL),
    ("shell.powershell.version", "shell.powershell", P.VERSION, S.SAFE_READ_ONLY, "shell.powershell.version", NO_WORKDIR, SANITIZED_MINIMAL),
    ("storage.local.resource_check", "storage.local", P.RESOURCE_CHECK, S.SAFE_READ_ONLY, None, NOT_APPLICABLE, NOT_APPLICABLE),
    ("storage.local.self_cleaning_write", "storage.local", P.EPHEMERAL_SELF_CLEANING_PROBE, S.SANDBOXED_LOCAL_MUTATION, "storage.local.self_cleaning_write", EPHEMERAL_TEMP, SANITIZED_MINIMAL),
    ("os.windows.local_observation", "os.windows", P.READ_ONLY_OPERATION, S.LOCAL_OBSERVATION, None, NOT_APPLICABLE, NOT_APPLICABLE),
    ("runtime.node.presence", "runtime.node", P.PRESENCE, S.SAFE_READ_ONLY, "runtime.node.presence", NO_WORKDIR, SANITIZED_MINIMAL),
    ("runtime.node.version", "runtime.node", P.VERSION, S.SAFE_READ_ONLY, "runtime.node.version", NO_WORKDIR, SANITIZED_MINIMAL),
    ("runtime.npm.presence", "runtime.npm", P.PRESENCE, S.SAFE_READ_ONLY, "runtime.npm.presence", NO_WORKDIR, SANITIZED_MINIMAL),
    ("runtime.npm.version", "runtime.npm", P.VERSION, S.SAFE_READ_ONLY, "runtime.npm.version", NO_WORKDIR, SANITIZED_MINIMAL),
    ("editor.vscode.presence", "editor.vscode", P.PRESENCE, S.SAFE_READ_ONLY, "editor.vscode.presence", NO_WORKDIR, SANITIZED_MINIMAL),
    ("editor.vscode.version", "editor.vscode", P.VERSION, S.SAFE_READ_ONLY, "editor.vscode.version", NO_WORKDIR, SANITIZED_MINIMAL),
    ("container.docker.presence", "container.docker", P.PRESENCE, S.SAFE_READ_ONLY, "container.docker.presence", NO_WORKDIR, SANITIZED_MINIMAL),
    ("container.docker.cli_version", "container.docker", P.VERSION, S.SAFE_READ_ONLY, "container.docker.cli_version", NO_WORKDIR, SANITIZED_MINIMAL),
)


def _probe_fixture(
    probe_id: str = "cap.one.probe",
    capability_id: str = "cap.one",
) -> ProbeDefinition:
    return ProbeDefinition(
        probe_id=probe_id,
        capability_id=capability_id,
        probe_type=ProbeType.PRESENCE,
        safety_class=ProbeSafetyClass.SAFE_READ_ONLY,
        command_id=probe_id,
        timeout_seconds=5,
        max_output_bytes=4096,
        working_directory_policy=NO_WORKDIR,
        environment_policy=SANITIZED_MINIMAL,
    )


def _qualification_fixture(
    capability_id: str = "cap.one",
    required: tuple[str, ...] = ("cap.one.probe",),
    optional: tuple[str, ...] = (),
    dependencies: tuple[str, ...] = (),
    version: str = "1",
) -> QualificationProfile:
    return QualificationProfile(
        capability_id=capability_id,
        profile_version=version,
        required_probe_ids=required,
        optional_probe_ids=optional,
        ttl_seconds=300,
        dependency_requirements=dependencies,
        operational_thresholds=(),
        provider_constraints=(),
        optional_failure_effect=OptionalFailureEffect.DEGRADE,
    )


def _requirement_fixture(
    capability_id: str = "cap.one",
    level: RequirementLevel = RequirementLevel.REQUIRED,
    version: str = "1",
) -> OperationalCapabilityRequirement:
    return OperationalCapabilityRequirement(
        capability_id=capability_id,
        requirement=level,
        qualification_profile_version=version,
    )


def _operational_fixture(
    requirements: tuple[OperationalCapabilityRequirement, ...] | None = None,
    profile_id: str = "worker.test.local",
    version: str = "1",
) -> OperationalProfile:
    if requirements is None:
        requirements = (_requirement_fixture(),)
    return OperationalProfile(
        profile_id=profile_id,
        profile_version=version,
        requirements=requirements,
    )


def _catalog_kwargs(
    operational: tuple[OperationalProfile, ...],
    qualification: tuple[QualificationProfile, ...],
    probes: tuple[ProbeDefinition, ...],
) -> dict[str, tuple[Any, ...]]:
    return {
        "operational_profiles": operational,
        "qualification_profiles": qualification,
        "probes": probes,
    }


def _stored_callables(value: Any) -> list[Any]:
    """Collect callables reachable from stored declarative catalog data."""
    found: list[Any] = []
    if isinstance(value, (str, bytes, int, float, bool, type(None))):
        return found
    if isinstance(value, ProbeDefinition | OperationalProfile | QualificationProfile):
        fields: tuple[Any, ...] = tuple(value.__dict__.values())
    elif isinstance(value, (tuple, list)):
        fields = tuple(value)
    elif isinstance(value, dict):
        fields = tuple(value.values())
    else:
        fields = tuple(getattr(value, "__dict__", {}).values())
    for item in fields:
        if callable(item):
            found.append(item)
        else:
            found.extend(_stored_callables(item))
    return found


def _case_duplicate_probe() -> dict[str, tuple[Any, ...]]:
    return _catalog_kwargs(
        (_operational_fixture(),),
        (_qualification_fixture(),),
        (_probe_fixture(), _probe_fixture()),
    )


def _case_duplicate_qualification() -> dict[str, tuple[Any, ...]]:
    return _catalog_kwargs(
        (_operational_fixture(),),
        (_qualification_fixture(), _qualification_fixture()),
        (_probe_fixture(),),
    )


def _case_duplicate_operational() -> dict[str, tuple[Any, ...]]:
    return _catalog_kwargs(
        (_operational_fixture(), _operational_fixture()),
        (_qualification_fixture(),),
        (_probe_fixture(),),
    )


def _case_unknown_required_probe() -> dict[str, tuple[Any, ...]]:
    return _catalog_kwargs(
        (_operational_fixture(),),
        (_qualification_fixture(required=("cap.one.missing",)),),
        (_probe_fixture(),),
    )


def _case_unknown_optional_probe() -> dict[str, tuple[Any, ...]]:
    return _catalog_kwargs(
        (_operational_fixture(),),
        (_qualification_fixture(optional=("cap.one.missing",)),),
        (_probe_fixture(),),
    )


def _case_probe_capability_mismatch() -> dict[str, tuple[Any, ...]]:
    # Probe exists but belongs to a different capability than the profile.
    # Every other reference is valid: the operational requirement points at
    # cap.two, which the qualification profile satisfies; only the probe
    # capability mismatches.
    requirement = _requirement_fixture(capability_id="cap.two")
    return _catalog_kwargs(
        (_operational_fixture(requirements=(requirement,)),),
        (_qualification_fixture(capability_id="cap.two"),),
        (_probe_fixture(capability_id="cap.one"),),
    )


def _case_duplicate_probe_reference_required() -> dict[str, tuple[Any, ...]]:
    # model_construct bypasses the contract-level duplicate-probe validator so
    # ProfileCatalog graph validation is reached (allowed by the task).
    malformed = QualificationProfile.model_construct(
        capability_id="cap.one",
        profile_version="1",
        required_probe_ids=("cap.one.probe", "cap.one.probe"),
        optional_probe_ids=(),
        ttl_seconds=300,
        dependency_requirements=(),
        operational_thresholds=(),
        provider_constraints=(),
        optional_failure_effect=OptionalFailureEffect.DEGRADE,
    )
    return _catalog_kwargs(
        (_operational_fixture(),),
        (malformed,),
        (_probe_fixture(),),
    )


def _case_duplicate_probe_reference_optional() -> dict[str, tuple[Any, ...]]:
    malformed = QualificationProfile.model_construct(
        capability_id="cap.one",
        profile_version="1",
        required_probe_ids=(),
        optional_probe_ids=("cap.one.probe", "cap.one.probe"),
        ttl_seconds=300,
        dependency_requirements=(),
        operational_thresholds=(),
        provider_constraints=(),
        optional_failure_effect=OptionalFailureEffect.DEGRADE,
    )
    return _catalog_kwargs(
        (_operational_fixture(),),
        (malformed,),
        (_probe_fixture(),),
    )


def _case_probe_in_required_and_optional() -> dict[str, tuple[Any, ...]]:
    malformed = QualificationProfile.model_construct(
        capability_id="cap.one",
        profile_version="1",
        required_probe_ids=("cap.one.probe",),
        optional_probe_ids=("cap.one.probe",),
        ttl_seconds=300,
        dependency_requirements=(),
        operational_thresholds=(),
        provider_constraints=(),
        optional_failure_effect=OptionalFailureEffect.DEGRADE,
    )
    return _catalog_kwargs(
        (_operational_fixture(),),
        (malformed,),
        (_probe_fixture(),),
    )


def _case_unknown_dependency() -> dict[str, tuple[Any, ...]]:
    return _catalog_kwargs(
        (_operational_fixture(),),
        (_qualification_fixture(dependencies=("cap.absent",)),),
        (_probe_fixture(),),
    )


def _case_unknown_qualification_requirement() -> dict[str, tuple[Any, ...]]:
    # Requirement points at qualification profile version "9" which is absent.
    requirement = _requirement_fixture(version="9")
    return _catalog_kwargs(
        (_operational_fixture(requirements=(requirement,)),),
        (_qualification_fixture(),),
        (_probe_fixture(),),
    )


def _case_duplicate_operational_requirement() -> dict[str, tuple[Any, ...]]:
    # Same capability in required and optional requirement groups; the
    # contract-level duplicate-requirement validator is bypassed on purpose.
    malformed = OperationalProfile.model_construct(
        profile_id="worker.test.local",
        profile_version="1",
        requirements=(
            _requirement_fixture(capability_id="cap.one"),
            _requirement_fixture(
                capability_id="cap.one",
                level=RequirementLevel.OPTIONAL,
            ),
        ),
    )
    return _catalog_kwargs(
        (malformed,),
        (_qualification_fixture(),),
        (_probe_fixture(),),
    )


VALIDATION_CASES = (
    ("duplicate_probe", _case_duplicate_probe, "duplicate probe: cap.one.probe"),
    (
        "duplicate_qualification",
        _case_duplicate_qualification,
        "duplicate qualification profile: cap.one@1",
    ),
    (
        "duplicate_operational",
        _case_duplicate_operational,
        "duplicate operational profile: worker.test.local@1",
    ),
    (
        "unknown_required_probe",
        _case_unknown_required_probe,
        "unknown probe reference: cap.one.missing",
    ),
    (
        "unknown_optional_probe",
        _case_unknown_optional_probe,
        "unknown probe reference: cap.one.missing",
    ),
    (
        "probe_capability_mismatch",
        _case_probe_capability_mismatch,
        "probe capability mismatch: cap.one.probe: expected cap.two, got cap.one",
    ),
    (
        "duplicate_probe_reference_required",
        _case_duplicate_probe_reference_required,
        "duplicate probe reference: cap.one.probe",
    ),
    (
        "duplicate_probe_reference_optional",
        _case_duplicate_probe_reference_optional,
        "duplicate probe reference: cap.one.probe",
    ),
    (
        "probe_in_required_and_optional",
        _case_probe_in_required_and_optional,
        "duplicate probe reference: cap.one.probe",
    ),
    (
        "unknown_dependency",
        _case_unknown_dependency,
        "unknown dependency capability: cap.absent",
    ),
    (
        "unknown_qualification_requirement",
        _case_unknown_qualification_requirement,
        "unknown qualification requirement: cap.one@9",
    ),
    (
        "duplicate_operational_requirement",
        _case_duplicate_operational_requirement,
        "duplicate operational requirement: cap.one",
    ),
)


# ---------------------------------------------------------------------------
# 1. Public construction contract
# ---------------------------------------------------------------------------


def test_public_surface_exists_and_inheritance() -> None:
    module = _module()
    assert isinstance(module.ProfileCatalog, type)
    assert issubclass(module.ProfileCatalogLookupError, LookupError)
    assert issubclass(module.InvalidProfileCatalog, ValueError)
    assert callable(module.create_initial_profile_catalog)


def test_public_surface_defined_names_are_exact() -> None:
    module = _module()
    defined = {
        name
        for name, value in vars(module).items()
        if not name.startswith("_")
        and getattr(value, "__module__", None) == PROFILE_MODULE
        and callable(value)
    }
    assert defined == {
        "ProfileCatalog",
        "ProfileCatalogLookupError",
        "InvalidProfileCatalog",
        "create_initial_profile_catalog",
    }


def test_factory_returns_profile_catalog_instance() -> None:
    module = _module()
    catalog = module.create_initial_profile_catalog()
    assert type(catalog) is module.ProfileCatalog


def test_factory_returns_distinct_structurally_equivalent_catalogs() -> None:
    module = _module()
    first = module.create_initial_profile_catalog()
    second = module.create_initial_profile_catalog()
    assert first is not second
    assert first == second


def test_no_public_initial_profile_catalog_singleton() -> None:
    module = _module()
    assert not hasattr(module, "INITIAL_PROFILE_CATALOG")


def test_profile_catalog_without_arguments_is_not_initial_catalog() -> None:
    module = _module()
    try:
        constructed = module.ProfileCatalog()
    except (TypeError, ValueError):
        return
    assert constructed != module.create_initial_profile_catalog()


# ---------------------------------------------------------------------------
# 2. ProfileCatalog immutability
# ---------------------------------------------------------------------------


def test_catalog_is_frozen_slotted_dataclass() -> None:
    cls = _catalog_type()
    assert dataclasses.is_dataclass(cls)
    params = cls.__dataclass_params__
    assert params.frozen is True
    assert getattr(params, "slots", None) is True
    slots = set(cls.__slots__)
    assert set(PUBLIC_COLLECTIONS) <= slots
    assert {
        name for name in slots if not name.startswith("_")
    } == set(PUBLIC_COLLECTIONS)
    public_fields = tuple(
        field.name
        for field in dataclasses.fields(cls)
        if not field.name.startswith("_")
    )
    assert set(public_fields) == set(PUBLIC_COLLECTIONS)
    assert len(public_fields) == len(PUBLIC_COLLECTIONS)


def test_public_collections_are_tuples() -> None:
    catalog = _initial()
    for name in PUBLIC_COLLECTIONS:
        assert isinstance(getattr(catalog, name), tuple)
    for item in catalog.operational_profiles:
        assert type(item) is OperationalProfile
    for item in catalog.qualification_profiles:
        assert type(item) is QualificationProfile
    for item in catalog.probes:
        assert type(item) is ProbeDefinition


@pytest.mark.parametrize("attribute", PUBLIC_COLLECTIONS)
def test_attribute_reassignment_rejected(attribute: str) -> None:
    catalog = _initial()
    with pytest.raises((AttributeError, dataclasses.FrozenInstanceError)):
        setattr(catalog, attribute, ())


def test_no_mutation_apis() -> None:
    cls = _catalog_type()
    for name in MUTATION_APIS:
        assert not hasattr(cls, name)


def test_public_callables_are_exactly_lookups() -> None:
    cls = _catalog_type()
    public_callables = {
        name
        for name in dir(cls)
        if not name.startswith("_") and callable(getattr(cls, name, None))
    }
    assert public_callables == set(LOOKUP_METHODS)


def test_stored_catalog_data_contains_no_callables() -> None:
    catalog = _initial()
    for name in PUBLIC_COLLECTIONS:
        for item in getattr(catalog, name):
            assert _stored_callables(item) == []


# ---------------------------------------------------------------------------
# 3. Exact lookups and errors
# ---------------------------------------------------------------------------


def test_exact_lookups_succeed() -> None:
    catalog = _initial()
    operational = catalog.operational(WORKER_PROFILE_ID, INITIAL_VERSION)
    assert type(operational) is OperationalProfile
    qualification = catalog.qualification("runtime.python", INITIAL_VERSION)
    assert type(qualification) is QualificationProfile
    probe = catalog.probe("runtime.python.presence")
    assert type(probe) is ProbeDefinition
    assert catalog.probe("runtime.python.presence") == probe


UNKNOWN_LOOKUP_CASES = (
    ("operational", ("missing.profile", "7"), "unknown operational profile: missing.profile@7"),
    (
        "qualification",
        ("missing.capability", "7"),
        "unknown qualification profile: missing.capability@7",
    ),
    ("probe", ("missing.probe",), "unknown probe: missing.probe"),
)


@pytest.mark.parametrize(
    ("lookup", "args", "expected_message"),
    UNKNOWN_LOOKUP_CASES,
    ids=[f"unknown-{case[0]}" for case in UNKNOWN_LOOKUP_CASES],
)
def test_unknown_lookup_exact_messages(
    lookup: str,
    args: tuple[str, ...],
    expected_message: str,
) -> None:
    module = _module()
    catalog = _initial()
    with pytest.raises(module.ProfileCatalogLookupError) as exc_info:
        getattr(catalog, lookup)(*args)
    assert type(exc_info.value) is module.ProfileCatalogLookupError
    assert isinstance(exc_info.value, LookupError)
    assert str(exc_info.value) == expected_message


NO_NORMALIZATION_CASES = (
    ("probe", ("RUNTIME.PYTHON.PRESENCE",), "unknown probe: RUNTIME.PYTHON.PRESENCE"),
    ("probe", (" runtime.python.presence",), "unknown probe:  runtime.python.presence"),
    ("probe", ("runtime.python.Presence",), "unknown probe: runtime.python.Presence"),
    ("probe", ("runtime.python.presence ",), "unknown probe: runtime.python.presence "),
    (
        "operational",
        ("WORKER.WINDOWS.LOCAL", "1"),
        "unknown operational profile: WORKER.WINDOWS.LOCAL@1",
    ),
    (
        "operational",
        (WORKER_PROFILE_ID, "latest"),
        "unknown operational profile: worker.windows.local@latest",
    ),
    (
        "qualification",
        ("RUNTIME.PYTHON", "1"),
        "unknown qualification profile: RUNTIME.PYTHON@1",
    ),
    (
        "qualification",
        ("runtime.python", "2"),
        "unknown qualification profile: runtime.python@2",
    ),
)


@pytest.mark.parametrize(
    ("lookup", "args", "expected_message"),
    NO_NORMALIZATION_CASES,
    ids=[f"exact-{index}" for index in range(len(NO_NORMALIZATION_CASES))],
)
def test_lookups_have_no_fallback_or_normalization(
    lookup: str,
    args: tuple[str, ...],
    expected_message: str,
) -> None:
    module = _module()
    catalog = _initial()
    with pytest.raises(module.ProfileCatalogLookupError) as exc_info:
        getattr(catalog, lookup)(*args)
    assert str(exc_info.value) == expected_message


@pytest.mark.parametrize(
    ("lookup", "args", "_expected"),
    UNKNOWN_LOOKUP_CASES,
    ids=[f"leak-{case[0]}" for case in UNKNOWN_LOOKUP_CASES],
)
def test_lookup_errors_do_not_expose_catalog_contents(
    lookup: str,
    args: tuple[str, ...],
    _expected: str,
) -> None:
    module = _module()
    catalog = _initial()
    with pytest.raises(module.ProfileCatalogLookupError) as exc_info:
        getattr(catalog, lookup)(*args)
    message = str(exc_info.value)
    assert "\n" not in message
    for sensitive in (
        "runtime.python.presence",
        "powershell",
        "storage.local.minimum_free_bytes",
        "worker.windows.local",
        "command_id",
        "environment",
        "PATH",
        "secret",
    ):
        assert sensitive not in message


# ---------------------------------------------------------------------------
# 4. Catalog validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case_name", "builder", "expected_message"),
    VALIDATION_CASES,
    ids=[case[0] for case in VALIDATION_CASES],
)
def test_catalog_validation_exact_messages(
    case_name: str,
    builder: Any,
    expected_message: str,
) -> None:
    module = _module()
    with pytest.raises(module.InvalidProfileCatalog) as exc_info:
        module.ProfileCatalog(**builder())
    assert type(exc_info.value) is module.InvalidProfileCatalog
    assert isinstance(exc_info.value, ValueError)
    assert str(exc_info.value) == expected_message


def test_valid_minimal_catalog_constructs() -> None:
    module = _module()
    catalog = module.ProfileCatalog(
        **_catalog_kwargs(
            (_operational_fixture(),),
            (_qualification_fixture(),),
            (_probe_fixture(),),
        ),
    )
    assert type(catalog) is module.ProfileCatalog
    assert catalog.probe("cap.one.probe").probe_id == "cap.one.probe"


# ---------------------------------------------------------------------------
# 5. Initial operational profile
# ---------------------------------------------------------------------------


def test_initial_catalog_has_single_operational_profile() -> None:
    catalog = _initial()
    assert len(catalog.operational_profiles) == 1
    profile = catalog.operational_profiles[0]
    assert profile.profile_id == "worker.windows.local"
    assert profile.profile_version == "1"
    assert not any(
        "x13" in item.profile_id.lower() for item in catalog.operational_profiles
    )


def test_initial_operational_requirements_exact() -> None:
    catalog = _initial()
    profile = catalog.operational(WORKER_PROFILE_ID, INITIAL_VERSION)
    required = tuple(
        item.capability_id
        for item in profile.requirements
        if item.requirement is RequirementLevel.REQUIRED
    )
    optional = tuple(
        item.capability_id
        for item in profile.requirements
        if item.requirement is RequirementLevel.OPTIONAL
    )
    assert len(profile.requirements) == 9
    assert len(required) == len(set(required)) == 5
    assert set(required) == set(REQUIRED_CAPABILITIES)
    assert len(optional) == len(set(optional)) == 4
    assert set(optional) == set(OPTIONAL_CAPABILITIES)
    assert set(required).isdisjoint(optional)
    assert all(
        item.qualification_profile_version == INITIAL_VERSION
        for item in profile.requirements
    )


# ---------------------------------------------------------------------------
# 6. Initial qualification profiles
# ---------------------------------------------------------------------------


def test_initial_qualification_profiles_exact_nine() -> None:
    catalog = _initial()
    assert len(catalog.qualification_profiles) == 9
    keys = {
        (item.capability_id, item.profile_version)
        for item in catalog.qualification_profiles
    }
    assert keys == {(capability_id, "1") for capability_id in INITIAL_CAPABILITIES}
    assert not any(
        "x13" in item.capability_id.lower()
        for item in catalog.qualification_profiles
    )


@pytest.mark.parametrize(
    ("capability_id", "ttl_seconds"),
    TTL_MATRIX,
    ids=[case[0] for case in TTL_MATRIX],
)
def test_initial_qualification_ttls(capability_id: str, ttl_seconds: int) -> None:
    catalog = _initial()
    profile = catalog.qualification(capability_id, INITIAL_VERSION)
    assert profile.ttl_seconds == ttl_seconds


@pytest.mark.parametrize("capability_id", INITIAL_CAPABILITIES)
def test_initial_qualification_common_fields(capability_id: str) -> None:
    catalog = _initial()
    profile = catalog.qualification(capability_id, INITIAL_VERSION)
    assert profile.profile_version == "1"
    assert profile.optional_probe_ids == ()
    assert profile.provider_constraints == ()
    assert profile.optional_failure_effect is OptionalFailureEffect.DEGRADE
    assert profile.optional_failure_effect is not OptionalFailureEffect.IGNORE
    assert profile.operational_thresholds == () or capability_id == "storage.local"


# ---------------------------------------------------------------------------
# 7. Qualification profile to probe matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("capability_id", "required_probe_ids"),
    PROBE_MATRIX_BY_CAPABILITY,
    ids=[case[0] for case in PROBE_MATRIX_BY_CAPABILITY],
)
def test_qualification_probe_matrix(
    capability_id: str,
    required_probe_ids: tuple[str, ...],
) -> None:
    catalog = _initial()
    profile = catalog.qualification(capability_id, INITIAL_VERSION)
    assert set(profile.required_probe_ids) == set(required_probe_ids)
    assert len(profile.required_probe_ids) == len(required_probe_ids)
    assert profile.optional_probe_ids == ()


# ---------------------------------------------------------------------------
# 8. Dependencies
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("capability_id", "dependency_requirements"),
    DEPENDENCY_MATRIX,
    ids=[case[0] for case in DEPENDENCY_MATRIX],
)
def test_qualification_dependency_matrix(
    capability_id: str,
    dependency_requirements: tuple[str, ...],
) -> None:
    catalog = _initial()
    profile = catalog.qualification(capability_id, INITIAL_VERSION)
    assert profile.dependency_requirements == dependency_requirements


# ---------------------------------------------------------------------------
# 9. Thresholds and provider constraints
# ---------------------------------------------------------------------------


def test_storage_local_threshold_entry_exact() -> None:
    catalog = _initial()
    profile = catalog.qualification("storage.local", INITIAL_VERSION)
    assert len(profile.operational_thresholds) == 1
    entry = profile.operational_thresholds[0]
    assert entry.key == "storage.local.minimum_free_bytes"
    assert entry.value == 104857600
    assert entry == STORAGE_THRESHOLD


@pytest.mark.parametrize(
    "capability_id",
    tuple(case[0] for case in TTL_MATRIX if case[0] != "storage.local"),
)
def test_other_profiles_have_no_thresholds(capability_id: str) -> None:
    catalog = _initial()
    profile = catalog.qualification(capability_id, INITIAL_VERSION)
    assert profile.operational_thresholds == ()


@pytest.mark.parametrize("capability_id", INITIAL_CAPABILITIES)
def test_no_provider_constraints_anywhere(capability_id: str) -> None:
    catalog = _initial()
    profile = catalog.qualification(capability_id, INITIAL_VERSION)
    assert profile.provider_constraints == ()


# ---------------------------------------------------------------------------
# 10. Exact initial probe matrix
# ---------------------------------------------------------------------------


def test_initial_probe_count_is_exactly_eighteen() -> None:
    catalog = _initial()
    assert len(catalog.probes) == 18
    assert {item.probe_id for item in catalog.probes} == {
        row[0] for row in PROBE_MATRIX
    }
    assert not any("x13" in item.probe_id.lower() for item in catalog.probes)


@pytest.mark.parametrize(
    (
        "probe_id",
        "capability_id",
        "probe_type",
        "safety_class",
        "command_id",
        "working_directory_policy",
        "environment_policy",
    ),
    PROBE_MATRIX,
    ids=[row[0] for row in PROBE_MATRIX],
)
def test_probe_matrix_row_exact(
    probe_id: str,
    capability_id: str,
    probe_type: ProbeType,
    safety_class: ProbeSafetyClass,
    command_id: str | None,
    working_directory_policy: str,
    environment_policy: str,
) -> None:
    catalog = _initial()
    probe = catalog.probe(probe_id)
    assert type(probe) is ProbeDefinition
    assert probe.probe_id == probe_id
    assert probe.capability_id == capability_id
    assert probe.probe_type is probe_type
    assert probe.safety_class is safety_class
    assert probe.command_id == command_id
    assert probe.working_directory_policy == working_directory_policy
    assert probe.environment_policy == environment_policy
    assert probe.timeout_seconds == 5
    assert probe.max_output_bytes == 4096
    if command_id is None:
        assert probe.command_id is None
    else:
        assert probe.command_id == probe.probe_id


def test_probe_policy_literals_are_exactly_the_four_committed_values() -> None:
    catalog = _initial()
    working_dirs = {item.working_directory_policy for item in catalog.probes}
    environments = {item.environment_policy for item in catalog.probes}
    assert working_dirs <= set(POLICY_LITERALS)
    assert environments <= set(POLICY_LITERALS)
    assert working_dirs == {NO_WORKDIR, EPHEMERAL_TEMP, NOT_APPLICABLE}
    assert environments == {SANITIZED_MINIMAL, NOT_APPLICABLE}
    assert working_dirs | environments == set(POLICY_LITERALS)


# ---------------------------------------------------------------------------
# 11. Safety and boundaries
# ---------------------------------------------------------------------------


def test_python_runtime_smoke_uses_fixed_allowlisted_command_id() -> None:
    catalog = _initial()
    smoke = catalog.probe("runtime.python.runtime_smoke")
    assert smoke.command_id == "runtime.python.runtime_smoke"
    assert smoke.command_id == smoke.probe_id
    assert smoke.probe_type is ProbeType.READ_ONLY_OPERATION
    assert smoke.safety_class is ProbeSafetyClass.SAFE_READ_ONLY
    smoke_signature = inspect.signature(
        _catalog_type().probe,
    )
    assert tuple(smoke_signature.parameters) == ("self", "probe_id")


def test_catalog_exposes_no_api_for_python_source_or_arbitrary_command() -> None:
    cls = _catalog_type()
    allowed_parameters = {"self", "profile_id", "version", "capability_id", "probe_id"}
    for name in LOOKUP_METHODS:
        signature = inspect.signature(getattr(cls, name))
        assert set(signature.parameters) <= allowed_parameters
    for forbidden in (
        "exec",
        "eval",
        "run_probe",
        "execute_probe",
        "submit",
        "invoke",
    ):
        assert not hasattr(cls, forbidden)


def test_docker_has_only_presence_and_cli_version_probes() -> None:
    catalog = _initial()
    docker_probe_ids = {
        item.probe_id for item in catalog.probes if item.capability_id == "container.docker"
    }
    assert docker_probe_ids == {
        "container.docker.presence",
        "container.docker.cli_version",
    }


FORBIDDEN_PROBE_TOKENS = (
    "docker.daemon",
    "docker.health",
    "docker.info",
    "container.list",
    "container.start",
    "docker.engine",
    "postgres",
    "postgresql",
)


@pytest.mark.parametrize("token", FORBIDDEN_PROBE_TOKENS)
def test_forbidden_probe_tokens_absent(token: str) -> None:
    catalog = _initial()
    assert all(token not in item.probe_id.lower() for item in catalog.probes)


def test_no_postgres_capability_profile_probe_or_timeout() -> None:
    catalog = _initial()
    module = _module()
    capability_ids = {item.capability_id for item in catalog.qualification_profiles}
    capability_ids.update(
        item.capability_id for item in catalog.operational_profiles[0].requirements
    )
    assert all("postgres" not in value.lower() for value in capability_ids)
    assert all("postgres" not in item.probe_id.lower() for item in catalog.probes)
    assert all("postgres" not in item.profile_id.lower() for item in catalog.operational_profiles)
    public_names = {name for name in vars(module) if not name.startswith("_")}
    assert all("postgres" not in name.lower() for name in public_names)
    assert all(
        "postgres" not in name.lower() or "timeout" not in name.lower()
        for name in public_names
    )


def test_no_engine_decision_method_exposed() -> None:
    cls = _catalog_type()
    for name in ENGINE_DECISION_APIS:
        assert not hasattr(cls, name)
    assert set(LOOKUP_METHODS) == {"operational", "qualification", "probe"}


def test_lookups_return_equivalent_stored_immutable_contracts() -> None:
    catalog = _initial()
    first = catalog.probe("storage.local.self_cleaning_write")
    second = catalog.probe("storage.local.self_cleaning_write")
    assert first == second
    assert first == next(
        item
        for item in catalog.probes
        if item.probe_id == "storage.local.self_cleaning_write"
    )
    operational = catalog.operational(WORKER_PROFILE_ID, INITIAL_VERSION)
    assert operational == catalog.operational_profiles[0]
