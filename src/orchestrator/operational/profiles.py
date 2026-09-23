"""Immutable operational and qualification profile catalog (Task 15).

Public surface is exactly ``ProfileCatalog``, ``ProfileCatalogLookupError``,
``InvalidProfileCatalog`` and ``create_initial_profile_catalog``. The module
performs no execution, environment access, persistence, network access,
secret resolution or clock access; it only stores and validates declarative
contracts and answers exact lookups.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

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


class ProfileCatalogLookupError(LookupError):
    """An exact catalog lookup did not match any stored contract."""


class InvalidProfileCatalog(ValueError):
    """The stored catalog graph failed validation."""


@dataclass(frozen=True, slots=True)
class ProfileCatalog:
    operational_profiles: tuple[OperationalProfile, ...]
    qualification_profiles: tuple[QualificationProfile, ...]
    probes: tuple[ProbeDefinition, ...]
    _operational_index: Mapping[tuple[str, str], OperationalProfile] = field(
        init=False,
        repr=False,
        compare=False,
    )
    _qualification_index: Mapping[tuple[str, str], QualificationProfile] = field(
        init=False,
        repr=False,
        compare=False,
    )
    _probe_index: Mapping[str, ProbeDefinition] = field(
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        operational_index, qualification_index, probe_index = _validate_and_index(
            self.operational_profiles,
            self.qualification_profiles,
            self.probes,
        )
        object.__setattr__(self, "_operational_index", operational_index)
        object.__setattr__(self, "_qualification_index", qualification_index)
        object.__setattr__(self, "_probe_index", probe_index)

    def operational(self, profile_id: str, version: str) -> OperationalProfile:
        try:
            return self._operational_index[(profile_id, version)]
        except KeyError:
            raise ProfileCatalogLookupError(
                f"unknown operational profile: {profile_id}@{version}",
            ) from None

    def qualification(
        self,
        capability_id: str,
        version: str,
    ) -> QualificationProfile:
        try:
            return self._qualification_index[(capability_id, version)]
        except KeyError:
            raise ProfileCatalogLookupError(
                f"unknown qualification profile: {capability_id}@{version}",
            ) from None

    def probe(self, probe_id: str) -> ProbeDefinition:
        try:
            return self._probe_index[probe_id]
        except KeyError:
            raise ProfileCatalogLookupError(f"unknown probe: {probe_id}") from None


def _validate_and_index(
    operational_profiles: tuple[OperationalProfile, ...],
    qualification_profiles: tuple[QualificationProfile, ...],
    probes: tuple[ProbeDefinition, ...],
) -> tuple[
    Mapping[tuple[str, str], OperationalProfile],
    Mapping[tuple[str, str], QualificationProfile],
    Mapping[str, ProbeDefinition],
]:
    """Validate the complete catalog graph and build read-only indexes."""
    probe_index: dict[str, ProbeDefinition] = {}
    for probe in probes:
        if probe.probe_id in probe_index:
            raise InvalidProfileCatalog(f"duplicate probe: {probe.probe_id}")
        probe_index[probe.probe_id] = probe

    qualification_index: dict[tuple[str, str], QualificationProfile] = {}
    for profile in qualification_profiles:
        key = (profile.capability_id, profile.profile_version)
        if key in qualification_index:
            raise InvalidProfileCatalog(
                "duplicate qualification profile: "
                f"{profile.capability_id}@{profile.profile_version}",
            )
        qualification_index[key] = profile

    operational_index: dict[tuple[str, str], OperationalProfile] = {}
    for profile in operational_profiles:
        key = (profile.profile_id, profile.profile_version)
        if key in operational_index:
            raise InvalidProfileCatalog(
                "duplicate operational profile: "
                f"{profile.profile_id}@{profile.profile_version}",
            )
        operational_index[key] = profile

    for profile in operational_profiles:
        seen_requirements: set[str] = set()
        for requirement in profile.requirements:
            if requirement.capability_id in seen_requirements:
                raise InvalidProfileCatalog(
                    "duplicate operational requirement: "
                    f"{requirement.capability_id}",
                )
            seen_requirements.add(requirement.capability_id)
            requirement_key = (
                requirement.capability_id,
                requirement.qualification_profile_version,
            )
            if requirement_key not in qualification_index:
                raise InvalidProfileCatalog(
                    "unknown qualification requirement: "
                    f"{requirement.capability_id}"
                    f"@{requirement.qualification_profile_version}",
                )

    known_capabilities = {key[0] for key in qualification_index}
    for profile in qualification_profiles:
        seen_references: set[str] = set()
        for probe_id in profile.required_probe_ids:
            if probe_id in seen_references:
                raise InvalidProfileCatalog(
                    f"duplicate probe reference: {probe_id}",
                )
            seen_references.add(probe_id)
        for probe_id in profile.optional_probe_ids:
            if probe_id in seen_references:
                raise InvalidProfileCatalog(
                    f"duplicate probe reference: {probe_id}",
                )
            seen_references.add(probe_id)
        for probe_id in profile.required_probe_ids:
            probe = probe_index.get(probe_id)
            if probe is None:
                raise InvalidProfileCatalog(f"unknown probe reference: {probe_id}")
            if probe.capability_id != profile.capability_id:
                raise InvalidProfileCatalog(
                    f"probe capability mismatch: {probe_id}: "
                    f"expected {profile.capability_id}, "
                    f"got {probe.capability_id}",
                )
        for probe_id in profile.optional_probe_ids:
            probe = probe_index.get(probe_id)
            if probe is None:
                raise InvalidProfileCatalog(f"unknown probe reference: {probe_id}")
            if probe.capability_id != profile.capability_id:
                raise InvalidProfileCatalog(
                    f"probe capability mismatch: {probe_id}: "
                    f"expected {profile.capability_id}, "
                    f"got {probe.capability_id}",
                )
        for dependency in profile.dependency_requirements:
            if dependency not in known_capabilities:
                raise InvalidProfileCatalog(
                    f"unknown dependency capability: {dependency}",
                )

    return (
        MappingProxyType(operational_index),
        MappingProxyType(qualification_index),
        MappingProxyType(probe_index),
    )


_NO_WORKDIR = "NO_WORKDIR"
_EPHEMERAL_TEMP = "EPHEMERAL_TEMP"
_SANITIZED_MINIMAL = "SANITIZED_MINIMAL"
_NOT_APPLICABLE = "NOT_APPLICABLE"

_STORAGE_THRESHOLD = ThresholdEntry(
    key="storage.local.minimum_free_bytes",
    value=104857600,
)


def _command_probe(
    probe_id: str,
    capability_id: str,
    probe_type: ProbeType,
    safety_class: ProbeSafetyClass,
    working_directory_policy: str,
    environment_policy: str,
) -> ProbeDefinition:
    return ProbeDefinition(
        probe_id=probe_id,
        capability_id=capability_id,
        probe_type=probe_type,
        safety_class=safety_class,
        command_id=probe_id,
        timeout_seconds=5,
        max_output_bytes=4096,
        working_directory_policy=working_directory_policy,
        environment_policy=environment_policy,
    )


def _internal_probe(
    probe_id: str,
    capability_id: str,
    probe_type: ProbeType,
    safety_class: ProbeSafetyClass,
) -> ProbeDefinition:
    return ProbeDefinition(
        probe_id=probe_id,
        capability_id=capability_id,
        probe_type=probe_type,
        safety_class=safety_class,
        command_id=None,
        timeout_seconds=5,
        max_output_bytes=4096,
        working_directory_policy=_NOT_APPLICABLE,
        environment_policy=_NOT_APPLICABLE,
    )


def _initial_probes() -> tuple[ProbeDefinition, ...]:
    return (
        _command_probe(
            "runtime.python.presence",
            "runtime.python",
            ProbeType.PRESENCE,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "runtime.python.version",
            "runtime.python",
            ProbeType.VERSION,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "runtime.python.runtime_smoke",
            "runtime.python",
            ProbeType.READ_ONLY_OPERATION,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "vcs.git.presence",
            "vcs.git",
            ProbeType.PRESENCE,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "vcs.git.version",
            "vcs.git",
            ProbeType.VERSION,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "shell.powershell.presence",
            "shell.powershell",
            ProbeType.PRESENCE,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "shell.powershell.version",
            "shell.powershell",
            ProbeType.VERSION,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _internal_probe(
            "storage.local.resource_check",
            "storage.local",
            ProbeType.RESOURCE_CHECK,
            ProbeSafetyClass.SAFE_READ_ONLY,
        ),
        _command_probe(
            "storage.local.self_cleaning_write",
            "storage.local",
            ProbeType.EPHEMERAL_SELF_CLEANING_PROBE,
            ProbeSafetyClass.SANDBOXED_LOCAL_MUTATION,
            _EPHEMERAL_TEMP,
            _SANITIZED_MINIMAL,
        ),
        _internal_probe(
            "os.windows.local_observation",
            "os.windows",
            ProbeType.READ_ONLY_OPERATION,
            ProbeSafetyClass.LOCAL_OBSERVATION,
        ),
        _command_probe(
            "runtime.node.presence",
            "runtime.node",
            ProbeType.PRESENCE,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "runtime.node.version",
            "runtime.node",
            ProbeType.VERSION,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "runtime.npm.presence",
            "runtime.npm",
            ProbeType.PRESENCE,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "runtime.npm.version",
            "runtime.npm",
            ProbeType.VERSION,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "editor.vscode.presence",
            "editor.vscode",
            ProbeType.PRESENCE,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "editor.vscode.version",
            "editor.vscode",
            ProbeType.VERSION,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "container.docker.presence",
            "container.docker",
            ProbeType.PRESENCE,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
        _command_probe(
            "container.docker.cli_version",
            "container.docker",
            ProbeType.VERSION,
            ProbeSafetyClass.SAFE_READ_ONLY,
            _NO_WORKDIR,
            _SANITIZED_MINIMAL,
        ),
    )


def _qualification_profile(
    capability_id: str,
    required_probe_ids: tuple[str, ...],
    ttl_seconds: int,
    dependency_requirements: tuple[str, ...] = (),
    operational_thresholds: tuple[ThresholdEntry, ...] = (),
) -> QualificationProfile:
    return QualificationProfile(
        capability_id=capability_id,
        profile_version="1",
        required_probe_ids=required_probe_ids,
        optional_probe_ids=(),
        ttl_seconds=ttl_seconds,
        dependency_requirements=dependency_requirements,
        operational_thresholds=operational_thresholds,
        provider_constraints=(),
        optional_failure_effect=OptionalFailureEffect.DEGRADE,
    )


def _initial_qualification_profiles() -> tuple[QualificationProfile, ...]:
    return (
        _qualification_profile(
            "runtime.python",
            (
                "runtime.python.presence",
                "runtime.python.version",
                "runtime.python.runtime_smoke",
            ),
            86400,
        ),
        _qualification_profile(
            "vcs.git",
            ("vcs.git.presence", "vcs.git.version"),
            86400,
        ),
        _qualification_profile(
            "shell.powershell",
            ("shell.powershell.presence", "shell.powershell.version"),
            86400,
        ),
        _qualification_profile(
            "storage.local",
            (
                "storage.local.resource_check",
                "storage.local.self_cleaning_write",
            ),
            300,
            operational_thresholds=(_STORAGE_THRESHOLD,),
        ),
        _qualification_profile(
            "os.windows",
            ("os.windows.local_observation",),
            86400,
        ),
        _qualification_profile(
            "runtime.node",
            ("runtime.node.presence", "runtime.node.version"),
            3600,
        ),
        _qualification_profile(
            "runtime.npm",
            ("runtime.npm.presence", "runtime.npm.version"),
            3600,
            dependency_requirements=("runtime.node",),
        ),
        _qualification_profile(
            "editor.vscode",
            ("editor.vscode.presence", "editor.vscode.version"),
            3600,
        ),
        _qualification_profile(
            "container.docker",
            ("container.docker.presence", "container.docker.cli_version"),
            3600,
        ),
    )


def _requirement(
    capability_id: str,
    requirement: RequirementLevel,
) -> OperationalCapabilityRequirement:
    return OperationalCapabilityRequirement(
        capability_id=capability_id,
        requirement=requirement,
        qualification_profile_version="1",
    )


def _initial_operational_profile() -> OperationalProfile:
    return OperationalProfile(
        profile_id="worker.windows.local",
        profile_version="1",
        requirements=(
            _requirement("runtime.python", RequirementLevel.REQUIRED),
            _requirement("vcs.git", RequirementLevel.REQUIRED),
            _requirement("shell.powershell", RequirementLevel.REQUIRED),
            _requirement("storage.local", RequirementLevel.REQUIRED),
            _requirement("os.windows", RequirementLevel.REQUIRED),
            _requirement("runtime.node", RequirementLevel.OPTIONAL),
            _requirement("runtime.npm", RequirementLevel.OPTIONAL),
            _requirement("editor.vscode", RequirementLevel.OPTIONAL),
            _requirement("container.docker", RequirementLevel.OPTIONAL),
        ),
    )


def create_initial_profile_catalog() -> ProfileCatalog:
    """Build and validate a fresh instance of the initial profile catalog."""
    return ProfileCatalog(
        operational_profiles=(_initial_operational_profile(),),
        qualification_profiles=_initial_qualification_profiles(),
        probes=_initial_probes(),
    )
