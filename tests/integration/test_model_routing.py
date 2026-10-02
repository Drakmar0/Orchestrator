"""A free remote call cannot resolve credentials before the route is audited."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from orchestrator.infrastructure.model_fabric.http_transport import HttpResponse
from orchestrator.infrastructure.model_fabric.remote_chat_provider import (
    RemoteChatTextProvider,
)
from orchestrator.model_fabric.contracts import (
    BillingMode,
    DataClassification,
    ModelDescriptor,
    ModelLocality,
    ModelMessage,
    ModelRequest,
    ModelRole,
    ModelSelection,
)
from orchestrator.model_fabric.routing_contracts import (
    CandidateAvailability,
    ConfiguredModelCandidate,
    RouteReason,
    RoutingConstraints,
)
from orchestrator.operational.contracts.common import SecretReference


NOW = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)
REMOTE = ModelSelection(provider_id="chosen-free", model_id="model-v2")


class Availability:
    def __init__(self, events):
        self.events = events

    def snapshot(self, selections):
        self.events.append("availability")
        return {
            selection: CandidateAvailability(
                selection=selection,
                available=True,
                observed_at=NOW - timedelta(seconds=1),
                expires_at=NOW + timedelta(minutes=1),
                nonbillable_verified_until=NOW + timedelta(days=1),
            )
            for selection in selections
        }


class RouteAudit:
    def __init__(self, events):
        self.events = events
        self.records = []

    def append(self, record):
        self.events.append("route")
        self.records.append(record)


class InvocationAudit:
    def __init__(self, events):
        self.events = events

    def append(self, record):
        self.events.append(record.status.value)


class Resolver:
    def __init__(self, events):
        self.events = events

    def resolve(self, _reference):
        self.events.append("resolve")
        return "token"


class Transport:
    def __init__(self, events):
        self.events = events

    def post_json(self, *_args, **_kwargs):
        self.events.append("http")
        return HttpResponse(
            200,
            b'{"choices":[{"message":{"role":"assistant","content":"answer"},"finish_reason":"stop"}]}',
        )


def test_routed_remote_public_call_audits_before_secret_and_http() -> None:
    from orchestrator.model_fabric.routing_service import ModelRoutingService

    events = []
    route_audit = RouteAudit(events)
    provider = RemoteChatTextProvider(
        provider_id="chosen-free",
        endpoint="https://api.example.test/v1/chat/completions",
        model_id="model-v2",
        credential_reference=SecretReference(provider="environment", key="token"),
        secret_resolver=Resolver(events),
        transport=Transport(events),
    )
    moments = iter(NOW + timedelta(seconds=i) for i in range(4))
    service = ModelRoutingService(
        registry={
            REMOTE: (
                ModelDescriptor(
                    provider_id="chosen-free", model_id="model-v2",
                    locality=ModelLocality.REMOTE, billing_mode=BillingMode.FREE,
                ),
                provider,
            )
        },
        ordered=(ConfiguredModelCandidate(selection=REMOTE, capability_ids=("text",)),),
        availability=Availability(events),
        route_audit=route_audit,
        invocation_audit=InvocationAudit(events),
        clock=lambda: next(moments),
    )
    response = service.invoke(
        ModelRequest(
            request_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
            messages=(ModelMessage(role=ModelRole.USER, content="hello"),),
            data_classification=DataClassification.PUBLIC,
        ),
        RoutingConstraints(
            required_capability_ids=("text",),
            allowed_localities=(ModelLocality.REMOTE,),
        ),
    )
    assert response.output_text == "answer"
    assert route_audit.records[0].reason is RouteReason.REMOTE_FREE_SELECTED
    assert events == ["availability", "route", "STARTED", "resolve", "http", "SUCCEEDED"]
