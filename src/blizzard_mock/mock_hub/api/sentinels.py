"""``/api/fleet/sentinels``: a runner takes a sentinel's seat, keeps its lease, is handed each wake, and gives the seat
up. Every route is refused while the ``sentinels`` fleet flag is off, and each refusal is a ``SentinelRefusal``."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from blizzard_mock.mock_hub.api.deps import (
    LeaseVersionBody,
    SentinelClosedBody,
    SentinelEndBody,
    SentinelStartedBody,
    SentinelTakeBody,
    SentinelTurnsBody,
    fleet_tenant_bound,
    get_principal,
    get_service,
    require_active_runner,
)
from blizzard_mock.mock_hub.domain.service import MockHubService
from blizzard_mock.mock_hub.domain.state import RunnerCapability
from blizzard_mock.mock_hub.domain.wire import (
    SentinelClosedResponse,
    SentinelRenewalResponse,
    SentinelStartedResponse,
    SentinelTakeResponse,
    SentinelTurnsResponse,
)

Principal = Annotated[str, Depends(get_principal)]
Service = Annotated[MockHubService, Depends(get_service)]


def _sentinels_on(service: Service) -> None:
    service.require_sentinels()


sentinel_router = APIRouter(
    prefix="/api/fleet/sentinels",
    tags=["hub"],
    dependencies=[Depends(require_active_runner), Depends(fleet_tenant_bound), Depends(_sentinels_on)],
)


@sentinel_router.post("/take")
def take_sentinel(
    body: SentinelTakeBody, request: Request, runner_id: Principal, service: Service
) -> SentinelTakeResponse:
    return service.sentinels.take(
        service.calling_runner(runner_id),
        harnesses=[
            RunnerCapability(
                harness_id=c.harness_id,
                version=c.version,
                tiers=tuple(c.tiers),
                supported_models=tuple(c.supported_models),
                default=c.default,
                available=c.available,
            )
            for c in body.harnesses
        ],
        counted_free=body.counted_free,
        hub_url=str(request.base_url).rstrip("/"),
    )


@sentinel_router.post("/conversations/{conversation_id}/renewals")
def renew_conversation(
    conversation_id: str, body: LeaseVersionBody, runner_id: Principal, service: Service
) -> SentinelRenewalResponse:
    return service.sentinels.renew(conversation_id, runner_id=runner_id, version=body.version)


@sentinel_router.post("/conversations/{conversation_id}/wakes/{wake_id}/started")
def start_wake(
    conversation_id: str, wake_id: str, body: SentinelStartedBody, runner_id: Principal, service: Service
) -> SentinelStartedResponse:
    return service.sentinels.started(
        conversation_id, wake_id=wake_id, runner_id=runner_id, version=body.version, session_id=body.session_id
    )


@sentinel_router.post("/conversations/{conversation_id}/wakes/{wake_id}/closed")
def close_wake(
    conversation_id: str, wake_id: str, body: SentinelClosedBody, runner_id: Principal, service: Service
) -> SentinelClosedResponse:
    return service.sentinels.closed(
        conversation_id,
        wake_id=wake_id,
        runner_id=runner_id,
        version=body.version,
        outcome=body.outcome,
        notes_revision=body.notes_revision,
    )


@sentinel_router.post("/conversations/{conversation_id}/turns")
def ship_turns(
    conversation_id: str, body: SentinelTurnsBody, runner_id: Principal, service: Service
) -> SentinelTurnsResponse:
    return service.sentinels.ship_turns(
        conversation_id,
        runner_id=runner_id,
        from_seq=body.from_seq,
        turns=[turn.model_dump(mode="json") for turn in body.turns],
        context_tokens=body.context_tokens,
    )


@sentinel_router.post("/conversations/{conversation_id}/end", status_code=204)
def end_conversation(conversation_id: str, body: SentinelEndBody, runner_id: Principal, service: Service) -> None:
    service.sentinels.end(
        conversation_id, runner_id=runner_id, version=body.version, cause=body.cause, detail=body.detail
    )
