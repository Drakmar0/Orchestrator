"""Append-only, metadata-only routing decisions in short transactions."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Uuid,
    insert,
)
from sqlalchemy.orm import Session

from orchestrator.model_fabric.contracts import ModelErrorCode, ModelInvocationError
from orchestrator.model_fabric.routing_contracts import ModelRouteRecord


MODEL_ROUTE_METADATA = MetaData()
model_route_records = Table(
    "model_route_records",
    MODEL_ROUTE_METADATA,
    Column("request_id", Uuid(), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("data_classification", String(8), nullable=False),
    Column("provider_id", String()),
    Column("model_id", String()),
    Column("reason", String(32), nullable=False),
    PrimaryKeyConstraint("request_id"),
    CheckConstraint(
        "(reason IN ('LOCAL_SELECTED', 'REMOTE_FREE_SELECTED') "
        "AND provider_id IS NOT NULL AND model_id IS NOT NULL) OR "
        "(reason NOT IN ('LOCAL_SELECTED', 'REMOTE_FREE_SELECTED') "
        "AND provider_id IS NULL AND model_id IS NULL)",
        name="ck_model_route_selection_reason",
    ),
)


class PostgreSQLModelRouteAudit:
    """Commit the decision before any provider can receive a request."""

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    def append(self, record: ModelRouteRecord) -> None:
        session: Session | None = None
        failed = False
        try:
            session = self._session_factory()
            session.execute(
                insert(model_route_records).values(
                    request_id=record.request_id,
                    occurred_at=record.occurred_at,
                    data_classification=record.data_classification.value,
                    provider_id=(
                        record.selection.provider_id if record.selection else None
                    ),
                    model_id=(record.selection.model_id if record.selection else None),
                    reason=record.reason.value,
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
