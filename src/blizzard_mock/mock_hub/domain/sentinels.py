"""Sentinel seats: the wakes queued at each, the conversation a runner holds there under a versioned lease, and what
every call on that conversation answers. ``SentinelRefusal`` carries each refusal to the wire."""

from __future__ import annotations

import json
import random
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field

from blizzard_mock.clock import Clock
from blizzard_mock.ids import CONVERSATION_PREFIX, SENTINEL_PREFIX, WAKE_PREFIX, mint
from blizzard_mock.mock_hub.domain.agent_tokens import mint_agent_token, redact_tokens, token_digest
from blizzard_mock.mock_hub.domain.matching import session_runs_on
from blizzard_mock.mock_hub.domain.state import RunnerCapability, RunnerRow, SentinelEntry, repeated_projects
from blizzard_mock.mock_hub.domain.wire import (
    NodeSessionConfig,
    NotesConflictView,
    ProjectRef,
    SentinelClosedResponse,
    SentinelConversation,
    SentinelHubAccess,
    SentinelLeaseView,
    SentinelNotesView,
    SentinelRenewalResponse,
    SentinelSeatRef,
    SentinelStartedResponse,
    SentinelTakeResponse,
    SentinelTurnsResponse,
    SentinelWaiting,
    SentinelWake,
    SubjectRef,
)

LEASE_LIFE = timedelta(seconds=120)
#: How long past a wake's limit the conversation's token still works.
TOKEN_GRACE = timedelta(seconds=60)
#: How long after a conversation ends its runner may still ship turns of it.
LATE_TURNS = timedelta(days=1)
_FIRST_START_WAIT = timedelta(minutes=1)
_LONGEST_START_WAIT = timedelta(minutes=30)

RUNNER_LOST = "runner-lost"
START_FAILED = "start-failed"
#: The end causes a wake cut short is closed with; any other closes it as ``runner-lost``.
_CUTTING_CAUSES = frozenset({"time-limit", "usage-limit", "removed"})


class WaitingReason(StrEnum):
    """Why a seat with a wake queued was not offered, in the order they are judged."""

    PAUSED = "paused"
    PERSON_LEFT = "person-left"
    HELD = "held"
    NOT_SERVED = "not-served"
    CANNOT_RUN = "cannot-run"
    START_FAILED = "start-failed"
    AGENTS_BUSY = "agents-busy"
    RUNNER_BARRED = "runner-barred"
    NEXT = "next"


class WakeState(StrEnum):
    QUEUED = "queued"
    OFFERED = "offered"
    STARTED = "started"
    CLOSED = "closed"


class SentinelRefusal(Exception):
    """A sentinel call refused with ``status`` and the problem type ``kind``."""

    def __init__(self, status: int, kind: str, title: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.kind = kind
        self.title = title


class WakeSpec(BaseModel):
    """One wake to queue. ``project`` names where the event happened, by id or slug."""

    wake_id: str | None = None
    kind: str = "by-hand"
    project: str | None = None
    subject: SubjectRef | None = None
    summary: str = "woken by hand"
    queued_at: AwareDatetime | None = None


class SentinelSpec(BaseModel):
    """``POST /_seed/sentinels``: one sentinel with one seat, the tenant's or that of the ``project`` it names by id or
    slug. ``hub_access`` false answers its conversations without a token. ``notes`` are the seat's, at revision 1."""

    sentinel_id: str | None = None
    name: str = "sentinel-mock"
    tenant_id: str | None = None
    project: str | None = None
    session: NodeSessionConfig = Field(default_factory=NodeSessionConfig)
    instructions: str = ""
    notes: str | None = None
    event_time_limit_seconds: int = Field(default=1800, gt=0)
    hub_access: bool = True
    paused: bool = False
    person_left: bool = False
    wakes: list[WakeSpec] = Field(default_factory=list[WakeSpec])


class SentinelPatch(BaseModel):
    """``PATCH /_seed/sentinels/{sentinel_id}``: the fields sent replace the seat's. ``notes`` is a person's correction,
    and ``saved_notes`` what the sentinel saves in the wake it has started."""

    paused: bool | None = None
    person_left: bool | None = None
    notes: str | None = None
    saved_notes: str | None = None


class WakeRecord(BaseModel):
    """One wake as the control plane reads it back; ``outcome`` is set once it is closed."""

    wake_id: str
    state: WakeState
    outcome: str | None = None


class TurnRecord(BaseModel):
    """The turn kept at place ``seq``, as it was shipped but for any token in it."""

    seq: int
    turn: dict[str, Any]


class ConversationRecord(BaseModel):
    """One conversation as the control plane reads it back, its ``turns`` in order of place; ``cause`` is set once it
    has ended."""

    conversation_id: str
    runner_id: str
    version: int
    session_id: str | None = None
    cause: str | None = None
    detail: str | None = None
    turns: list[TurnRecord] = Field(default_factory=list[TurnRecord])
    context_tokens: int | None = None


class SentinelRecord(BaseModel):
    """What a scenario reads back of a seat: its notes, every wake in queue order and every conversation, oldest
    first."""

    sentinel_id: str
    notes: SentinelNotesView
    wakes: list[WakeRecord]
    conversations: list[ConversationRecord]


@dataclass(kw_only=True)
class _Wake:
    wake_id: str
    kind: str
    project: ProjectRef | None
    subject: SubjectRef | None
    summary: str
    queued_at: datetime
    state: WakeState = WakeState.QUEUED
    #: The conversation it was last offered to.
    conversation_id: str | None = None
    limit_at: datetime | None = None
    outcome: str | None = None
    answer: SentinelClosedResponse | None = None
    #: The notes saved in it, which a close as ``finished`` makes the seat's.
    saved_notes: str | None = None


@dataclass(kw_only=True)
class _FailedStarts:
    count: int
    retry_at: datetime


@dataclass(kw_only=True)
class _Conversation:
    conversation_id: str
    runner_id: str
    version: int
    expires_at: datetime
    #: The digest of the token it was answered with, ``None`` when it was answered none.
    token_digest: str | None
    session_id: str | None = None
    cause: str | None = None
    detail: str | None = None
    ended_at: datetime | None = None
    #: The turns shipped, by place.
    turns: dict[int, dict[str, Any]] = field(default_factory=dict[int, dict[str, Any]])
    context_tokens: int | None = None


@dataclass(kw_only=True)
class _Seat:
    sentinel_id: str
    tenant_id: str
    project: ProjectRef | None
    spec: SentinelSpec
    paused: bool
    person_left: bool
    version: int = 0
    notes: SentinelNotesView = field(default_factory=SentinelNotesView)
    #: The revision of the last correction a person made, 0 before any.
    corrected_at: int = 0
    wakes: list[_Wake] = field(default_factory=list[_Wake])
    conversations: list[_Conversation] = field(default_factory=list[_Conversation])
    failed_starts: dict[str, _FailedStarts] = field(default_factory=dict[str, _FailedStarts])

    def queued(self) -> list[_Wake]:
        return [w for w in self.wakes if w.state is WakeState.QUEUED]

    def open_conversation(self) -> _Conversation | None:
        return next((c for c in self.conversations if c.cause is None), None)

    def in_hand(self, conversation: _Conversation) -> _Wake | None:
        return next(
            (
                w
                for w in self.wakes
                if w.conversation_id == conversation.conversation_id
                and w.state in (WakeState.OFFERED, WakeState.STARTED)
            ),
            None,
        )

    def write_notes(self, text: str) -> None:
        self.notes = SentinelNotesView(text=text, revision=self.notes.revision + 1)

    def queue(self, wake: _Wake) -> None:
        """Keep the wakes in queue order; those queued at one instant stay in the order they were added."""
        self.wakes.append(wake)
        self.wakes.sort(key=lambda w: w.queued_at)


def _serving_entry(row: RunnerRow, project: ProjectRef | None) -> SentinelEntry | None:
    """The entry of ``row`` that serves the seat; a project's own entry wins over the one for all projects, and
    while two name one project none serves."""
    entries = row.sentinels or ()
    if repeated_projects(entries):
        return None
    if project is None:
        return next((e for e in entries if e.serves == "tenant"), None)
    named = (e for e in entries if e.serves == "project" and e.project_id == project.project_id)
    everywhere = (e for e in entries if e.serves == "all-projects")
    return next(named, None) or next(everywhere, None)


def _wake_not_in_hand(wake_id: str) -> SentinelRefusal:
    return SentinelRefusal(
        409, "wake-not-in-hand", "Wake not in hand", f"the conversation does not have wake {wake_id} in hand"
    )


class SentinelSeats:
    """Every seat of the mock hub. Each call first ends the conversations whose lease has expired."""

    def __init__(self, clock: Clock, rng: random.Random) -> None:
        self._clock = clock
        self._rng = rng
        self._seats: dict[str, _Seat] = {}

    def clear(self) -> None:
        self._seats.clear()

    # -- control plane -----------------------------------------------------

    def seed(self, spec: SentinelSpec, *, tenant_id: str, project: ProjectRef | None) -> str:
        """Add the seat with no wake queued; a pinned id already held raises ``ValueError``."""
        sentinel_id = spec.sentinel_id or mint(SENTINEL_PREFIX, self._clock, self._rng)
        if sentinel_id in self._seats:
            raise ValueError(f"sentinel {sentinel_id} already exists")
        seat = self._seats[sentinel_id] = _Seat(
            sentinel_id=sentinel_id,
            tenant_id=tenant_id,
            project=project,
            spec=spec,
            paused=spec.paused,
            person_left=spec.person_left,
        )
        if spec.notes is not None:
            seat.write_notes(spec.notes)
        return sentinel_id

    def tenant_of(self, sentinel_id: str) -> str:
        return self._seat(sentinel_id).tenant_id

    def queue(self, sentinel_id: str, spec: WakeSpec, *, project: ProjectRef | None) -> str:
        seat = self._seat(sentinel_id)
        wake = _Wake(
            wake_id=spec.wake_id or mint(WAKE_PREFIX, self._clock, self._rng),
            kind=spec.kind,
            project=project,
            subject=spec.subject,
            summary=spec.summary,
            queued_at=spec.queued_at or self._clock.now(),
        )
        if any(w.wake_id == wake.wake_id for w in seat.wakes):
            raise ValueError(f"wake {wake.wake_id} already exists")
        seat.queue(wake)
        return wake.wake_id

    def patch(self, sentinel_id: str, patch: SentinelPatch) -> None:
        """Change the seat; saving notes while it has no started wake raises ``ValueError``."""
        self._end_expired()
        seat = self._seat(sentinel_id)
        if patch.saved_notes is not None:
            conversation = seat.open_conversation()
            wake = None if conversation is None else seat.in_hand(conversation)
            if wake is None or wake.state is not WakeState.STARTED:
                raise ValueError(f"sentinel {sentinel_id} has no started wake to save notes in")
            wake.saved_notes = patch.saved_notes
        # Correcting notes with the text they already have changes nothing.
        if patch.notes is not None and (seat.notes.revision == 0 or patch.notes != seat.notes.text):
            seat.write_notes(patch.notes)
            seat.corrected_at = seat.notes.revision
        if patch.paused is not None:
            seat.paused = patch.paused
        if patch.person_left is not None:
            seat.person_left = patch.person_left

    def record(self, sentinel_id: str) -> SentinelRecord:
        self._end_expired()
        seat = self._seat(sentinel_id)
        return SentinelRecord(
            sentinel_id=sentinel_id,
            notes=seat.notes,
            wakes=[WakeRecord(wake_id=w.wake_id, state=w.state, outcome=w.outcome) for w in seat.wakes],
            conversations=[
                ConversationRecord(
                    conversation_id=c.conversation_id,
                    runner_id=c.runner_id,
                    version=c.version,
                    session_id=c.session_id,
                    cause=c.cause,
                    detail=c.detail,
                    turns=[TurnRecord(seq=seq, turn=turn) for seq, turn in sorted(c.turns.items())],
                    context_tokens=c.context_tokens,
                )
                for c in seat.conversations
            ],
        )

    def sentinel_for_token(self, token: str) -> str | None:
        """The sentinel whose conversation ``token`` is the credential of now: its lease is held, and its wake is
        started, not closed and less than a minute past its limit."""
        self._end_expired()
        digest = token_digest(token)
        for seat in self._seats.values():
            conversation = seat.open_conversation()
            if conversation is None or conversation.token_digest is None:
                continue
            if secrets.compare_digest(conversation.token_digest, digest):
                wake = seat.in_hand(conversation)
                if wake is None or wake.limit_at is None or self._clock.now() >= wake.limit_at + TOKEN_GRACE:
                    return None
                return seat.sentinel_id
        return None

    # -- the runner's calls ------------------------------------------------

    def take(
        self, runner: RunnerRow, *, harnesses: Sequence[RunnerCapability], counted_free: bool, hub_url: str
    ) -> SentinelTakeResponse:
        """Offer the runner the free seat whose oldest wake has waited longest, and say why each other one waits."""
        self._end_expired()
        waiting = sorted(
            (s for s in self._seats.values() if s.tenant_id == runner.tenant_id and s.queued()),
            key=lambda s: s.queued()[0].queued_at,
        )
        reasons = {
            s.sentinel_id: self._reason(s, runner, harnesses=harnesses, counted_free=counted_free) for s in waiting
        }
        chosen = next((s for s in waiting if reasons[s.sentinel_id] is WaitingReason.NEXT), None)
        return SentinelTakeResponse(
            conversation=None if chosen is None else self._open(chosen, runner, hub_url=hub_url),
            waiting=[
                SentinelWaiting(
                    sentinel=s.spec.name,
                    project=s.project,
                    serves=_serving_entry(runner, s.project) is not None,
                    reason=reasons[s.sentinel_id].value,
                )
                for s in waiting
                if s is not chosen
            ],
        )

    def renew(self, conversation_id: str, *, runner_id: str, version: int) -> SentinelRenewalResponse:
        _, conversation = self._held(conversation_id, runner_id=runner_id, version=version)
        conversation.expires_at = self._clock.now() + LEASE_LIFE
        return SentinelRenewalResponse(expires_at=conversation.expires_at.isoformat())

    def started(
        self, conversation_id: str, *, wake_id: str, runner_id: str, version: int, session_id: str | None
    ) -> SentinelStartedResponse:
        seat, conversation = self._held(conversation_id, runner_id=runner_id, version=version)
        wake = self._wake(seat, conversation, wake_id=wake_id)
        if wake.limit_at is None:
            wake.state = WakeState.STARTED
            wake.limit_at = self._clock.now() + timedelta(seconds=seat.spec.event_time_limit_seconds)
            conversation.session_id = session_id
            seat.failed_starts.pop(runner_id, None)
        return SentinelStartedResponse(limit_at=wake.limit_at.isoformat())

    def closed(
        self,
        conversation_id: str,
        *,
        wake_id: str,
        runner_id: str,
        version: int,
        outcome: str,
        notes_revision: int | None,
    ) -> SentinelClosedResponse:
        """Close the wake and offer the seat's next, or say why to stop. One that finished makes the notes saved in it
        the seat's. When a person corrected them after ``notes_revision`` the wake stays open and the answer is the
        conflict; no ``notes_revision`` keeps the seat's notes."""
        seat, conversation = self._held(conversation_id, runner_id=runner_id, version=version)
        wake = self._wake(seat, conversation, wake_id=wake_id)
        if wake.answer is not None:
            return wake.answer
        if wake.state is not WakeState.STARTED:
            raise _wake_not_in_hand(wake_id)
        if outcome == "finished" and wake.saved_notes is not None and notes_revision is not None:
            if seat.corrected_at > notes_revision or notes_revision > seat.notes.revision > 0:
                conflict = NotesConflictView(
                    text=seat.notes.text, revision=seat.notes.revision, saved_text=wake.saved_notes
                )
                return SentinelClosedResponse(notes_conflict=conflict)
            seat.write_notes(wake.saved_notes)
        wake.state, wake.outcome = WakeState.CLOSED, outcome
        if seat.paused:
            wake.answer = SentinelClosedResponse(stop="paused")
        elif seat.person_left:
            wake.answer = SentinelClosedResponse(stop="person-left")
        elif not seat.queued():
            wake.answer = SentinelClosedResponse(stop="queue-empty")
        else:
            wake.answer = SentinelClosedResponse(next=self._offer(seat, conversation))
        return wake.answer

    def ship_turns(
        self,
        conversation_id: str,
        *,
        runner_id: str,
        from_seq: int,
        turns: Sequence[Mapping[str, Any]],
        context_tokens: int | None,
    ) -> SentinelTurnsResponse:
        """Keep ``turns``, the first at place ``from_seq``; a place already taken keeps what it has. The lease is not
        judged, and ``context_tokens`` is kept unless a later place was already taken."""
        self._end_expired()
        seat, conversation = self._found(conversation_id, runner_id=runner_id)
        if conversation.ended_at is not None and self._clock.now() >= conversation.ended_at + LATE_TURNS:
            raise SentinelRefusal(
                409,
                "turns-too-late",
                "Turns too late",
                f"{conversation_id} ended more than a day ago and takes no more turns",
            )
        kept = conversation.turns
        wakes = {wake.wake_id for wake in seat.wakes if wake.conversation_id == conversation_id}
        for seq, turn in enumerate(turns, start=from_seq):
            if seq not in kept and turn["wake_id"] not in wakes:
                raise _wake_not_in_hand(turn["wake_id"])
        end = from_seq + len(turns)
        if context_tokens is not None and all(seq < end for seq in kept if seq >= from_seq):
            conversation.context_tokens = context_tokens
        for seq, turn in enumerate(turns, start=from_seq):
            if seq not in kept:
                kept[seq] = json.loads(redact_tokens(json.dumps(turn)))
        next_seq = 0
        while next_seq in kept:
            next_seq += 1
        return SentinelTurnsResponse(next_seq=next_seq)

    def end(self, conversation_id: str, *, runner_id: str, version: int, cause: str, detail: str | None) -> None:
        """End the conversation and free the seat; ending again for the same cause changes nothing."""
        self._end_expired()
        _, ended = self._found(conversation_id, runner_id=runner_id)
        if ended.version == version and ended.cause == cause:
            return
        seat, conversation = self._held(conversation_id, runner_id=runner_id, version=version)
        wake = seat.in_hand(conversation)
        failed_start = cause == START_FAILED and (wake is None or wake.state is WakeState.OFFERED)
        self._end(seat, conversation, cause=cause, at=self._clock.now(), detail=detail)
        if failed_start:
            earlier = seat.failed_starts.get(runner_id)
            count = 1 if earlier is None else earlier.count + 1
            # Past the fifth doubling the wait is at its longest, whatever the count.
            wait = min(_FIRST_START_WAIT * 2 ** min(count - 1, 5), _LONGEST_START_WAIT)
            seat.failed_starts[runner_id] = _FailedStarts(count=count, retry_at=self._clock.now() + wait)

    # -- rules -------------------------------------------------------------

    def _reason(
        self, seat: _Seat, runner: RunnerRow, *, harnesses: Sequence[RunnerCapability], counted_free: bool
    ) -> WaitingReason:
        """Why the runner may not take the seat; ``NEXT`` when it may."""
        entry = _serving_entry(runner, seat.project)
        failed = seat.failed_starts.get(runner.runner_id)
        session = seat.spec.session
        if seat.paused:
            return WaitingReason.PAUSED
        if seat.person_left:
            return WaitingReason.PERSON_LEFT
        if seat.open_conversation() is not None:
            return WaitingReason.HELD
        if entry is None:
            return WaitingReason.NOT_SERVED
        if not session_runs_on(harnesses, session.session_harnesses, model=session.session_model):
            return WaitingReason.CANNOT_RUN
        if failed is not None and self._clock.now() < failed.retry_at:
            return WaitingReason.START_FAILED
        if entry.counts and not counted_free:
            return WaitingReason.AGENTS_BUSY
        if runner.paused:
            return WaitingReason.RUNNER_BARRED
        return WaitingReason.NEXT

    def _open(self, seat: _Seat, runner: RunnerRow, *, hub_url: str) -> SentinelConversation:
        seat.version += 1
        token = mint_agent_token() if seat.spec.hub_access else None
        conversation = _Conversation(
            conversation_id=mint(CONVERSATION_PREFIX, self._clock, self._rng),
            runner_id=runner.runner_id,
            version=seat.version,
            expires_at=self._clock.now() + LEASE_LIFE,
            token_digest=None if token is None else token_digest(token),
        )
        seat.conversations.append(conversation)
        return SentinelConversation(
            conversation_id=conversation.conversation_id,
            lease=SentinelLeaseView(version=conversation.version, expires_at=conversation.expires_at.isoformat()),
            sentinel=SentinelSeatRef(id=seat.sentinel_id, name=seat.spec.name, project=seat.project),
            session=seat.spec.session,
            instructions=seat.spec.instructions,
            notes=seat.notes,
            wake=self._offer(seat, conversation),
            event_time_limit_seconds=seat.spec.event_time_limit_seconds,
            hub_access=(
                None if token is None else SentinelHubAccess(token=token, tenant_id=seat.tenant_id, hub_url=hub_url)
            ),
        )

    def _offer(self, seat: _Seat, conversation: _Conversation) -> SentinelWake:
        wake, *behind = seat.queued()
        wake.state, wake.conversation_id = WakeState.OFFERED, conversation.conversation_id
        return SentinelWake(
            wake_id=wake.wake_id,
            kind=wake.kind,
            project=wake.project,
            subject=wake.subject,
            summary=wake.summary,
            queued_at=wake.queued_at.isoformat(),
            queued_behind=len(behind),
        )

    def _end(
        self, seat: _Seat, conversation: _Conversation, *, cause: str, at: datetime, detail: str | None = None
    ) -> None:
        wake = seat.in_hand(conversation)
        if wake is not None and wake.state is WakeState.STARTED:
            wake.state, wake.outcome = WakeState.CLOSED, cause if cause in _CUTTING_CAUSES else RUNNER_LOST
        elif wake is not None:
            wake.state, wake.conversation_id = WakeState.QUEUED, None
        conversation.cause, conversation.detail, conversation.ended_at = cause, detail, at

    def _end_expired(self) -> None:
        now = self._clock.now()
        for seat in self._seats.values():
            conversation = seat.open_conversation()
            if conversation is not None and conversation.expires_at <= now:
                self._end(seat, conversation, cause=RUNNER_LOST, at=conversation.expires_at)

    def _seat(self, sentinel_id: str) -> _Seat:
        seat = self._seats.get(sentinel_id)
        if seat is None:
            raise LookupError(f"unknown sentinel {sentinel_id}")
        return seat

    def _found(self, conversation_id: str, *, runner_id: str) -> tuple[_Seat, _Conversation]:
        for seat in self._seats.values():
            for conversation in seat.conversations:
                if conversation.conversation_id == conversation_id and conversation.runner_id == runner_id:
                    return seat, conversation
        raise SentinelRefusal(
            404, "conversation-not-found", "Conversation not found", f"unknown conversation {conversation_id}"
        )

    def _held(self, conversation_id: str, *, runner_id: str, version: int) -> tuple[_Seat, _Conversation]:
        """The conversation while the runner holds its lease at ``version``."""
        self._end_expired()
        seat, conversation = self._found(conversation_id, runner_id=runner_id)
        if conversation.cause is not None or conversation.version != version:
            raise SentinelRefusal(409, "lease-lost", "Lease lost", "the runner no longer holds the sentinel")
        return seat, conversation

    @staticmethod
    def _wake(seat: _Seat, conversation: _Conversation, *, wake_id: str) -> _Wake:
        """The wake, offered to this conversation at some time."""
        for wake in seat.wakes:
            if wake.wake_id == wake_id and wake.conversation_id == conversation.conversation_id:
                return wake
        raise _wake_not_in_hand(wake_id)
