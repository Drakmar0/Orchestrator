"""Read-only Windows discovery smoke gate (Task 13).

Runs the real Windows collector wiring once against the local host. It never
elevates, installs software, mutates the Registry or deletes anything: every
collector uses only its allowlisted read-only commands. Skipped outside
Windows or where the Windows observation itself is unavailable (no PowerShell
or missing standard environment variables) so the skip never hides portable
logic failures: the environment collector is standard-library only and must
always produce a real snapshot when the gate actually runs.
"""

import os
import shutil
import sys

import pytest


def _windows_observation_available() -> bool:
    if sys.platform != "win32":
        return False
    if not os.environ.get("SystemRoot") or not os.environ.get("ComSpec"):
        return False
    return shutil.which("powershell.exe") is not None


@pytest.mark.windows_integration
@pytest.mark.skipif(
    not _windows_observation_available(),
    reason=(
        "Windows read-only discovery requires PowerShell and the standard"
        " Windows environment, unavailable outside Windows or in this sandbox"
    ),
)
def test_real_windows_discovery_observes_host_without_privileges(tmp_path) -> None:
    from orchestrator.config.loader import load_runtime_config
    from orchestrator.contracts.discovery import CollectionStatus
    from orchestrator.runtime.local_runtime import build_default_windows_coordinator

    config = load_runtime_config(
        environ={},
        overrides={"state_directory": str(tmp_path)},
    )

    report = build_default_windows_coordinator(config).collect()

    # The environment collector uses only the Python standard library, so a
    # real environment snapshot is mandatory on Windows hosts.
    assert report.environment.os_name == "Windows"
    assert report.environment.hostname
    assert report.environment.python_version
    assert report.environment.evidence

    # Optional collector failures (GPU counters, battery, unavailable
    # PowerShell) must be classified, never fabricated and never fatal.
    for result in report.results:
        if result.status is CollectionStatus.SUCCESS:
            assert result.snapshot is not None
        else:
            assert result.failure_message is None

    assert report.started_at.tzinfo is not None
    assert report.completed_at >= report.started_at
    assert all(item.timestamp.tzinfo is not None for item in report.evidence)
