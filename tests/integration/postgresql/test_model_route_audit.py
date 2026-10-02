"""Real PostgreSQL proves route decisions survive and request IDs are unique."""

from datetime import datetime, timezone
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from orchestrator.model_fabric.contracts import (
    DataClassification,
    ModelErrorCode,
    ModelInvocationError,
    ModelSelection,
)
from orchestrator.model_fabric.routing_contracts import ModelRouteRecord, RouteReason


@pytest.mark.postgres_integration
def test_route_audit_persists_one_row_and_rejects_duplicate(isolated_v02b_database) -> None:
    from orchestrator.infrastructure.model_fabric.routing_audit_postgresql import (
        PostgreSQLModelRouteAudit,
        model_route_records,
    )

    assert isolated_v02b_database.current_revision() == ("0005_v02b_model_routes",)
    audit = PostgreSQLModelRouteAudit(
        sessionmaker(bind=isolated_v02b_database.engine)
    )
    route = ModelRouteRecord(
        request_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
        occurred_at=datetime(2026, 10, 1, 12, tzinfo=timezone.utc),
        data_classification=DataClassification.PUBLIC,
        selection=ModelSelection(provider_id="ollama", model_id="qwen"),
        reason=RouteReason.LOCAL_SELECTED,
    )
    audit.append(route)
    with pytest.raises(ModelInvocationError) as failure:
        audit.append(route)
    assert failure.value.code is ModelErrorCode.AUDIT_FAILURE
    with isolated_v02b_database.connect() as connection:
        rows = connection.execute(
            select(
                model_route_records.c.provider_id,
                model_route_records.c.model_id,
                model_route_records.c.reason,
            )
        ).all()
    assert rows == [("ollama", "qwen", "LOCAL_SELECTED")]
