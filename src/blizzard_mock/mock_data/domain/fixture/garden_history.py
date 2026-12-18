"""Replay a gardening fixture's runs, findings and proposal links into one checked history.

Every rule here takes resolved values and returns the history to write, or refuses with
the file and line of the record at fault. The transition table is mirrored by value from
the hub's own, so a history the fixture writes is one the hub could have recorded.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from .application import ApplicationRefusal
from .enums import FindingFactKind

#: The human-driven verbs that exit a finding until a person reopens it.
EXIT_KINDS = frozenset({"resolved", "gone-confirmed", "wont-fix", "not-a-finding", "superseded"})
#: The fact kinds whose being newest makes a finding live.
LIVE_KINDS = frozenset({"add", "observed", "reopened"})
UNEXITED_STATES = frozenset({"live", "gone", "delivered"})
FINDING_STATES = UNEXITED_STATES | EXIT_KINDS

#: Which fact kind is legal from which state; ``add`` mints and has no prior state.
FINDING_TRANSITIONS: Mapping[FindingFactKind, frozenset[str]] = {
    "observed": UNEXITED_STATES,
    "gone": UNEXITED_STATES,
    "delivered": frozenset({"live"}),
    **dict.fromkeys(("gone-confirmed", "not-a-finding", "resolved", "superseded", "wont-fix"), UNEXITED_STATES),
    "reopened": FINDING_STATES - {"live"},
}

RUN_KINDS = frozenset({"observed", "gone"})


@dataclass(frozen=True)
class RunInput:
    key: str
    routine: str
    scope: str
    #: The scopes the routine may run over.
    scopes: frozenset[str]
    at: datetime
    mode: Literal["full", "delta"]
    where: str


@dataclass(frozen=True)
class FactInput:
    kind: FindingFactKind
    where: str
    run: str | None = None
    actor: str | None = None
    at: datetime | None = None
    note: str | None = None
    into: str | None = None


@dataclass(frozen=True)
class FindingInput:
    key: str
    where: str
    class_: str
    locus: str
    summary: str
    opened_by: str
    facts: tuple[FactInput, ...] = ()
    #: The location of each of ``class``, ``locus`` and ``summary``.
    field_where: Mapping[str, str] | None = None


@dataclass(frozen=True)
class ProposalInput:
    key: str
    where: str
    routine: str
    at: datetime
    findings: tuple[str, ...] = ()
    findings_where: str = ""
    closed_at: datetime | None = None
    closer: str | None = None
    delivered: datetime | None = None
    delivered_where: str = ""
    delivered_note: str = ""


@dataclass(frozen=True)
class FactRecord:
    finding: str
    kind: FindingFactKind
    at: datetime
    note: str | None = None
    #: A person key, for a person's verb or a delivery's closer.
    actor: str | None = None
    run: str | None = None
    into: str | None = None
    proposal: str | None = None


@dataclass(frozen=True)
class Operation:
    """One entry of a run's delivered finding set: what the artifact names and the fact it writes."""

    op: Literal["add", "observed", "gone"]
    finding: str
    fact: FactRecord


@dataclass(frozen=True)
class History:
    #: Every fact, in the order the hub reads a chain: time order.
    facts: tuple[FactRecord, ...]
    #: Each run's operations, in finding declaration order.
    operations: Mapping[str, tuple[Operation, ...]]
    #: Each finding's derived state once every fact applies.
    states: Mapping[str, str]
    #: Each finding's routine and scope, its opening run's.
    homes: Mapping[str, tuple[str, str]]


def _refuse(where: str, message: str) -> ApplicationRefusal:
    return ApplicationRefusal(f"{where}: {message}")


def _check_runs(runs: Sequence[RunInput], instant: datetime) -> dict[str, RunInput]:
    by_key: dict[str, RunInput] = {}
    pairs: dict[tuple[str, str, datetime], str] = {}
    for run in runs:
        if run.key in by_key:
            raise _refuse(run.where, f"duplicate run {run.key}")
        by_key[run.key] = run
        if run.scope not in run.scopes:
            raise _refuse(run.where, f"scope {run.scope} is outside routine {run.routine}'s scopes")
        if run.at > instant:
            raise _refuse(run.where, f"run {run.key} is dated after the apply")
        pair = (run.routine, run.scope, run.at)
        if pair in pairs:
            raise _refuse(run.where, f"run {run.key} repeats run {pairs[pair]} of {run.routine} over {run.scope}")
        pairs[pair] = run.key
    for run in runs:
        if run.mode == "delta" and not any(
            other.routine == run.routine and other.scope == run.scope and other.at < run.at for other in runs
        ):
            raise _refuse(run.where, f"delta run {run.key} has no earlier run of {run.routine} over {run.scope}")
    return by_key


def _blank(value: str | None) -> bool:
    return not (value or "").strip()


@dataclass(frozen=True)
class _Event:
    at: datetime
    #: Declared facts apply before a delivery or a proposal's check at the same instant.
    rank: int
    sequence: int
    finding: str
    kind: str
    source: FactInput | ProposalInput | None


def _declared_events(
    findings: Sequence[FindingInput], runs: Mapping[str, RunInput], instant: datetime
) -> tuple[list[_Event], dict[str, tuple[str, str]]]:
    keys = {finding.key for finding in findings}
    homes: dict[str, tuple[str, str]] = {}
    events: list[_Event] = []
    named: set[tuple[str, str]] = set()
    seen: set[str] = set()
    for finding in findings:
        if finding.key in seen:
            raise _refuse(finding.where, f"duplicate finding {finding.key}")
        seen.add(finding.key)
        for name, value in (("class", finding.class_), ("locus", finding.locus), ("summary", finding.summary)):
            if _blank(value):
                raise _refuse((finding.field_where or {}).get(name, finding.where), f"{name} must not be blank")
        opening = runs.get(finding.opened_by)
        if opening is None:
            raise _refuse(finding.where, f"unresolved run reference {finding.opened_by}")
        homes[finding.key] = (opening.routine, opening.scope)
        named.add((opening.key, finding.key))
        events.append(_Event(opening.at, 0, len(events), finding.key, "add", None))
        previous = opening.at
        for fact in finding.facts:
            if fact.kind in RUN_KINDS:
                run = runs.get(fact.run or "")
                if run is None:
                    raise _refuse(fact.where, f"unresolved run reference {fact.run}")
                if (run.key, finding.key) in named:
                    raise _refuse(fact.where, f"run {run.key} names finding {finding.key} twice")
                named.add((run.key, finding.key))
                if (run.routine, run.scope) != homes[finding.key]:
                    raise _refuse(
                        fact.where,
                        f"run {run.key} is of {run.routine} over {run.scope}, not finding {finding.key}'s"
                        f" {homes[finding.key][0]} over {homes[finding.key][1]}",
                    )
                at = run.at
            else:
                assert fact.at is not None
                at = fact.at
                if at > instant:
                    raise _refuse(fact.where, f"{fact.kind} is dated after the apply")
            if (fact.kind != "observed") and _blank(fact.note):
                raise _refuse(fact.where, f"{fact.kind} requires a note")
            if fact.kind == "superseded":
                if fact.into == finding.key:
                    raise _refuse(fact.where, f"finding {finding.key} cannot supersede itself")
                if fact.into not in keys:
                    raise _refuse(fact.where, f"unresolved finding reference {fact.into}")
            if at <= previous:
                raise _refuse(fact.where, f"{fact.kind} is not after the fact before it on finding {finding.key}")
            previous = at
            events.append(_Event(at, 0, len(events), finding.key, fact.kind, fact))
    return events, homes


def _proposal_events(
    proposals: Sequence[ProposalInput], homes: Mapping[str, tuple[str, str]], instant: datetime, start: int
) -> list[_Event]:
    events: list[_Event] = []
    for proposal in proposals:
        cited: set[str] = set()
        for key in proposal.findings:
            if key in cited:
                raise _refuse(proposal.findings_where, f"proposal {proposal.key} cites finding {key} twice")
            cited.add(key)
            if key not in homes:
                raise _refuse(proposal.findings_where, f"unresolved finding reference {key}")
            if homes[key][0] != proposal.routine:
                raise _refuse(
                    proposal.findings_where, f"finding {key} is of routine {homes[key][0]}, not {proposal.routine}"
                )
            events.append(_Event(proposal.at, 2, start + len(events), key, "cited", proposal))
        if proposal.delivered is not None:
            if proposal.closed_at is None or proposal.delivered <= proposal.closed_at:
                raise _refuse(proposal.delivered_where, "delivered must be after the closure")
            if proposal.delivered > instant:
                raise _refuse(proposal.delivered_where, "delivered is dated after the apply")
            events.extend(
                _Event(proposal.delivered, 1, start + len(events) + index, key, "delivered", proposal)
                for index, key in enumerate(proposal.findings)
            )
    return events


def replay(
    runs: Sequence[RunInput],
    findings: Sequence[FindingInput],
    proposals: Sequence[ProposalInput],
    instant: datetime,
) -> History:
    """Check every run, finding and proposal link and replay their facts in time order."""
    by_run = _check_runs(runs, instant)
    events, homes = _declared_events(findings, by_run, instant)
    events.extend(_proposal_events(proposals, homes, instant, len(events)))
    states: dict[str, str] = {}
    closers: dict[str, str | None] = {}
    written: list[FactRecord] = []
    for event in sorted(events, key=lambda e: (e.at, e.rank, e.sequence)):
        state = states.get(event.finding)
        source = event.source
        if event.kind == "cited":
            assert isinstance(source, ProposalInput)
            if state is None:
                raise _refuse(source.findings_where, f"finding {event.finding} is not opened at proposal {source.key}")
            if state in EXIT_KINDS:
                raise _refuse(source.findings_where, f"finding {event.finding} is already {state} at {source.key}")
            continue
        if event.kind == "add":
            states[event.finding] = "live"
            written.append(FactRecord(event.finding, "add", event.at, run=_opening(findings, event.finding)))
            continue
        if event.kind == "delivered":
            assert isinstance(source, ProposalInput)
            if state != "live":
                continue
            states[event.finding] = "delivered"
            closers[event.finding] = source.closer
            written.append(
                FactRecord(
                    event.finding,
                    "delivered",
                    event.at,
                    note=source.delivered_note,
                    actor=source.closer,
                    proposal=source.key,
                )
            )
            continue
        assert isinstance(source, FactInput) and state is not None
        if state not in FINDING_TRANSITIONS[source.kind]:
            reason = "it is already live" if source.kind == "reopened" else f"it is {state}"
            raise _refuse(source.where, f"{source.kind} is not allowed on finding {event.finding}: {reason}")
        if source.kind == "superseded":
            into = source.into or ""
            if states.get(into) != "live":
                raise _refuse(source.where, f"finding {into} is not live and cannot absorb {event.finding}")
        kind: FindingFactKind = source.kind
        actor = source.actor
        if kind == "gone" and state == "delivered":
            kind, actor = "resolved", closers.get(event.finding)
        states[event.finding] = "live" if kind in LIVE_KINDS else kind
        written.append(
            FactRecord(
                event.finding,
                kind,
                event.at,
                note=source.note.strip() if source.note is not None else None,
                actor=actor,
                run=source.run,
                into=source.into,
            )
        )
    return History(tuple(written), _operations(runs, findings, written), states, homes)


def _opening(findings: Sequence[FindingInput], key: str) -> str:
    return next(finding.opened_by for finding in findings if finding.key == key)


def _operations(
    runs: Sequence[RunInput], findings: Sequence[FindingInput], facts: Sequence[FactRecord]
) -> dict[str, tuple[Operation, ...]]:
    order = {finding.key: index for index, finding in enumerate(findings)}
    operations: dict[str, list[Operation]] = {run.key: [] for run in runs}
    for fact in facts:
        if fact.run is None:
            continue
        op: Literal["add", "observed", "gone"] = (
            "add" if fact.kind == "add" else ("observed" if fact.kind == "observed" else "gone")
        )
        operations[fact.run].append(Operation(op, fact.finding, fact))
    return {
        key: tuple(sorted(items, key=lambda operation: order[operation.finding])) for key, items in operations.items()
    }
