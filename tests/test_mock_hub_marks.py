"""A host's and a runner's own mark at the mock hub: stated in a report, kept, cleared, and its icon uploaded."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

from blizzard_mock.clock import FixedClock
from blizzard_mock.mock_hub.app import create_app
from blizzard_mock.mock_hub.domain.marks import Mark
from tests.fleet_client import FleetClient, add_runner

_PNG = b"\x89PNG\r\n\x1a\n" + b"png-body"
_WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"webp-body"
_DIGEST = hashlib.sha256(_PNG).hexdigest()
_FIRE = Mark(emoji="🔥")


def _icon(data: bytes, media_type: str = "image/png") -> dict[str, str]:
    return {"media_type": media_type, "data": base64.b64encode(data).decode()}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@dataclass(frozen=True)
class _Reporter:
    """A host or a runner as its daemon reports it."""

    client: FleetClient
    owner_id: str
    route: str
    icon_route: str
    headers: dict[str, str]

    def report(self, **mark: Any) -> str | None:
        """The digest the reply to a report stating ``mark`` asks for."""
        # As ASCII JSON, so a lone surrogate reaches the hub.
        headers = {"Content-Type": "application/json", **self.headers}
        reply = self.client.post(self.route, content=json.dumps(mark), headers=headers)
        assert reply.is_success, reply.text
        return reply.json()["mark_icon_wanted"]

    def upload(self, body: dict[str, str]) -> Any:
        return self.client.put(self.icon_route, json=body, headers=self.headers)

    def mark(self) -> Mark | None:
        state = self.client.service.state
        row = state.get_host(self.owner_id) or state.get_runner(self.owner_id)
        assert row is not None
        return row.mark


@pytest.fixture
def client() -> FleetClient:
    return FleetClient(create_app(clock=FixedClock(datetime(2026, 7, 13, tzinfo=UTC))))


def _host(client: FleetClient, name: str = "box") -> _Reporter:
    added = client.post("/api/hosts", json={"name": name}).json()
    route = "/api/fleet/host"
    return _Reporter(client, added["host_id"], route, f"{route}/mark/icon", _bearer(added["token"]))


def _runner(client: FleetClient, runner_id: str = "r1") -> _Reporter:
    token = add_runner(client.service, runner_id)
    route = "/api/fleet/runners"
    return _Reporter(client, runner_id, route, f"{route}/{runner_id}/mark/icon", _bearer(token))


@pytest.fixture(params=[_host, _runner], ids=["host", "runner"])
def reporter(request: pytest.FixtureRequest, client: FleetClient) -> _Reporter:
    return request.param(client)


def test_a_stated_emoji_is_held_until_a_report_states_none(reporter: _Reporter) -> None:
    assert reporter.report(mark={"emoji": "🔥"}) is None
    reporter.report()
    assert reporter.mark() == _FIRE
    reporter.report(mark={"emoji": None, "icon_digest": None})
    assert reporter.mark() is None


@pytest.mark.parametrize("emoji", ["#️⃣", "7⃣", "👩‍👩‍👧‍👦"])
def test_a_keycap_and_a_joined_family_are_emoji(reporter: _Reporter, emoji: str) -> None:
    reporter.report(mark={"emoji": emoji})
    assert reporter.mark() == Mark(emoji=emoji)


@pytest.mark.parametrize(
    "junk",
    [
        None,
        {},
        [],
        7,
        "🔥",
        {"emoji": 3},
        {"emoji": None},
        {"emoji": ""},
        {"emoji": "ok"},
        {"emoji": "7"},
        {"emoji": "🔥 "},
        {"emoji": "🔥" * 17},
        {"emoji": "\ud83d"},
        {"icon_digest": "nope"},
        {"icon_digest": _DIGEST.upper()},
        {"emoji": "🚀", "icon_digest": _DIGEST},
    ],
)
def test_an_unusable_mark_keeps_the_one_held(reporter: _Reporter, junk: Any) -> None:
    reporter.report(mark={"emoji": "🔥"})
    assert reporter.report(mark=junk) is None
    assert reporter.mark() == _FIRE


def test_an_icon_not_held_is_asked_for_until_its_upload_becomes_the_mark(reporter: _Reporter) -> None:
    reporter.report(mark={"emoji": "🔥"})
    for _ in range(2):
        assert reporter.report(mark={"icon_digest": _DIGEST}) == _DIGEST
    assert reporter.mark() == _FIRE

    uploaded = reporter.upload(_icon(_PNG))
    assert (uploaded.status_code, uploaded.content) == (204, b"")
    assert reporter.mark() == Mark(icon_digest=_DIGEST)

    reporter.report(mark={"emoji": "🔥"})
    assert reporter.report(mark={"icon_digest": _DIGEST}) is None
    assert reporter.mark() == Mark(icon_digest=_DIGEST)


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        (_icon(b"<svg/>", "image/svg+xml"), "SVG is refused; an icon is PNG or WebP"),
        (_icon(b"<svg/>"), "must be a PNG or WebP image by its bytes"),
        (_icon(_WEBP), "its bytes are image/webp, not 'image/png'"),
        (_icon(_PNG.ljust(32_769, b"\0")), "must be at most 32768 bytes decoded, got 32769"),
        ({"media_type": "image/png", "data": "%"}, "data must be base64"),
    ],
)
def test_an_upload_that_is_no_icon_is_refused_and_holds_nothing(
    reporter: _Reporter, body: dict[str, str], detail: str
) -> None:
    reporter.report(mark={"emoji": "🔥"})

    refused = reporter.upload(body)

    assert refused.headers["content-type"] == "application/problem+json"
    assert refused.json() == {
        "type": "urn:blizzard:problem:config-field-invalid",
        "title": "Configuration field invalid",
        "detail": detail,
        "instance": reporter.icon_route,
        "status": 422,
        "errors": [{"loc": ["body", "icon"], "msg": detail, "type": "value_error"}],
    }
    assert reporter.mark() == _FIRE


def test_a_webp_of_the_largest_size_is_an_icon(reporter: _Reporter) -> None:
    assert reporter.upload(_icon(_WEBP.ljust(32_768, b"\0"), "image/webp")).status_code == 204


def test_an_uploaded_icon_is_held_for_its_whole_tenant_and_no_other(client: FleetClient) -> None:
    assert _host(client).upload(_icon(_PNG)).status_code == 204
    assert _runner(client).report(mark={"icon_digest": _DIGEST}) is None

    other = client.post("/_seed/tenants", json={"name": "other"}).json()["tenant_id"]
    client.service.add_runner(name="far", runner_id="r-far", token="far", tenant_id=other)
    far = _Reporter(client, "r-far", "/api/fleet/runners", "", _bearer("far"))
    assert far.report(mark={"icon_digest": _DIGEST}) == _DIGEST


def test_a_runner_uploads_no_other_runners_icon_and_a_retired_one_none(client: FleetClient) -> None:
    mine, theirs = _runner(client, "r1"), _runner(client, "r2")

    foreign = client.put(theirs.icon_route, json=_icon(_PNG), headers=mine.headers)
    client.service.retire("r2")
    client.service.state.replace_token("r2", token="held-past-retirement")
    retired = client.put(theirs.icon_route, json=_icon(_PNG), headers=_bearer("held-past-retirement"))

    assert (foreign.status_code, foreign.json()["type"]) == (403, "urn:blizzard:problem:runner-ownership")
    assert (retired.status_code, retired.json()["type"]) == (403, "urn:blizzard:problem:runner-retired")
    assert theirs.mark() is None


def test_a_hosts_own_read_wants_no_icon(client: FleetClient) -> None:
    host = _host(client)
    host.report(mark={"icon_digest": _DIGEST})
    assert client.get("/api/fleet/host", headers=host.headers).json()["mark_icon_wanted"] is None


def test_a_reset_forgets_held_icons(client: FleetClient) -> None:
    _runner(client).upload(_icon(_PNG))
    client.post("/_seed/reset")
    assert _runner(client).report(mark={"icon_digest": _DIGEST}) == _DIGEST
