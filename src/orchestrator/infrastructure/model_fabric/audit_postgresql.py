"""Durable append-only invocation facts with one short transaction per fact."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Table,
    Uuid,
    insert,
)
from sqlalchemy.orm import Session

from orchestrator.model_fabric.contracts import (
    ModelErrorCode,
    ModelInvocationError,
    ModelInvocationRecord,
)


MODEL_AUDIT_METADATA = MetaData()
model_invocation_records = Table(
    "model_invocation_records",
    MODEL_AUDIT_METADATA,
    Column("request_id", Uuid(), nullable=False),
    Column("sequence", SmallInteger(), nullable=False),
    Column("status", String(16), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("provider_id", String(), nullable=False),
    Column("model_id", String(), nullable=False),
    Column("locality", String(8)),
    Column("data_classification", String(8), nullable=False),
    Column("reported_version", String()),
    Column("error_code", String(40)),
    Column("input_tokens", Integer()),
    Column("output_tokens", Integer()),
    Column("total_tokens", Integer()),
    Column("cost_source", String(24), nullable=False),
    Column("cost_amount", Numeric(asdecimal=True)),
    Column("cost_currency", String(3)),
    PrimaryKeyConstraint("request_id", "sequence"),
    CheckConstraint(
        "(sequence = 0 AND status IN ('DENIED', 'STARTED')) OR "
        "(sequence = 1 AND status IN ('SUCCEEDED', 'FAILED'))",
        name="ck_model_invocation_sequence_status",
    ),
    CheckConstraint(
        "(status IN ('DENIED', 'FAILED') AND error_code IS NOT NULL) OR "
        "(status IN ('STARTED', 'SUCCEEDED') AND error_code IS NULL)",
        name="ck_model_invocation_error_code",
    ),
)


class PostgreSQLModelAudit:
    """Every append commits before returning; no transaction spans inference."""

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    def append(self, record: ModelInvocationRecord) -> None:
        session: Session | None = None
        failed = False
        try:
            session = self._session_factory()
            session.execute(
                insert(model_invocation_records).values(
                    request_id=record.request_id,
                    sequence=record.sequence,
                    status=record.status.value,
                    occurred_at=record.occurred_at,
                    provider_id=record.selection.provider_id,
                    model_id=record.selection.model_id,
                    locality=record.locality.value if record.locality else None,
                    data_classification=record.data_classification.value,
                    reported_version=record.reported_version,
                    error_code=record.error_code.value if record.error_code else None,
                    input_tokens=record.usage.input_tokens,
                    output_tokens=record.usage.output_tokens,
                    total_tokens=record.usage.total_tokens,
                    cost_source=record.cost.source.value,
                    cost_amount=record.cost.amount,
                    cost_currency=record.cost.currency,
                )
            )
            session.commit()
        except Exception:
            failed = True
            if session is not None:
                try:
                    session.rollback()
                except Exception:
                    pass
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    failed = True
        if failed:
            raise ModelInvocationError(ModelErrorCode.AUDIT_FAILURE) from None
