"""A mock runner driving an in-process mock hub that has its ``sentinels`` fleet flag on."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from blizzard_mock.clock import Clock, FixedClock
from blizzard_mock.mock_hub.app import create_app as create_hub_app
from blizzard_mock.mock_runner.app import create_app as create_runner_app
from blizzard_mock.mock_runner.internal.httpx_gateway import HttpxHubGateway

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def set_flag(hub: TestClient, *, on: bool) -> None:
    hub.post("/_levers/fleet_flags", json={"payload": {"sentinels": on}}).raise_for_status()


def add_driver(hub: TestClient, *, clock: Clock, tenant_id: str | None = None) -> TestClient:
    """A mock runner added at ``hub``, not yet registered."""
    token = hub.post("/_seed/runners", json={"tenant_id": tenant_id}).json()["token"]
    gateway = HttpxHubGateway(TestClient(cast("FastAPI", hub.app)), token=token)
    return TestClient(create_runner_app(gateway=gateway, clock=clock))


def sentinel_stack(clock: Clock | None = None) -> tuple[TestClient, TestClient]:
    clock = clock or FixedClock(NOW)
    hub = TestClient(create_hub_app(clock=clock))
    set_flag(hub, on=True)
    return hub, add_driver(hub, clock=clock)


def seed_sentinel(hub: TestClient, **spec: Any) -> dict[str, Any]:
    response = hub.post("/_seed/sentinels", json=spec)
    assert response.status_code == 201, response.text
    return response.json()


def drive(runner: TestClient, verb: str, **body: Any) -> dict[str, Any]:
    response = runner.post(f"/_drive/{verb}", json=body)
    assert response.status_code == 200, response.text
    return response.json()
