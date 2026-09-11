import asyncio
import io
import json
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest


@pytest.fixture
def output():
    from orchestrator.observability.logging import configure_logging

    stream = io.StringIO()
    logger = configure_logging("orchestrator.tests.logging", stream=stream)
    yield logger, stream
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()


def test_json_fields_and_utc_timestamp(output):
    logger, stream = output
    before = datetime.now(timezone.utc)
    logger.info('Inicio %s\n"listo"', "núcleo", extra={
        "component": "bootstrap", "event": "system.bootstrap.started",
        "correlation_id": UUID("12345678-1234-5678-1234-567812345678"),
    })
    after = datetime.now(timezone.utc)
    assert len(stream.getvalue().splitlines()) == 1
    record = json.loads(stream.getvalue())
    timestamp = datetime.fromisoformat(record.pop("timestamp"))
    assert timestamp.utcoffset() == timedelta(0)
    assert before <= timestamp <= after
    assert record == {
        "level": "INFO", "logger": "orchestrator.tests.logging",
        "message": 'Inicio núcleo\n"listo"', "component": "bootstrap",
        "event": "system.bootstrap.started",
        "correlation_id": "12345678-1234-5678-1234-567812345678",
    }


def test_missing_optional_context_is_explicit(output):
    logger, stream = output
    logger.warning("Degraded")
    record = json.loads(stream.getvalue())
    assert record["level"] == "WARNING"
    assert record["component"] is None
    assert record["event"] is None
    assert record["correlation_id"] is None


def test_correlation_scope_restores_after_exception_and_allows_override(output):
    from orchestrator.observability.logging import correlation_context

    logger, stream = output
    with correlation_context("outer"):
        logger.info("one")
        with pytest.raises(RuntimeError):
            with correlation_context("inner"):
                logger.info("two")
                raise RuntimeError("failure")
        logger.info("three", extra={"correlation_id": "explicit"})
        logger.info("four")
    logger.info("five")
    assert [json.loads(line)["correlation_id"] for line in stream.getvalue().splitlines()] == [
        "outer", "inner", "explicit", "outer", None,
    ]


def test_concurrent_tasks_keep_separate_correlation_ids(output):
    from orchestrator.observability.logging import correlation_context

    logger, stream = output

    async def worker(value):
        with correlation_context(value):
            await asyncio.sleep(0)
            logger.info(value)

    async def run():
        await asyncio.gather(worker("first"), worker("second"))

    asyncio.run(run())
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert {(r["message"], r["correlation_id"]) for r in records} == {
        ("first", "first"), ("second", "second"),
    }


def test_configuration_does_not_duplicate_or_propagate_logs(output, caplog):
    from orchestrator.observability.logging import configure_logging

    _, stream = output
    logger = configure_logging("orchestrator.tests.logging", stream=stream, level=logging.WARNING)
    with caplog.at_level(logging.DEBUG):
        logger.info("filtered")
        logger.warning("visible")
    assert len(stream.getvalue().splitlines()) == 1
    assert json.loads(stream.getvalue())["message"] == "visible"
    assert not [r for r in caplog.records if r.name == logger.name]


def test_secrets_and_environment_extras_are_not_serialized(output, monkeypatch):
    logger, stream = output
    monkeypatch.setenv("ORCHESTRATOR_TEST_SECRET", "synthetic-env-secret")
    logger.info("Starting", extra={
        "password": "synthetic-password", "api_key": "synthetic-key",
        "environment": {"HOME": "synthetic-home", "TOKEN": "synthetic-token"},
        "payload": {"secret": "synthetic-payload"},
    })
    assert "synthetic-" not in stream.getvalue()
    assert set(json.loads(stream.getvalue())) == {
        "timestamp", "level", "logger", "message", "component", "correlation_id", "event",
    }


def test_registered_secrets_are_redacted_in_all_text_fields(output):
    from orchestrator.observability.logging import configure_logging

    _, stream = output
    logger = configure_logging("orchestrator.tests.logging", stream=stream,
                               secrets=("synthetic-private-value",))
    logger.error("Failed %s", "synthetic-private-value", extra={
        "component": "synthetic-private-value", "event": "synthetic-private-value",
        "correlation_id": "synthetic-private-value",
    })
    record = json.loads(stream.getvalue())
    assert "synthetic-private-value" not in stream.getvalue()
    assert record["message"] == "Failed [REDACTED]"
    assert record["component"] == record["event"] == record["correlation_id"] == "[REDACTED]"


@pytest.mark.parametrize("message", [
    "password=synthetic-secret", 'api_key="synthetic-secret"',
    "Authorization: Bearer synthetic-secret", "token: synthetic-secret",
])
def test_labelled_credentials_are_redacted(output, message):
    logger, stream = output
    logger.warning(message)
    assert "synthetic-secret" not in stream.getvalue()
    assert "[REDACTED]" in json.loads(stream.getvalue())["message"]


def test_mappings_and_exception_details_are_not_dumped(output):
    logger, stream = output
    try:
        raise ValueError("synthetic-exception-secret")
    except ValueError:
        logger.exception({"HOME": "synthetic-home", "PASSWORD": "synthetic-password"})
    assert "synthetic-" not in stream.getvalue()
    assert json.loads(stream.getvalue())["message"] == "[REDACTED]"


def test_mapping_arguments_and_context_are_not_dumped(output):
    logger, stream = output
    logger.info("Environment %s", {"HOME": "synthetic-home"}, extra={
        "component": {"secret": "synthetic-secret"},
    })
    assert "synthetic-" not in stream.getvalue()
    record = json.loads(stream.getvalue())
    assert record["message"] == "[REDACTED]"
    assert record["component"] == "[REDACTED]"
