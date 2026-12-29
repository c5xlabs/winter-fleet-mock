"""Step credentials are scripted per chunk, behind a live runner route."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from blizzard_mock.clock import FixedClock
from blizzard_mock.mock_hub.app import create_app


def _claim(client: TestClient) -> tuple[str, str]:
    client.post("/_levers/fleet_flags", json={"payload": {"agent-access": True}}).raise_for_status()
    runner = client.post("/api/runners", json={"name": "owner"}).json()
    client.headers["Authorization"] = f"Bearer {runner['token']}"
    client.post(
        "/api/fleet/runners",
        json={"workspace_id": "w", "capabilities": [{"harness_id": "claude_code", "default": True}]},
    ).raise_for_status()
    chunk = client.post("/_seed/chunk", json={"entry": "b", "nodes": {"b": {"executor": "runner"}}}).json()["chunk_id"]
    claim = client.post("/api/fleet/routes", json={"chunk_id": chunk, "workspace_id": "w", "environment_ids": ["e"]})
    assert claim.status_code == 201, claim.text
    return chunk, claim.json()["route_token"]


def test_issue_reissue_and_renew_after_lapse() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    clock = FixedClock(now)
    client = TestClient(create_app(clock=clock))
    chunk, route = _claim(client)
    path = f"/api/fleet/chunks/{chunk}/hub-access"
    client.post("/_levers/hub_access", json={"chunk_id": chunk, "payload": {"answer": "granted"}})
    body = {"route_token": route}
    premature = client.post(f"{path}/renewals", json=body)
    assert premature.status_code == 404
    assert premature.json()["type"] == "urn:blizzard:problem:no-hub-access"
    issued = client.post(path, json=body).json()
    assert re.fullmatch(r"wfw_[a-zA-Z0-9]{49}", issued["token"])
    assert issued["tenant_id"] == client.get("/api/fleet/identity").json()["tenant_id"]
    assert issued["hub_url"] == "http://testserver"
    assert datetime.fromisoformat(issued["expires_at"]) == now + timedelta(minutes=15)
    first = {"Authorization": f"Bearer {issued['token']}"}
    identity = client.get("/api/me", headers=first).json()
    assert identity["user_id"] == f"agent:{chunk}"
    assert not identity["hub_admin"]
    assert [t["tenant_id"] for t in identity["tenants"]] == [issued["tenant_id"]]
    assert issued["token"] not in client.get("/_captured").text
    replacement = client.post(path, json=body).json()["token"]
    current = {"Authorization": f"Bearer {replacement}"}
    assert client.get("/api/me", headers=first).status_code == 401
    assert client.get("/api/me", headers=current).status_code == 200
    clock.tick(960)
    expired = client.get("/api/me", headers=current)
    assert expired.status_code == 401
    assert expired.json()["type"] == "urn:blizzard:problem:step-ended"
    assert expired.json()["detail"] == "step-ended"
    renewed = client.post(f"{path}/renewals", json=body)
    assert renewed.json() == {"expires_at": (now + timedelta(minutes=31)).isoformat()}
    assert client.get("/api/me", headers=current).json()["user_id"] == identity["user_id"]
    assert client.get("/api/me", headers=first).status_code == 401
    client.post("/_levers/fleet_flags", json={"payload": {"agent-access": False}}).raise_for_status()
    assert client.get("/api/me", headers=current).status_code == 401
    for endpoint in (path, f"{path}/renewals"):
        disabled = client.post(endpoint, json=body)
        assert disabled.status_code == 404
        assert disabled.json()["type"] == "urn:blizzard:problem:flag-off"


def test_step_role_requires_both_tenant_spellings_to_agree_with_the_grant() -> None:
    client = TestClient(create_app())
    chunk, route = _claim(client)
    client.post("/_levers/hub_access", json={"chunk_id": chunk, "payload": {"answer": "granted"}})
    grant = client.post(f"/api/fleet/chunks/{chunk}/hub-access", json={"route_token": route}).json()
    client.headers["Authorization"] = f"Bearer {grant['token']}"
    for current, other in (("X-Winter-Tenant", "X-Blizzard-Tenant"), ("X-Blizzard-Tenant", "X-Winter-Tenant")):
        assert client.get("/api/me", headers={current: grant["tenant_id"]}).json()["role"] == "pending"
        assert client.get("/api/me", headers={current: "foreign"}).json()["role"] is None
        headers = {current: grant["tenant_id"], other: "foreign"}
        assert client.get("/api/me", headers=headers).json()["role"] is None


@pytest.mark.parametrize("suffix", ["", "/renewals"])
def test_access_requires_current_runner_and_route(suffix: str) -> None:
    client = TestClient(create_app())
    chunk, route = _claim(client)
    path = f"/api/fleet/chunks/{chunk}/hub-access{suffix}"
    client.post("/_levers/hub_access", json={"chunk_id": chunk, "payload": {"answer": "granted"}})
    assert client.post(path, json={}).status_code == 422
    other = client.post("/api/runners", json={"name": "other"}).json()
    stale = client.post(path, json={"route_token": "stale"})
    foreign = client.post(path, json={"route_token": route}, headers={"Authorization": f"Bearer {other['token']}"})
    for response in (stale, foreign):
        assert response.status_code == 409
        assert response.json()["type"] == "urn:blizzard:problem:route-lost"
    del client.headers["Authorization"]
    assert client.post(path, json={"route_token": route}).status_code == 401


@pytest.mark.parametrize("suffix", ["", "/renewals"])
@pytest.mark.parametrize(("answer", "status"), [("no-hub-access", 404), ("person-left", 409), ("route-lost", 409)])
def test_scripted_refusal_expires_to_flag_off(suffix: str, answer: str, status: int) -> None:
    client = TestClient(create_app())
    chunk, route = _claim(client)
    path = f"/api/fleet/chunks/{chunk}/hub-access{suffix}"
    client.post("/_levers/hub_access", json={"chunk_id": chunk, "remaining": 1, "payload": {"answer": answer}})
    response = client.post(path, json={"route_token": route})
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["type"] == f"urn:blizzard:problem:{answer}"
    assert response.json()["instance"] == path
    disabled = client.post(path, json={"route_token": route})
    assert disabled.status_code == 404
    assert disabled.json()["type"] == "urn:blizzard:problem:flag-off"
    assert disabled.json()["flag"] == "agent-access"
