"""JSON logging with scoped correlation and a deliberately small output schema.

Callers must use operational messages, never credentials or environment dumps.
Register known secret values with configure_logging for literal redaction.
Credential-label redaction is best effort, not a detector for arbitrary secrets.
Mappings, arbitrary objects, exception details and unknown extras are omitted
or redacted rather than stringified. Already-stringified data cannot be reliably
identified; do not pass it to this API.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import re
from typing import TextIO
from uuid import UUID


_correlation_id: ContextVar[str | UUID | None] = ContextVar("correlation_id", default=None)
_REDACTED = "[REDACTED]"
_CREDENTIAL = re.compile(
    r'''(?ix)\b(password|passwd|secret|api[_-]?key|access[_-]?token|token|authorization)
    ["']?\s*[:=]\s*(?:bearer\s+)?(?:"[^"]*"|'[^']*'|[^\s,;}]+)'''
)


@contextmanager
def correlation_context(correlation_id: str | UUID | None) -> Iterator[None]:
    """Bind correlation to this context; restore it even when a block fails."""
    token = _correlation_id.set(correlation_id)
    try:
        yield
    finally:
        _correlation_id.reset(token)


class JsonFormatter(logging.Formatter):
    """Emit only approved fields; never append exception or stack contents."""

    def __init__(self, *, secrets: Sequence[str] = ()) -> None:
        super().__init__()
        self._secrets = tuple(sorted({value for value in secrets if value}, key=len, reverse=True))

    def _text(self, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, (str, UUID)):
            return _REDACTED
        text = str(value)
        for secret in self._secrets:
            text = text.replace(secret, _REDACTED)
        return _CREDENTIAL.sub(lambda match: f"{match.group(1)}={_REDACTED}", text)

    def format(self, record: logging.LogRecord) -> str:
        # Avoid repr/str on containers and arbitrary objects supplied as arguments.
        safe_args = isinstance(record.args, tuple) and all(
            type(value) in (str, int, float, bool, type(None)) for value in record.args
        )
        if isinstance(record.msg, str) and (not record.args or safe_args):
            message = record.getMessage()
        else:
            message = _REDACTED
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": self._text(record.levelname),
            "logger": self._text(record.name),
            "message": self._text(message),
            "component": self._text(getattr(record, "component", None)),
            "correlation_id": self._text(getattr(record, "correlation_id", _correlation_id.get())),
            "event": self._text(getattr(record, "event", None)),
        }
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(
    name: str = "orchestrator",
    *,
    stream: TextIO | None = None,
    level: int = logging.INFO,
    secrets: Sequence[str] = (),
) -> logging.Logger:
    """Configure one owned named logger. Call during startup, before workers run.

    Reconfiguration replaces this logger's handlers and redaction values.
    The root logger is never configured. The caller owns the supplied stream.
    """
    if not name or name == "root":
        raise ValueError("A non-root logger name is required")
    logger = logging.getLogger(name)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter(secrets=secrets))
    for previous in logger.handlers[:]:
        logger.removeHandler(previous)
        previous.close()
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger
