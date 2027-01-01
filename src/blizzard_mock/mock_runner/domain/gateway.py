"""The hub-gateway seam — the mock runner's outbound edge to a hub HTTP API.

The mock runner drives a hub exactly as the real runner does, but as a
controllable driver. Each call returns the raw ``(status_code, json)`` so the
service can observe and report exactly what the hub said.
"""

from __future__ import annotations

from typing import Any, Protocol


class IHubGateway(Protocol):
    """The mock runner's client of a hub API. Outbound-only, raw responses."""

    #: ``POST /api/runners`` — the operator add a runner's bootstrap makes when it holds no token.
    def add_runner(self, *, name: str) -> tuple[int, dict[str, Any]]: ...

    def register(
        self,
        *,
        name: str,
        workspace_id: str,
        capabilities: list[dict[str, Any]] | None = None,
        subscriptions: list[dict[str, Any]] | None = None,
        declining: list[dict[str, Any]] | None = None,
        version: str | None = None,
        features: list[str] | None = None,
        shell_checks: bool | None = None,
        mark: Any = None,
        sentinels: list[dict[str, Any]] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Register the runner the bearer token names, under ``name``, reporting ``version`` when given.
        ``subscriptions`` is forwarded only when supplied — ``None`` omits the key entirely, driving the hub's
        rosterless fallback; ``declining``, ``mark`` and ``sentinels`` likewise, driving a runner that predates each."""
        ...

    #: ``PUT /runners/{id}/mark/icon`` — the icon a registration's reply asked for (``{media_type, data}``).
    def upload_mark_icon(self, runner_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...

    def peek(self) -> tuple[int, dict[str, Any]]: ...

    #: The matched fleet peek — ``POST /queue/peek`` under the bearer token, or none when ``enrolled`` is false.
    def peek_matched(
        self,
        *,
        enrolled: bool,
        capabilities: list[dict[str, Any]],
        policy: str,
        shell_checks: bool | None = None,
        shell_only: bool | None = None,
    ) -> tuple[int, dict[str, Any]]: ...
    def claim(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...
    def check_plan(self, chunk_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...
    def rekey_for_recovery(self, *, chunk_id: str, route_id: str) -> tuple[int, dict[str, Any]]: ...
    def release_incomplete_binding(self, chunk_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...
    def release_throttled(self, chunk_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...
    def submit_completion(self, chunk_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...
    def get_chunk(self, chunk_id: str) -> tuple[int, dict[str, Any]]: ...

    #: ``GET /chunk-statuses`` — the runner tick's slim batch status read, one call
    #: across many chunk ids in place of many ``get_chunk`` round-trips.
    def chunk_statuses(self, chunk_ids: list[str]) -> tuple[int, dict[str, Any]]: ...

    #: ``POST /chunks/{id}/decisions`` — a runner-config gate decision
    #: (``DecisionSubmission{from_node_id, epoch, artifacts, route_token?}``).
    def submit_decision(self, chunk_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...

    #: ``GET /questions/{id}`` — the runner's answer poll.
    def get_question(self, question_id: str) -> tuple[int, dict[str, Any]]: ...

    #: The batched ``POST /events`` push — every fact this driver reports, ``lease.minted``
    #: and ``escalation.recorded`` included.
    def push_facts(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...

    #: The dedicated ``POST /transcripts`` route — the transcript
    #: lane's own push, structurally independent of ``push_facts``'s ``/events``.
    def push_transcripts(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...

    #: ``POST /sentinels/take``: ask for one conversation (``{harnesses, counted_free}``).
    def take_sentinel(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...

    #: The calls on a conversation held, each body carrying the lease ``version``.
    def renew_conversation(self, conversation_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...
    def start_wake(self, conversation_id: str, *, wake_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...
    def close_wake(self, conversation_id: str, *, wake_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...
    def ship_turns(self, conversation_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...
    def end_conversation(self, conversation_id: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]: ...

    #: The contract headers (content type, auth challenge, retry hint) of the last response.
    def last_response_headers(self) -> dict[str, str]: ...

    #: The classified refusal of the last ``claim``, or none when it succeeded.
    def last_claim_refusal(self) -> str | None: ...

    #: The classified refusal of the last non-claim call, or none when it succeeded.
    def last_nonclaim_refusal(self) -> str | None: ...
