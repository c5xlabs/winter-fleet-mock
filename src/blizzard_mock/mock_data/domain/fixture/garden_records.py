"""The gardening kind's store contribution: historical proposals and their closures, and routine runs and their
findings, as rows and ledger reservations.

A proposal, run and finding each reserve the id they are minted under; a run's chunk id is the only id its rows mint,
and every finding fact is written in the order the hub reads a chain in, time order.
"""

from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from typing import Literal, cast

from .. import ids
from ..facts import FactRow
from .application import Intention
from .garden_history import FactRecord, Operation
from .garden_run_rows import (
    DeltaEntry,
    FindingPlacement,
    PlacedFact,
    RunPlacement,
    delivery_label,
    fact_rows,
    finding_row,
    finding_set_id,
    link_rows,
    run_rows,
)
from .persistence import EntropyNeed, LedgerEntry, StoreBatch, StoreInputs
from .time import resolve_fixture_instant

_PREFIXES = {"proposal": ids.GARDEN_PROPOSAL_PREFIX, "run": ids.CHUNK_PREFIX, "finding": ids.FINDING_PREFIX}


def _work(
    intentions: Sequence[Intention],
    tenant: str,
    ledger: Mapping[tuple[str, str, str, str], LedgerEntry],
) -> Iterator[tuple[Intention, LedgerEntry | None]]:
    for item in intentions:
        if item.kind not in GardenRecords.kinds or item.action in {"unchanged", "unreconciled"}:
            continue
        previous = ledger.get((tenant, item.kind, item.key, "hub"))
        if item.action == "create" and previous is not None and previous.state == "done":
            previous = None
        yield item, previous


def _hub_id(inputs: StoreInputs, kind: str, key: str) -> str:
    found = inputs.hub_ids.get((kind, key))
    if found is None:
        raise ValueError(f"the hub holds no {kind} {key}")
    return found


class GardenRecords:
    kinds = frozenset({"proposal", "run", "finding"})

    def entropy(
        self,
        intentions: Sequence[Intention],
        tenant: str,
        ledger: Mapping[tuple[str, str, str, str], LedgerEntry],
    ) -> tuple[EntropyNeed, ...]:
        return tuple(
            EntropyNeed(item.kind, item.key, _PREFIXES[item.kind], False)
            for item, previous in _work(intentions, tenant, ledger)
            if not item.context.get("id") and not (previous and previous.minted_id)
        )

    def compose(
        self,
        intentions: Sequence[Intention],
        ledger: Mapping[tuple[str, str, str, str], LedgerEntry],
        inputs: StoreInputs,
    ) -> StoreBatch:
        instant = inputs.instant
        timestamp = instant.isoformat()
        work = list(_work(intentions, inputs.tenant, ledger))
        # Every record's id, whether this batch writes it or the store already holds it.
        identities = {
            (item.kind, item.key): str(item.context["id"])
            for item in intentions
            if item.kind in self.kinds and item.context.get("id")
        }
        for item, previous in work:
            identities[(item.kind, item.key)] = str(
                item.context.get("id")
                or (previous.minted_id if previous else "")
                or inputs.identities[(item.kind, item.key)]
            )
        rows: list[FactRow] = []
        entries: list[LedgerEntry] = []
        creates: list[Intention] = []
        for item, previous in work:
            entries.append(
                LedgerEntry(
                    inputs.tenant,
                    item.kind,
                    item.key,
                    "hub",
                    identities[(item.kind, item.key)],
                    None,
                    "pending",
                    previous.created_at if previous else timestamp,
                )
            )
            if item.action != "create":
                continue
            creates.append(item)
            if item.kind == "proposal":
                anchor = datetime.fromisoformat(previous.created_at) if previous else instant
                rows += _proposal_rows(item, identities[("proposal", item.key)], inputs.tenant, anchor)
        rows += _history_rows(creates, intentions, identities, inputs)
        return StoreBatch(rows, entries)


def _proposal_rows(item: Intention, identity: str, tenant: str, anchor: datetime) -> list[FactRow]:
    rows = [
        FactRow(
            "garden_proposals",
            {
                "proposal_id": identity,
                "tenant_id": tenant,
                "project_id": item.context["project_id"],
                "origin": "routine-run",
                "routine_name": item.value["routine"],
                "created_by": None,
                "class": item.value["class"],
                "title": item.value["title"],
                "body": item.value["body"],
                "created_at": resolve_fixture_instant(str(item.value["at"]), anchor),
                "source_artifact_id": None,
                "ref": None,
            },
        )
    ]
    closure = cast("Mapping[str, object] | None", item.value.get("closure"))
    if closure is not None:
        minted = closure["kind"] == "accepted" and closure.get("item_outcome") == "minted"
        rows.append(
            FactRow(
                "garden_proposal_closures",
                {
                    "proposal_id": identity,
                    "tenant_id": tenant,
                    "closure": closure["kind"],
                    "reason": None,
                    "closed_by": item.context["closure_actor_id"],
                    "closed_at": resolve_fixture_instant(str(closure["at"]), anchor),
                    "item_outcome": closure.get("item_outcome"),
                    "source": "hub" if minted else None,
                    "ref": identity if minted else None,
                },
            )
        )
    return rows


def _history_rows(
    creates: Sequence[Intention],
    intentions: Sequence[Intention],
    identities: Mapping[tuple[str, str], str],
    inputs: StoreInputs,
) -> list[FactRow]:
    """The created runs' and findings' rows, their facts in history order, and the created proposals' links."""
    findings = {item.key: item for item in intentions if item.kind == "finding"}
    sets: dict[str, str] = {}
    rows: list[FactRow] = []
    for item in creates:
        if item.kind != "run":
            continue
        project_id = _hub_id(inputs, "project", str(item.context["project"]))
        graph = inputs.graphs.get(str(item.context["graph"]))
        if graph is None:
            raise ValueError(f"the hub holds no graph {item.context['graph']}")
        scope = str(item.value["scope"])
        at = datetime.fromisoformat(str(item.value["at"]))
        placement = RunPlacement(
            key=item.key,
            chunk_id=identities[("run", item.key)],
            graph=graph,
            project_id=project_id,
            urgency_id=_hub_id(inputs, "urgency", str(item.context["urgency"])),
            scope_id=_scope_id(inputs, project_id, scope),
            scope_slug=scope,
            routine=str(item.value["routine"]),
            routine_name=str(item.context["routine_name"]),
            mode=cast(Literal["full", "delta"], item.value["mode"]),
            measurement=cast("str | None", item.value.get("measurement")),
            at=at,
        )
        sets[item.key] = finding_set_id(placement.chunk_id, at)
        entries = [
            _entry(operation, identities[("finding", operation.finding)], findings[operation.finding])
            for operation in cast(Sequence[Operation], item.context["operations"])
        ]
        rows += run_rows(placement, entries)
    placed: list[tuple[int, PlacedFact]] = []
    for item in creates:
        if item.kind != "finding":
            continue
        project_id = _hub_id(inputs, "project", str(item.context["project"]))
        scope = str(item.context["scope"])
        finding_id = identities[("finding", item.key)]
        rows.append(
            finding_row(
                FindingPlacement(
                    finding_id=finding_id,
                    project_id=project_id,
                    scope_id=_scope_id(inputs, project_id, scope),
                    scope_slug=scope,
                    routine=str(item.context["routine"]),
                    class_=str(item.value["class"]),
                    locus=str(item.value["locus"]),
                    summary=str(item.value["summary"]),
                )
            )
        )
        actors = cast(Mapping[str, str], item.context.get("actor_ids", {}))
        for ordinal, fact in cast(Sequence[tuple[int, FactRecord]], item.context["facts"]):
            placed.append((ordinal, _place(fact, finding_id, actors, identities, sets)))
    rows += fact_rows([fact for _, fact in sorted(placed, key=lambda pair: pair[0])])
    for item in creates:
        if item.kind == "proposal":
            keys = cast(Sequence[str], item.context.get("finding_keys", ()))
            rows += link_rows(identities[("proposal", item.key)], [identities[("finding", key)] for key in keys])
    return rows


def _scope_id(inputs: StoreInputs, project_id: str, slug: str) -> str:
    found = inputs.scopes.get((project_id, slug))
    if found is None:
        raise ValueError(f"the hub holds no scope {slug}")
    return found


def _entry(operation: Operation, finding_id: str, finding: Intention) -> DeltaEntry:
    if operation.op == "add":
        return DeltaEntry(
            "add",
            finding_id,
            class_=str(finding.value["class"]),
            locus=str(finding.value["locus"]),
            summary=str(finding.value["summary"]),
        )
    return DeltaEntry(operation.op, finding_id, note=operation.fact.note if operation.op == "gone" else None)


def _place(
    fact: FactRecord,
    finding_id: str,
    actors: Mapping[str, str],
    identities: Mapping[tuple[str, str], str],
    sets: Mapping[str, str],
) -> PlacedFact:
    actor = None
    if fact.actor is not None:
        actor = actors.get(fact.actor)
        if actor is None:
            raise ValueError(f"hub identity missing for person {fact.actor}")
    if fact.kind == "delivered":
        proposal = identities[("proposal", cast(str, fact.proposal))]
        return PlacedFact(finding_id, "delivered", fact.at, delivery_label(proposal), actor, proposal)
    finding_set = None
    if fact.run is not None:
        finding_set = sets.get(fact.run)
        if finding_set is None:
            raise ValueError(f"finding {fact.finding} names run {fact.run}, which this apply does not write")
    return PlacedFact(
        finding_id,
        fact.kind,
        fact.at,
        fact.note,
        actor,
        superseded_by=identities[("finding", fact.into)] if fact.into is not None else None,
        finding_set_id=finding_set,
    )
