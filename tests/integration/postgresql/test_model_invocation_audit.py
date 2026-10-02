"""Real PostgreSQL durability and uniqueness for V0.2-A audit facts."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from orchestrator.infrastructure.model_fabric.audit_postgresql import (
    PostgreSQLModelAudit,
    model_invocation_records,
)
from orchestrator.model_fabric.contracts import (
    DataClassification,
    ModelInvocationError,
    ModelInvocationRecord,
    ModelInvocationStatus,
    ModelLocality,
    ModelSelection,
)


REQUEST_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
NOW = datetime(2026, 9, 30, 12, 0, tzinfo=timezone.utc)


@pytest.mark.postgres_integration
def test_real_postgresql_keeps_start_and_terminal_and_rejects_duplicate(
    isolated_v02a_database,
) -> None:
    assert isolated_v02a_database.current_revision() == (
        "0004_v02a_model_invocations",
    )
    audit = PostgreSQLModelAudit(
        sessionmaker(bind=isolated_v02a_database.engine),
    )
    base = dict(
        request_id=REQUEST_ID,
        selection=ModelSelection(provider_id="local", model_id="qwen"),
        locality=ModelLocality.LOCAL,
        data_classification=DataClassification.PUBLIC,
    )
    start = ModelInvocationRecord(
        **base,
        sequence=0,
        status=ModelInvocationStatus.STARTED,
        occurred_at=NOW,
    )
    terminal = ModelInvocationRecord(
        **base,
        sequence=1,
        status=ModelInvocationStatus.SUCCEEDED,
        occurred_at=NOW + timedelta(seconds=1),
    )

    audit.append(start)
    with pytest.raises(ModelInvocationError) as duplicate:
        audit.append(start)
    assert duplicate.value.code.value == "AUDIT_FAILURE"
    audit.append(terminal)
    with isolated_v02a_database.connect() as connection:
        rows = connection.execute(
            select(
                model_invocation_records.c.sequence,
                model_invocation_records.c.status,
            ).order_by(model_invocation_records.c.sequence)
        ).all()
    assert rows == [(0, "STARTED"), (1, "SUCCEEDED")]
