"""The mock runner takes a sentinel's seat at the mock hub, is handed its wakes, and gives the seat up."""

from __future__ import annotations

import logging
import re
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
    assert taken["conversation_id"].startswith("snc_") and taken["hub_access"]["hub_url"] == "http://testserver"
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
    assert drive(runner, "close-wake", **held)["response"] == {
        "next": None,
        "notes_conflict": None,
        "stop": "queue-empty",
    }

    assert drive(runner, "end-conversation", **held)["status"] == 204
    assert drive(runner, "end-conversation", **held)["status"] == 204
    _refused(drive(runner, "end-conversation", **held, cause="rotated"), 409, "lease-lost")
    _refused(drive(runner, "renew-conversation", **held), 409, "lease-lost")
    assert _states(hub, seeded["sentinel_id"]) == [("closed", "finished")] * 2
    hub.post(f"/_seed/sentinels/{seeded['sentinel_id']}/wakes", json={}).raise_for_status()
    assert _take(runner)["lease"]["version"] == 2


def _patch(hub: TestClient, sentinel_id: str, **changes: str) -> dict[str, Any]:
    response = hub.patch(f"/_seed/sentinels/{sentinel_id}", json=changes)
    assert response.status_code == 200, response.text
    return response.json()


def _notes(hub: TestClient, sentinel_id: str) -> tuple[str, int]:
    notes = hub.get(f"/_seed/sentinels/{sentinel_id}").json()["notes"]
    return notes["text"], notes["revision"]


def test_a_finished_wake_keeps_its_notes_and_a_cut_short_one_drops_them(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    sentinel_id = seed_sentinel(hub, notes="seeded", wakes=[{}, {}])["sentinel_id"]
    taken = _take(runner)
    assert taken["notes"] == {"text": "seeded", "revision": 1}
    held = {"conversation_id": taken["conversation_id"]}
    assert hub.patch(f"/_seed/sentinels/{sentinel_id}", json={"saved_notes": "early"}).status_code == 409
    drive(runner, "start-wake", **held)
    _patch(hub, sentinel_id, saved_notes="kept")
    assert _notes(hub, sentinel_id) == ("seeded", 1)
    drive(runner, "close-wake", **held)
    assert _notes(hub, sentinel_id) == ("kept", 2)
    drive(runner, "start-wake", **held)
    _patch(hub, sentinel_id, saved_notes="dropped")
    drive(runner, "close-wake", **held, outcome="time-limit")
    assert _notes(hub, sentinel_id) == ("kept", 2)


def test_a_correction_made_meanwhile_answers_the_conflict_and_leaves_the_wake_open(
    stack: tuple[TestClient, TestClient],
) -> None:
    hub, runner = stack
    sentinel_id = seed_sentinel(hub, notes="seeded", wakes=[{}, {}])["sentinel_id"]
    held = {"conversation_id": _take(runner)["conversation_id"]}
    drive(runner, "start-wake", **held)
    _patch(hub, sentinel_id, saved_notes="mine", notes="theirs")
    conflict = {"text": "theirs", "revision": 2, "saved_text": "mine"}
    for _ in range(2):
        answer = drive(runner, "close-wake", **held)["response"]
        assert answer == {"next": None, "stop": None, "notes_conflict": conflict}
    assert _states(hub, sentinel_id)[0] == ("started", None)
    _patch(hub, sentinel_id, saved_notes="both")
    assert drive(runner, "close-wake", **held, notes_revision=2)["response"]["next"] is not None
    assert _notes(hub, sentinel_id) == ("both", 3)

    drive(runner, "start-wake", **held)
    _patch(hub, sentinel_id, saved_notes="mine again", notes="theirs again")
    assert drive(runner, "close-wake", **held, notes_revision=None)["response"]["stop"] == "queue-empty"
    assert _notes(hub, sentinel_id) == ("theirs again", 4)


def test_a_correction_that_changes_nothing_is_no_conflict(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    sentinel_id = seed_sentinel(hub, notes="seeded", wakes=[{}])["sentinel_id"]
    held = {"conversation_id": _take(runner)["conversation_id"]}
    drive(runner, "start-wake", **held)
    _patch(hub, sentinel_id, saved_notes="mine", notes="seeded")
    assert _notes(hub, sentinel_id) == ("seeded", 1)
    assert drive(runner, "close-wake", **held)["response"]["stop"] == "queue-empty"
    assert _notes(hub, sentinel_id) == ("mine", 2)


def test_a_close_names_a_revision_the_notes_have_reached(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    seed_sentinel(hub, notes="seeded", wakes=[{}])
    conversation = _take(runner)
    held = {"conversation_id": conversation["conversation_id"]}
    drive(runner, "start-wake", **held)
    _patch(hub, conversation["sentinel"]["id"], saved_notes="mine")
    assert drive(runner, "close-wake", **held, notes_revision=-1)["status"] == 422
    ahead = drive(runner, "close-wake", **held, notes_revision=99)["response"]["notes_conflict"]
    assert ahead == {"text": "seeded", "revision": 1, "saved_text": "mine"}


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
        assert drive(runner, "close-wake", **held)["response"] == {"next": None, "notes_conflict": None, "stop": stop}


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
    for verb in ("take-sentinel", "renew-conversation", "start-wake", "close-wake", "ship-turns", "end-conversation"):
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


def _works(hub: TestClient, token: str) -> bool:
    response = hub.post("/_seed/sentinels/token-check", json={"token": token})
    assert response.status_code == 200, response.text
    return response.json()["works"]


def _turn(text: str, **fields: Any) -> dict[str, Any]:
    nothing = {"timestamp": None, "tool": None, "sidechain": None, "thinking_redacted": False, "truncated": False}
    return {"index": 0, "kind": "asst", "text": text, "wake_id": "wk_1", **nothing, **fields}


def _conversation(hub: TestClient, sentinel_id: str) -> dict[str, Any]:
    return hub.get(f"/_seed/sentinels/{sentinel_id}").json()["conversations"][-1]


def _texts(conversation: dict[str, Any]) -> dict[int, str]:
    return {kept["seq"]: kept["turn"]["text"] for kept in conversation["turns"]}


def test_a_token_works_only_while_a_wake_is_started(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    seed_sentinel(hub, wakes=[{}, {}])
    taken = _take(runner)
    held, access = {"conversation_id": taken["conversation_id"]}, taken["hub_access"]
    token = access["token"]
    assert re.fullmatch(r"wfw_[0-9A-Za-z]{49}", token)
    assert access["tenant_id"] == drive(runner, "register", sentinels=_TENANT)["response"]["tenant_id"]
    assert not _works(hub, token)
    for _ in range(2):
        drive(runner, "start-wake", **held)
        assert _works(hub, token) and not _works(hub, token[:-1])
        drive(runner, "close-wake", **held)
        assert not _works(hub, token)


def test_a_token_works_to_a_minute_past_its_wakes_limit(
    stack: tuple[TestClient, TestClient], clock: FixedClock
) -> None:
    hub, runner = stack
    seed_sentinel(hub, event_time_limit_seconds=30, wakes=[{}])
    taken = _take(runner)
    drive(runner, "start-wake", conversation_id=taken["conversation_id"])
    clock.tick(89)
    assert _works(hub, taken["hub_access"]["token"])
    clock.tick(1)
    assert not _works(hub, taken["hub_access"]["token"])


def test_a_token_stops_with_the_lease_the_conversation_and_the_flag(
    stack: tuple[TestClient, TestClient], clock: FixedClock
) -> None:
    hub, runner = stack
    seed_sentinel(hub, wakes=[{}, {}, {}])
    first = _take(runner)
    drive(runner, "start-wake", conversation_id=first["conversation_id"])
    set_flag(hub, on=False)
    assert not _works(hub, first["hub_access"]["token"])
    set_flag(hub, on=True)
    clock.tick(119)
    assert _works(hub, first["hub_access"]["token"])
    clock.tick(1)
    assert not _works(hub, first["hub_access"]["token"])

    second = _take(runner)
    drive(runner, "start-wake", conversation_id=second["conversation_id"])
    assert _works(hub, second["hub_access"]["token"]) and not _works(hub, first["hub_access"]["token"])
    drive(runner, "end-conversation", conversation_id=second["conversation_id"])
    assert not _works(hub, second["hub_access"]["token"])


def test_a_token_is_answered_once_and_shown_nowhere_else(
    stack: tuple[TestClient, TestClient], caplog: pytest.LogCaptureFixture
) -> None:
    hub, runner = stack
    seeded = seed_sentinel(hub, wakes=[{}])
    with caplog.at_level(logging.DEBUG):
        taken = _take(runner)
        token = taken["hub_access"]["token"]
        held = {"conversation_id": taken["conversation_id"]}
        later = [drive(runner, verb, **held) for verb in ("renew-conversation", "start-wake", "ship-turns")]
    service: Any = getattr(runner.app, "state").service  # noqa: B009
    seats: Any = getattr(hub.app, "state").service.sentinels  # noqa: B009
    shown: list[Any] = [caplog.text, later, vars(service), vars(seats), _conversation(hub, seeded["sentinel_id"])]
    assert token not in repr(shown) + hub.get("/_captured").text


def test_a_seat_may_be_seeded_to_answer_no_token(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    seed_sentinel(hub, hub_access=False, wakes=[{}])
    assert _take(runner)["hub_access"] is None


def test_each_place_keeps_the_first_turn_shipped_for_it(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    sentinel_id = seed_sentinel(hub, wakes=[{}])["sentinel_id"]
    taken = _take(runner)
    held = {"conversation_id": taken["conversation_id"]}

    def ship(from_seq: int, *texts: str, tokens: int | None = None) -> int:
        turns = [_turn(text, wake_id=taken["wake"]["wake_id"]) for text in texts]
        answer = drive(runner, "ship-turns", **held, from_seq=from_seq, turns=turns, context_tokens=tokens)
        assert answer["status"] == 200, answer
        return answer["response"]["next_seq"]

    assert ship(0) == 0
    assert ship(1, "b") == 0
    assert ship(0, "a", "again", tokens=10) == 2
    assert ship(3, "d", tokens=40) == 2
    assert ship(1, "b", "c", tokens=20) == 4
    kept = _conversation(hub, sentinel_id)
    assert (_texts(kept), kept["context_tokens"]) == ({0: "a", 1: "b", 2: "c", 3: "d"}, 40)
    assert drive(runner, "ship-turns", **held)["response"] == {"next_seq": 5}
    newest = _conversation(hub, sentinel_id)["turns"][-1]
    assert (newest["seq"], newest["turn"]["wake_id"]) == (4, taken["wake"]["wake_id"])


def test_tokens_in_a_shipped_turn_are_redacted(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    sentinel_id = seed_sentinel(hub, wakes=[{}])["sentinel_id"]
    taken = _take(runner)
    token, key, longer = taken["hub_access"]["token"], "wfk_" + "a" * 49, "wfw_" + "a" * 50
    turn = _turn(f"{token}{key}\n{key}! {longer}", call_ids=[token, "call_1"], wake_id=taken["wake"]["wake_id"])
    drive(runner, "ship-turns", conversation_id=taken["conversation_id"], turns=[turn])
    kept = _conversation(hub, sentinel_id)["turns"][0]["turn"]
    assert kept["text"] == f"[redacted][redacted]\n[redacted]! {longer}"
    assert kept["call_ids"] == ["[redacted]", "call_1"]


def test_me_answers_a_conversations_token_only_while_it_works(stack: tuple[TestClient, TestClient]) -> None:
    hub, runner = stack
    tenant_id = hub.post("/_seed/tenants", json={"name": "second"}).json()["tenant_id"]
    sentinel_id = seed_sentinel(hub, wakes=[{}])["sentinel_id"]
    taken = _take(runner)
    held, access = {"conversation_id": taken["conversation_id"]}, taken["hub_access"]
    bearer = {"Authorization": f"Bearer {access['token']}"}

    def ended() -> None:
        answer = hub.get("/api/me", headers=bearer)
        assert (answer.status_code, answer.json()["type"]) == (401, "urn:blizzard:problem:step-ended")

    ended()
    drive(runner, "start-wake", **held)
    me = hub.get("/api/me", headers=bearer).json()
    assert (me["user_id"], me["role"], me["hub_admin"]) == (f"sentinel:{sentinel_id}", "pending", False)
    assert [tenant["tenant_id"] for tenant in me["tenants"]] == [access["tenant_id"]]
    assert hub.get("/api/me", headers={**bearer, "X-Blizzard-Tenant": tenant_id}).json()["role"] is None
    set_flag(hub, on=False)
    ended()
    set_flag(hub, on=True)
    drive(runner, "close-wake", **held)
    ended()


def test_turns_are_taken_without_the_lease_until_a_day_after_the_end(
    stack: tuple[TestClient, TestClient], clock: FixedClock
) -> None:
    hub, runner = stack
    seed_sentinel(hub, wakes=[{}])
    held = {"conversation_id": _take(runner)["conversation_id"]}
    drive(runner, "start-wake", **held)
    assert drive(runner, "ship-turns", **held, version=7)["response"] == {"next_seq": 1}
    drive(runner, "end-conversation", **held)
    clock.tick(24 * 60 * 60 - 1)
    assert drive(runner, "ship-turns", **held)["response"] == {"next_seq": 2}
    clock.tick(1)
    _refused(drive(runner, "ship-turns", **held), 409, "turns-too-late")


def test_turns_of_a_wake_the_conversation_does_not_have_are_refused_together(
    stack: tuple[TestClient, TestClient],
) -> None:
    hub, runner = stack
    sentinel_id = seed_sentinel(hub, wakes=[{}, {}])["sentinel_id"]
    taken = _take(runner)
    held = {"conversation_id": taken["conversation_id"]}
    both = [_turn("mine", wake_id=taken["wake"]["wake_id"]), _turn("not mine", wake_id="wk_none")]
    _refused(drive(runner, "ship-turns", **held, turns=both), 409, "wake-not-in-hand")
    assert _conversation(hub, sentinel_id)["turns"] == []


def test_shipping_turns_of_a_conversation_never_taken_reaches_the_hubs_own_refusal(
    stack: tuple[TestClient, TestClient],
) -> None:
    _, runner = stack
    _refused(drive(runner, "ship-turns", conversation_id="snc_none", version=1), 404, "conversation-not-found")


def test_only_the_runner_that_held_the_conversation_ships_its_turns(
    stack: tuple[TestClient, TestClient], clock: FixedClock
) -> None:
    hub, runner = stack
    seed_sentinel(hub, wakes=[{}])
    held = {"conversation_id": _take(runner)["conversation_id"]}
    other = add_driver(hub, clock=clock)
    _refused(drive(other, "ship-turns", **held, version=1, turns=[]), 404, "conversation-not-found")
    assert drive(other, "ship-turns", **held)["drove"] is False


@pytest.mark.parametrize("wrong", [{"from_seq": -1}, {"context_tokens": -1}, {"turns": [_turn("a", wake_id="other")]}])
def test_a_malformed_shipment_is_refused(stack: tuple[TestClient, TestClient], wrong: dict[str, Any]) -> None:
    hub, runner = stack
    seed_sentinel(hub, wakes=[{}])
    assert drive(runner, "ship-turns", conversation_id=_take(runner)["conversation_id"], **wrong)["status"] == 422
