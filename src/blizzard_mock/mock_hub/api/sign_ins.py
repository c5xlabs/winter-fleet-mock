"""``POST /api/fleet/sign-ins/confirm`` — a runner or host asks whether a person may still be signed in there.

Either credential reaches it, and the real gate refuses it as elsewhere: a missing, unknown or revoked token ``401``,
a retired runner's or host's ``403``. Past the gate the ``sign_in_answer`` lever decides the answer
(``domain.sign_ins``).
"""

from __future__ import annotations

import asyncio
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from blizzard_mock.levers import Lever
from blizzard_mock.mock_hub.api.deps import (
    DependencyRefusal,
    SignInConfirmBody,
    authentication_refusal,
    get_service,
    named_tenant,
    presented_bearer,
)
from blizzard_mock.mock_hub.domain.levers import HubLever
from blizzard_mock.mock_hub.domain.service import (
    ForeignTenantNamed,
    HostRetiredError,
    MockHubService,
    RunnerRetired,
    UnresolvableHost,
    UnresolvableRunner,
)
from blizzard_mock.mock_hub.domain.sign_ins import SIGN_IN_ENDED, UNSCRIPTED, SignInAnswer, SignInScript
from blizzard_mock.mock_hub.domain.wire import SignInConfirmation

sign_in_router = APIRouter(prefix="/api/fleet/sign-ins", tags=["hub"])

_POLL_S = 0.05


class SignInCaller:
    """The runner or host a confirm call's credential names."""

    def __init__(self, kind: str, caller_id: str) -> None:
        self.kind = kind
        self.caller_id = caller_id


def _resolve_caller(request: Request, service: MockHubService) -> SignInCaller:
    token = presented_bearer(request)
    try:
        runner_id = service.principal(token)
    except UnresolvableRunner as runner_refusal:
        try:
            host_id = service.host_principal(token)
        except UnresolvableHost as host_refusal:
            reasons = (str(runner_refusal), str(host_refusal))
            revoked = next((r for r in reasons if "revoked" in r), None)
            raise authentication_refusal(revoked or str(runner_refusal)) from host_refusal
        except HostRetiredError as exc:
            raise DependencyRefusal(403, str(exc), "host-retired", "Host retired") from exc
        try:
            service.refuse_foreign_host_tenant(host_id, named_tenant(request))
        except ForeignTenantNamed as exc:
            raise DependencyRefusal(400, str(exc), "tenant-credential-mismatch", "Tenant credential mismatch") from exc
        return SignInCaller("host", host_id)
    try:
        service.refuse_retired_runner(runner_id, action="sign-in confirmation")
    except RunnerRetired as exc:
        raise DependencyRefusal(403, str(exc), "runner-retired", "Runner retired") from exc
    try:
        service.refuse_foreign_tenant(runner_id, named_tenant(request))
    except ForeignTenantNamed as exc:
        raise DependencyRefusal(400, str(exc), "tenant-credential-mismatch", "Tenant credential mismatch") from exc
    return SignInCaller("runner", runner_id)


def _armed(service: MockHubService) -> tuple[Lever | None, SignInScript]:
    lever = service.levers.find(HubLever.SIGN_IN_ANSWER, None)
    if lever is None:
        return None, UNSCRIPTED
    return lever, SignInScript.model_validate(lever.payload)


async def _held_until_cleared(service: MockHubService, lever: Lever, hold_s: float, *, spent: bool) -> None:
    """Hold until ``hold_s`` passes or the lever is cleared. A ``spent`` one-shot lever is already gone, so only
    ``hold_s`` ends its hold."""
    deadline = time.monotonic() + hold_s
    while time.monotonic() < deadline and (spent or service.levers.find(HubLever.SIGN_IN_ANSWER, None) is lever):
        await asyncio.sleep(_POLL_S)


@sign_in_router.post("/confirm", response_model=SignInConfirmation)
async def confirm_sign_in(
    body: SignInConfirmBody, request: Request, service: Annotated[MockHubService, Depends(get_service)]
) -> Response | SignInConfirmation:
    lever, script = _armed(service)
    if lever is not None and script.answer is SignInAnswer.ABSENT:
        service.levers.consume(lever)
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    caller = _resolve_caller(request, service)
    if lever is None or not script.applies_to(caller.caller_id, body.user_id):
        return _confirmation(UNSCRIPTED, body.user_id)
    service.levers.consume(lever)
    spent = service.levers.find(HubLever.SIGN_IN_ANSWER, None) is not lever
    if script.ms:
        await asyncio.sleep(script.ms / 1000.0)
    match script.answer:
        case SignInAnswer.SILENT:
            await _held_until_cleared(service, lever, script.hold_s, spent=spent)
            return JSONResponse(status_code=504, content={"detail": "the hub gave no answer"})
        case SignInAnswer.SIGN_IN_ENDED:
            return JSONResponse(
                status_code=403,
                media_type="application/problem+json",
                content={
                    "type": f"urn:blizzard:problem:{SIGN_IN_ENDED}",
                    "title": "Sign-in ended",
                    "detail": f"user {body.user_id} may no longer be signed in here",
                    "instance": request.url.path,
                    "status": 403,
                },
            )
        case SignInAnswer.CREDENTIAL_REVOKED:
            raise authentication_refusal("bearer token has been revoked")
        case SignInAnswer.CREDENTIAL_RETIRED:
            raise DependencyRefusal(
                403,
                f"{caller.kind} {caller.caller_id} is retired",
                f"{caller.kind}-retired",
                f"{caller.kind.capitalize()} retired",
            )
        case SignInAnswer.CONFIRM | SignInAnswer.ABSENT:
            return _confirmation(script, body.user_id)


def _confirmation(script: SignInScript, user_id: str) -> SignInConfirmation:
    return SignInConfirmation(username=script.username or user_id, role=script.role, verbs=sorted(script.verbs))
