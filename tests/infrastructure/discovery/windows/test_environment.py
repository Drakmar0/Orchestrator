from datetime import datetime, timedelta, timezone

import pytest

from orchestrator.infrastructure.discovery.windows.environment import (
    WindowsEnvironmentCollector,
)


def build_collector() -> WindowsEnvironmentCollector:
    return WindowsEnvironmentCollector(
        platform_supplier=lambda: (
            " Windows\n",
            " 11\r\n",
            "AMD64\t",
            "ROG\x00FLOWX13",
        ),
        locale_supplier=lambda: "es_CL\n",
        timezone_supplier=lambda: "America/Santiago\t",
        python_supplier=lambda: ("3.14.6\r", "64bit\n"),
        clock=lambda: datetime(2026, 9, 11, 12, 30, tzinfo=timezone.utc),
    )


def test_collector_returns_normalized_windows_environment() -> None:
    snapshot = build_collector().collect()

    assert snapshot.os_name == "Windows"
    assert snapshot.os_version == "11"
    assert snapshot.architecture == "AMD64"
    assert snapshot.hostname == "ROGFLOWX13"
    assert snapshot.locale == "es_CL"
    assert snapshot.timezone == "America/Santiago"
    assert snapshot.python_version == "3.14.6"
    assert snapshot.process_architecture == "64bit"
    assert snapshot.collected_at == datetime(
        2026,
        9,
        11,
        12,
        30,
        tzinfo=timezone.utc,
    )


def test_collector_bounds_every_text_scalar() -> None:
    long_value = "x" * 300
    collector = WindowsEnvironmentCollector(
        platform_supplier=lambda: (
            long_value,
            long_value,
            long_value,
            long_value,
        ),
        locale_supplier=lambda: long_value,
        timezone_supplier=lambda: long_value,
        python_supplier=lambda: (long_value, long_value),
        clock=lambda: datetime.now(timezone.utc),
    )

    snapshot = collector.collect()

    values = (
        snapshot.os_name,
        snapshot.os_version,
        snapshot.architecture,
        snapshot.hostname,
        snapshot.locale,
        snapshot.timezone,
        snapshot.python_version,
        snapshot.process_architecture,
    )
    assert all(value is not None and len(value) == 256 for value in values)


def test_collector_records_evidence_for_each_source() -> None:
    snapshot = build_collector().collect()

    assert {item.collector for item in snapshot.evidence} == {"environment"}
    assert {item.source for item in snapshot.evidence} == {
        "locale",
        "platform.architecture",
        "platform.machine",
        "platform.system",
        "platform.version",
        "python.version",
        "socket.hostname",
        "timezone",
    }
    assert all(item.timestamp == snapshot.collected_at for item in snapshot.evidence)


def test_collector_does_not_read_or_expose_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TOP_SECRET", "must-never-appear")

    serialized = build_collector().collect().model_dump_json()

    assert "TOP_SECRET" not in serialized
    assert "must-never-appear" not in serialized


def test_collected_at_is_converted_to_aware_utc() -> None:
    local_timezone = timezone(timedelta(hours=-3))
    collector = WindowsEnvironmentCollector(
        platform_supplier=lambda: ("Windows", "11", "AMD64", "HOST"),
        locale_supplier=lambda: None,
        timezone_supplier=lambda: None,
        python_supplier=lambda: ("3.14.6", "64bit"),
        clock=lambda: datetime(2026, 9, 11, 9, 30, tzinfo=local_timezone),
    )

    snapshot = collector.collect()

    assert snapshot.collected_at == datetime(
        2026,
        9,
        11,
        12,
        30,
        tzinfo=timezone.utc,
    )
    assert snapshot.collected_at.tzinfo is timezone.utc
