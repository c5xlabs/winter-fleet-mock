"""The mock runner takes a sentinel's seat at the mock hub, is handed its wakes, and gives the seat up."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from blizzard_mock.clock import FixedClock
from tests.support.sentinels import NOW, add_driver, drive, seed_sentinel, sentinel_stack, set_flag

_TENANT = [{"serves": "tenant"}]


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW)


@pytest.fixture
def stack(clock: FixedClock) -> tuple[TestClient, TestClient]:
    """A registered runner serving the tenant's sentinels."""
    hub, runner = sentinel_stack(clock)
    drive(runner, "register", sentinels=_TENANT)
    return hub, runner


def _take(runner: TestClient, **body: Any) -> dict[str, Any]:
    """The conversation taken, as its id alone names it to the later verbs."""
    taken = drive(runner, "take-sentinel", **body)
    assert taken["status"] == 200, taken
    conversation = taken["response"]["conversation"]
    assert conversation is not None, taken
    return conversation


def _waiting(runner: TestClient, **body: Any) -> dict[str, str]:
    """Why each seat waits, by the sentinel's name, when nothing is offered."""
    answer = drive(runner, "take-sentinel", **body)["response"]
    assert answer["conversation"] is None
    return {w["sentinel"]: w["reason"] for w in answer["waiting"]}


def _states(hub: TestClient, sentinel_id: str) -> list[tuple[str, str | None]]:
    return [(w["state"], w["outcome"]) for w in hub.get(f"/_seed/sentinels/{sentinel_id}").json()["wakes"]]


def _refused(answer: dict[str, Any], status: int, kind: str) -> None:
    assert (answer["status"], answer["response"]["type"]) == (status, f"urn:blizzard:problem:{kind}"), answer


def test_a_runner_takes_a_seat_works_its_queue_and_gives_it_up(
    stack: tuple[TestClient, TestClient], clock: FixedClock
) -> None:
    hub, runner = stack
    seeded = seed_sentinel(hub, name="watcher", instructions="Watch.", event_time_limit_seconds=60, wakes=[{}, {}])
    taken = _take(runner)
    held = {"conversation_id": taken["conversation_id"]}
    assert taken["conversation_id"].startswith("snc_") and taken["hub_access"] is None
    assert taken["lease"] == {"version": 1, "expires_at": (NOW + timedelta(seconds=120)).isoformat()}
    assert taken["sentinel"] == {"id": seeded["sentinel_id"], "name": "watcher", "project": None}
    assert (taken["wake"]["wake_id"], taken["wake"]["queued_behind"]) == (seeded["wake_ids"][0], 1)

    limit = {"limit_at": (NOW + timedelta(seconds=60)).isoformat()}
    assert drive(runner, "start-wake", **held)["response"] == limit
    clock.tick(30)
    assert drive(runner, "start-wake", **held)["response"] == limit
    renewed = drive(runner, "renew-conversation", **held)["response"]
    assert renewed == {"expires_at": (NOW + timedelta(seconds=150)).isoformat()}

    followed = drive(runner, "close-wake", **held)["response"]
    assert (followed["next"]["wake_id"], followed["stop"]) == (seeded["wake_ids"][1], None)
    again = drive(runner, "close-wake", **held, wake_id=seeded["wake_ids"][0])["response"]
    assert again == followed
    drive(runner, "start-wake", **held)
    assert drive(runner, "close-wake", **held)["response"] == {"next": None, "stop": "queue-empty"}

    assert drive(runner, "end-conversation", **held)["status"] == 204
    assert drive(runner, "end-conversation", **held)["status"] == 204
    _refused(drive(runner, "end-conversation", **held, cause="rotated"), 409, "lease-lost")
    _refused(drive(runner, "renew-conversation", **held), 409, "lease-lost")
    assert _states(hub, seeded["sentinel_id"]) == [("closed", "finished")] * 2
    hub.post(f"/_seed/sentinels/{seeded['sentinel_id']}/wakes", json={}).raise_for_status()
    assert _take(runner)["lease"]["version"] == 2


def test_calls_the_runner_may_not_make_are_refused(stack: tuple[TestClient, TestClient], clock: FixedClock) -> None:
    hub, runner = stack
    seed_sentinel(hub, wakes=[{}])
    held = {"conversation_id": _take(runner)["conversation_id"]}
    _refused(drive(runner, "close-wake", **held), 409, "wake-not-in-hand")
    _refused(drive(runner, "start-wake", **held, wake_id="wk_other"), 409, "wake-not-in-hand")
    for verb in ("renew-conversation", "start-wake", "close-wake", "end-conversation"):
        _refused(drive(runner, verb, **held, version=7), 409, "lease-lost")
    _refused(drive(runner, "renew-conversation", conversation_id="snc_none", version=1), 404, "conversation-not-found")
    other = add_driver(hub, clock=clock)
    _refused(drive(other, "renew-conversation", **held, version=1), 404, "conversation-not-found")
    assert drive(other, "renew-conversation", **held)["drove"] is False


@pytest.mark.parametrize(("started", "state"), [(True, ("closed", "runner-lost")), (False, ("queued", None))])
def test_an_expired_lease_closes_a_started_wake_and_requeues_an_offered_one(
    stack: tuple[TestClient, TestClient], clock: FixedClock, started: bool, state: tuple[str, str | None]
) -> None:
    hub, runner = stack
    seeded = seed_sentinel(hub, wakes=[{}, {}])
    held = {"conversation_id": _take(runner)["conversation_id"]}
    if started:
        drive(runner, "start-wake", **held)
    clock.tick(120)
    for verb in ("renew-conversation", "start-wake", "close-wake", "end-conversation"):
        _refused(drive(runner, verb, **held), 409, "lease-lost")
    assert _states(hub, seeded["sentinel_id"]) == [state, ("queued", None)]
    assert _take(runner)["wake"]["wake_id"] == seeded["wake_ids"][1 if started else 0]


@pytest.mark.parametrize(
    ("cause", "outcome"),
    [
        ("start-failed", "runner-lost"),
        ("time-limit", "time-limit"),
        ("usage-limit", "usage-limit"),
        ("removed", "removed"),
        ("paused", "runner-lost"),
    ],
)
def test_ending_with_a_started_wake_closes_it_with_what_cut_it_short(
    stack: tuple[TestClient, TestClient], cause: str, outcome: str
) -> None:
    hub, runner = stack
    seeded = seed_sentinel(hub, wakes=[{}, {}])
    held = {"conversation_id": _take(runner)["conversation_id"]}
    drive(runner, "start-wake", **held)
    assert drive(runner, "end-conversation", **held, cause=cause)["status"] == 204
    assert _states(hub, seeded["sentinel_id"]) == [("closed", outcome), ("queued", None)]
    _take(runner)


def test_a_failed_start_holds_the_runner_off_for_twice_as_long_each_time_until_a_start(
    stack: tuple[TestClient, TestClient], clock: FixedClock
) -> None:
    hub, runner = stack
    seeded = seed_sentinel(hub, name="watcher", wakes=[{}, {}])
    for minutes in (1, 2, 4, 8, 16, 30, 30):
        taken = _take(runner)
        assert taken["wake"]["wake_id"] == seeded["wake_ids"][0]
        drive(runner, "end-conversation", conversation_id=taken["conversation_id"], cause="start-failed")
        clock.tick(minutes * 60 - 1)
        assert _waiting(runner) == {"watcher": "start-failed"}
        clock.tick(1)
    held = {"conversation_id": _take(runner)["conversation_id"]}
    drive(runner, "start-wake", **held)
    drive(runner, "end-conversation", **held)
    drive(runner, "end-conversation", conversation_id=_take(runner)["conversation_id"], cause="start-failed")
    clock.tick(60)
    _take(runner)


def test_a_failed_start_leaves_the_seat_to_another_runner(
    stack: tuple[TestClient, TestClient], clock: FixedClock
) -> None:
    hub, runner = stack
    seed_sentinel(hub, wakes=[{}])
    drive(runner, "end-conversation", conversation_id=_take(runner)["conversation_id"], cause="start-failed")
    other = add_driver(hub, clock=clock)
    drive(other, "register", sentinels=_TENANT)
    _take(other)


def test_closing_says_paused_before_person_left_before_queue_empty(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    for left_out, stop in (((), "paused"), (("paused",), "person-left"), (("paused", "person_left"), "queue-empty")):
        seeded = seed_sentinel(hub, wakes=[{}])
        held = {"conversation_id": _take(runner)["conversation_id"]}
        drive(runner, "start-wake", **held)
        patch = {key: True for key in ("paused", "person_left") if key not in left_out}
        hub.patch(f"/_seed/sentinels/{seeded['sentinel_id']}", json=patch).raise_for_status()
        assert drive(runner, "close-wake", **held)["response"] == {"next": None, "stop": stop}


def test_take_offers_the_longest_waiting_seat_and_says_why_the_others_wait(
    stack: tuple[TestClient, TestClient],
) -> None:
    hub, runner = stack
    seed_sentinel(hub, name="late", wakes=[{"queued_at": "2026-01-01T00:00:00Z"}])
    seed_sentinel(hub, name="early", wakes=[{"queued_at": "2025-12-31T00:00:00Z"}, {}])
    seed_sentinel(hub, name="paused", paused=True, wakes=[{}])
    seed_sentinel(hub, name="left", person_left=True, wakes=[{}])
    seed_sentinel(hub, name="elsewhere", project="default", wakes=[{}])
    seed_sentinel(hub, name="codex", session={"session_harnesses": ["codex"]}, wakes=[{}])
    seed_sentinel(hub, name="idle")
    answer = drive(runner, "take-sentinel")["response"]
    assert answer["conversation"]["sentinel"]["name"] == "early"
    assert {w["sentinel"]: (w["serves"], w["reason"]) for w in answer["waiting"]} == {
        "late": (True, "next"),
        "paused": (True, "paused"),
        "left": (True, "person-left"),
        "elsewhere": (False, "not-served"),
        "codex": (True, "cannot-run"),
    }
    late = drive(runner, "take-sentinel")["response"]
    assert late["conversation"]["sentinel"]["name"] == "late"
    assert {w["sentinel"]: w["reason"] for w in late["waiting"]}["early"] == "held"


def test_a_paused_runner_takes_nothing(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    seed_sentinel(hub, name="watcher", wakes=[{}])
    runner_id = drive(runner, "register", sentinels=_TENANT)["response"]["runner_id"]
    hub.post(f"/_seed/runners/{runner_id}/pause").raise_for_status()
    assert _waiting(runner) == {"watcher": "runner-barred"}


def test_a_projects_own_entry_wins_over_all_projects(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    other = hub.post("/_seed/projects", json={"slug": "other", "name": "Other"}).json()
    seed_sentinel(hub, name="default", project="default", wakes=[{}])
    seed_sentinel(hub, name="other", project=other["project_id"], wakes=[{}])
    entries = [{"serves": "all-projects"}, {"serves": "project", "project": "default", "counts": True}]
    drive(runner, "register", sentinels=entries)
    answer = drive(runner, "take-sentinel")["response"]
    assert answer["conversation"]["sentinel"]["project"] == {k: other[k] for k in ("project_id", "slug", "name")}
    assert [(w["sentinel"], w["reason"]) for w in answer["waiting"]] == [("default", "agents-busy")]
    assert _take(runner, counted_free=True)["sentinel"]["name"] == "default"


def test_a_seat_belongs_to_its_tenant(stack: tuple[TestClient, TestClient], clock: FixedClock) -> None:
    hub, runner = stack
    tenant_id = hub.post("/_seed/tenants", json={"name": "second"}).json()["tenant_id"]
    seed_sentinel(hub, tenant_id=tenant_id, wakes=[{}])
    assert drive(runner, "take-sentinel")["response"] == {"conversation": None, "waiting": []}
    theirs = add_driver(hub, clock=clock, tenant_id=tenant_id)
    drive(theirs, "register", sentinels=_TENANT)
    _take(theirs)


def test_registration_echoes_the_entries_only_while_the_flag_is_on(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    entries = [{"serves": "project", "project": "default"}, {"serves": "project", "project": "none", "counts": True}]
    assert drive(runner, "register", sentinels=entries)["response"]["sentinels"] == [
        {
            "serves": "project",
            "project": "default",
            "counts": False,
            "project_unknown": False,
            "project_repeated": False,
        },
        {"serves": "project", "project": "none", "counts": True, "project_unknown": True, "project_repeated": False},
    ]
    assert drive(runner, "register", sentinels=[])["response"]["sentinels"] == []
    assert drive(runner, "register")["response"]["sentinels"] is None
    set_flag(hub, on=False)
    assert drive(runner, "register", sentinels=entries)["response"]["sentinels"] is None


def test_entries_naming_one_project_twice_serve_nothing(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    seed_sentinel(hub, wakes=[{}])
    other = hub.post("/_seed/projects", json={"slug": "other", "name": "Other"}).json()
    twice = [{"serves": "project", "project": name} for name in ("other", other["project_id"])]
    answer = drive(runner, "register", sentinels=[*_TENANT, *twice])["response"]["sentinels"]
    assert [e["project_repeated"] for e in answer] == [False, True, True]
    waiting = drive(runner, "take-sentinel")["response"]["waiting"]
    assert [w["reason"] for w in waiting] == ["not-served"]


def test_every_sentinel_route_is_refused_while_the_flag_is_off(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    set_flag(hub, on=False)
    held = {"conversation_id": "snc_none", "version": 1, "wake_id": "wk_none"}
    for verb in ("take-sentinel", "renew-conversation", "start-wake", "close-wake", "end-conversation"):
        answer = drive(runner, verb, **held)
        _refused(answer, 404, "flag-off")
        assert answer["response"]["flag"] == "sentinels"


def test_seeding_refuses_an_unknown_project_and_a_held_id(stack: tuple[TestClient, TestClient]) -> None:
    hub, _ = stack
    seed_sentinel(hub, sentinel_id="sen_one")
    assert hub.post("/_seed/sentinels", json={"sentinel_id": "sen_one"}).status_code == 409
    assert hub.post("/_seed/sentinels", json={"project": "nowhere"}).status_code == 404
    assert hub.post("/_seed/sentinels/sen_none/wakes", json={}).status_code == 404
    hub.post("/_seed/reset").raise_for_status()
    assert hub.get("/_seed/sentinels/sen_one").status_code == 404
