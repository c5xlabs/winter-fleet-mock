"""``POST /api/fleet/sign-ins/confirm``: every answer the ``sign_in_answer`` lever scripts, for a runner's credential
and for a host's, and the real credential gate in front of it."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from blizzard_mock.clock import FixedClock
from blizzard_mock.mock_hub.app import create_app

PATH = "/api/fleet/sign-ins/confirm"
PERSON = {"user_id": "u_ada"}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(clock=FixedClock(datetime(2026, 12, 25, tzinfo=UTC))))


def _host(client: TestClient) -> tuple[str, dict[str, str]]:
    added = client.post("/api/hosts", json={"name": "box"}).json()
    return added["host_id"], _bearer(added["token"])


def _hosted_runner(client: TestClient) -> tuple[str, dict[str, str]]:
    _, host = _host(client)
    runner = client.post("/api/fleet/host/runners", json={"name": "r1"}, headers=host).json()
    return runner["runner_id"], _bearer(runner["token"])


def _runner(client: TestClient) -> tuple[str, dict[str, str]]:
    runner = client.post("/api/runners", json={"name": "r1"}).json()
    return runner["runner_id"], _bearer(runner["token"])


Caller = Callable[[TestClient], tuple[str, dict[str, str]]]
CALLERS = pytest.mark.parametrize("credential", [_runner, _host], ids=["runner", "host"])


def _arm(client: TestClient, **payload: Any) -> None:
    assert "armed" in client.post("/_levers/sign_in_answer", json={"payload": payload}).json()


def _problem_type(resp: Any) -> str:
    assert resp.headers["content-type"].startswith("application/problem+json")
    return str(resp.json()["type"])


@CALLERS
def test_unscripted_it_confirms_the_person_with_a_tenant_wide_view(client: TestClient, credential: Caller) -> None:
    _, headers = credential(client)

    resp = client.post(PATH, json=PERSON, headers=headers)

    assert resp.status_code == 200
    assert resp.json() == {"username": "u_ada", "role": "guest", "verbs": ["fleet:view"]}


@CALLERS
def test_a_scripted_confirmation_names_the_role_and_sorted_verbs(client: TestClient, credential: Caller) -> None:
    _, headers = credential(client)
    _arm(client, answer="confirm", username="ada", role="contributor", verbs=["fleet:view", "chunk:control"])

    resp = client.post(PATH, json=PERSON, headers=headers)

    assert resp.status_code == 200
    assert resp.json() == {"username": "ada", "role": "contributor", "verbs": ["chunk:control", "fleet:view"]}


@CALLERS
def test_a_refused_person_is_sign_in_ended(client: TestClient, credential: Caller) -> None:
    _, headers = credential(client)
    _arm(client, answer="sign_in_ended")

    resp = client.post(PATH, json=PERSON, headers=headers)

    assert resp.status_code == 403
    assert _problem_type(resp) == "urn:blizzard:problem:sign-in-ended"
    assert resp.json()["instance"] == PATH


@CALLERS
def test_a_scripted_revoked_credential_is_refused_401(client: TestClient, credential: Caller) -> None:
    _, headers = credential(client)
    _arm(client, answer="credential_revoked")

    resp = client.post(PATH, json=PERSON, headers=headers)

    assert resp.status_code == 401
    assert _problem_type(resp) == "urn:blizzard:problem:authentication-revoked"


@pytest.mark.parametrize(("credential", "kind"), [(_runner, "runner"), (_host, "host")], ids=["runner", "host"])
def test_a_scripted_retired_credential_is_refused_403_never_sign_in_ended(
    client: TestClient, credential: Caller, kind: str
) -> None:
    caller_id, headers = credential(client)
    _arm(client, answer="credential_retired")

    resp = client.post(PATH, json=PERSON, headers=headers)

    assert resp.status_code == 403
    assert _problem_type(resp) == f"urn:blizzard:problem:{kind}-retired"
    assert caller_id in resp.json()["detail"]


@CALLERS
def test_a_late_answer_arrives_after_the_delay(client: TestClient, credential: Caller) -> None:
    _, headers = credential(client)
    _arm(client, answer="sign_in_ended", ms=300)

    started = time.monotonic()
    resp = client.post(PATH, json=PERSON, headers=headers)

    assert time.monotonic() - started >= 0.3
    assert resp.status_code == 403


@CALLERS
def test_a_silent_hub_holds_the_request_then_gives_no_answer(client: TestClient, credential: Caller) -> None:
    _, headers = credential(client)
    _arm(client, answer="silent", hold_s=0.3)

    started = time.monotonic()
    resp = client.post(PATH, json=PERSON, headers=headers)

    assert time.monotonic() - started >= 0.3
    assert resp.status_code == 504


@CALLERS
def test_a_one_shot_silent_hub_still_holds_the_request_then_lifts(client: TestClient, credential: Caller) -> None:
    _, headers = credential(client)
    resp = client.post("/_levers/sign_in_answer", json={"payload": {"answer": "silent", "hold_s": 0.3}, "remaining": 1})
    assert "armed" in resp.json()

    started = time.monotonic()
    held = client.post(PATH, json=PERSON, headers=headers)

    assert time.monotonic() - started >= 0.3
    assert held.status_code == 504
    assert client.post(PATH, json=PERSON, headers=headers).status_code == 200


@CALLERS
def test_clearing_the_lever_releases_a_held_request(client: TestClient, credential: Caller) -> None:
    _, headers = credential(client)
    _arm(client, answer="silent", hold_s=30)
    answers: list[int] = []
    waiting = threading.Thread(
        target=lambda: answers.append(client.post(PATH, json=PERSON, headers=headers).status_code)
    )

    started = time.monotonic()
    waiting.start()
    time.sleep(0.2)
    client.delete("/_levers/sign_in_answer")
    waiting.join(timeout=5)

    assert answers == [504]
    assert time.monotonic() - started < 5


@CALLERS
def test_a_hub_without_the_route_answers_404_before_reading_the_credential(
    client: TestClient, credential: Caller
) -> None:
    _, headers = credential(client)
    _arm(client, answer="absent")

    assert client.post(PATH, json=PERSON, headers=headers).json() == {"detail": "Not Found"}
    resp = client.post(PATH, json=PERSON)
    assert resp.status_code == 404


@pytest.mark.parametrize("narrowing", [{"caller": "rn_x"}, {"user_id": "u_ada"}])
def test_an_absent_hub_cannot_be_narrowed(client: TestClient, narrowing: dict[str, str]) -> None:
    resp = client.post("/_levers/sign_in_answer", json={"payload": {"answer": "absent", **narrowing}})

    assert "armed" not in resp.json()
    assert client.post(PATH, json=PERSON).status_code == 401


@CALLERS
def test_a_script_narrowed_to_another_caller_or_person_leaves_this_one_confirmed(
    client: TestClient, credential: Caller
) -> None:
    caller_id, headers = credential(client)
    _arm(client, answer="sign_in_ended", caller="someone-else")
    assert client.post(PATH, json=PERSON, headers=headers).status_code == 200

    _arm(client, answer="sign_in_ended", user_id="u_other")
    assert client.post(PATH, json=PERSON, headers=headers).status_code == 200

    _arm(client, answer="sign_in_ended", caller=caller_id, user_id="u_ada")
    assert client.post(PATH, json=PERSON, headers=headers).status_code == 403


def test_the_real_gate_refuses_a_missing_or_unknown_credential_401(client: TestClient) -> None:
    assert client.post(PATH, json=PERSON).status_code == 401
    resp = client.post(PATH, json=PERSON, headers=_bearer("nobody"))
    assert resp.status_code == 401
    assert _problem_type(resp) == "urn:blizzard:problem:authentication-unresolved"


def test_the_real_gate_refuses_a_rotated_runner_token_as_revoked(client: TestClient) -> None:
    runner_id, headers = _runner(client)
    assert client.post(f"/api/runners/{runner_id}/enrollments").status_code == 201

    resp = client.post(PATH, json=PERSON, headers=headers)

    assert resp.status_code == 401
    assert _problem_type(resp) == "urn:blizzard:problem:authentication-revoked"


def test_the_real_gate_refuses_a_retired_runner_as_revoked(client: TestClient) -> None:
    _, host = _host(client)
    runner = client.post("/api/fleet/host/runners", json={"name": "r1"}, headers=host).json()
    retire = client.post(f"/api/fleet/host/runners/{runner['runner_id']}/retire", json={}, headers=host)
    assert retire.status_code == 200

    resp = client.post(PATH, json=PERSON, headers=_bearer(runner["token"]))

    # Retiring revokes the runner's token, so the gate answers 401 before any retired check.
    assert resp.status_code == 401
    assert _problem_type(resp) == "urn:blizzard:problem:authentication-revoked"


def test_a_runner_under_a_host_is_answered_as_itself(client: TestClient) -> None:
    runner_id, headers = _hosted_runner(client)
    _arm(client, answer="sign_in_ended", caller=runner_id)

    assert client.post(PATH, json=PERSON, headers=headers).status_code == 403
