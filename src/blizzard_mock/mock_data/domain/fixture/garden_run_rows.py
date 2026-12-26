"""A garden run's rows and its findings' rows, as the hub's own delivery would have left them.

A run is a finished chunk whose only recorded step is its routine graph's ``garden-deliver`` node: one hub-owned
visit that leaves by the node's choice to ``done``. Its work item is already closed, so no close intent is pending.
Only the chunk id and each finding id are minted; every other id is derived from the chunk, so a retry rebuilds the
same rows.
"""

import json
import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from blizzard_mock.clock import FixedClock
from blizzard_mock.mock_data.domain.hub.accountable_seed import accountable_row

from ..facts import FactRow
from ..hub.artifact_seed import ASSET, compose_artifact
from ..hub.lease_seed import HUB_RUNNER_ID, compose_lease_rows
from ..ids import ARTIFACT_PREFIX, FINDING_SET_PREFIX, WORK_ITEM_PREFIX
from .activity.rows import derived_id, transition_row
from .activity.snapshot import HUB_SOURCE
from .activity.timeline import STEP, TERMINAL
from .enums import FindingFactKind
from .graph_structure import GraphNode, GraphStructure

#: The hub action of the node a routine run delivers its finding set at.
GARDEN_DELIVER = "garden-deliver"
#: The artifact a run's finding set is read back from.
DELTA = "delta"
#: Who a seeded run's work item is recorded as authored by.
_AUTHOR_PAYLOAD = json.dumps({"user_id": "operator"})
_EPOCH = 1


def run_ref(key: str) -> str:
    """A run's work-item ref in the ``hub`` source: never all digits, so no ref the hub issues can collide with it."""
    return f"run-{key}"


def delivery_label(proposal_id: str) -> str:
    """The note a delivered fact carries: the minted item as the ``hub`` source displays it."""
    return f"delivered by {HUB_SOURCE}:{proposal_id}"


def deliver_step(graph: GraphStructure) -> tuple[GraphNode, str] | None:
    """The graph's ``garden-deliver`` node and the name of its choice to ``done``; ``None`` when it has neither."""
    for node in graph.nodes:
        if node.action != GARDEN_DELIVER:
            continue
        names = {choice_id: name for name, choice_id in node.choices}
        for edge in graph.edges_from(node.node_id):
            if edge.to_node_name == TERMINAL or edge.target_kind == TERMINAL:
                return node, names.get(edge.choice_id, edge.choice_id)
    return None


@dataclass(frozen=True)
class RunPlacement:
    """Where one run's rows sit: its minted chunk and the ids its rows name."""

    key: str
    chunk_id: str
    graph: GraphStructure
    project_id: str
    urgency_id: str
    scope_id: str
    scope_slug: str
    routine: str
    #: The routine's display name, which the work item's title carries.
    routine_name: str
    mode: Literal["full", "delta"]
    measurement: str | None
    at: datetime


@dataclass(frozen=True)
class DeltaEntry:
    """One entry of a run's delivered finding set, in the order the artifact names it."""

    op: Literal["add", "observed", "gone"]
    finding_id: str
    class_: str = ""
    locus: str = ""
    summary: str = ""
    note: str | None = None


@dataclass(frozen=True)
class FindingPlacement:
    finding_id: str
    project_id: str
    scope_id: str
    scope_slug: str
    routine: str
    class_: str
    locus: str
    summary: str


@dataclass(frozen=True)
class PlacedFact:
    """One finding fact with every reference resolved to an id."""

    finding_id: str
    kind: FindingFactKind
    at: datetime
    note: str | None = None
    actor: str | None = None
    proposal_id: str | None = None
    superseded_by: str | None = None
    finding_set_id: str | None = None


def finding_set_id(chunk_id: str, at: datetime) -> str:
    return derived_id(FINDING_SET_PREFIX, chunk_id, "finding-set", at)


def delta_content(scope: str, measurement: str | None, entries: Sequence[DeltaEntry]) -> str:
    """The ``delta`` artifact's finding-delta document; its ``add`` entries pair with the set's ``add`` facts by
    position."""
    findings: list[dict[str, object]] = []
    for entry in entries:
        if entry.op == "add":
            findings.append({"op": "add", "class": entry.class_, "locus": entry.locus, "summary": entry.summary})
        elif entry.op == "observed":
            findings.append({"op": "observed", "id": entry.finding_id})
        else:
            findings.append({"op": "gone", "id": entry.finding_id, "note": entry.note})
    return json.dumps({"scope": scope, "revisions": {}, "measurement": measurement, "findings": findings})


def run_rows(run: RunPlacement, entries: Sequence[DeltaEntry]) -> list[FactRow]:
    """Every row of one run but its finding facts: chunk, work item, delivery visit, ``delta`` artifact and set."""
    step = deliver_step(run.graph)
    if step is None:
        raise ValueError(f"graph {run.graph.name} has no {GARDEN_DELIVER} node with a choice to {TERMINAL}")
    node, choice = step
    chunk_id, at, ended, ref = run.chunk_id, run.at, run.at + STEP, run_ref(run.key)
    work_item_id = derived_id(WORK_ITEM_PREFIX, chunk_id, "work-item", at)
    artifact = compose_artifact(
        chunk_id=chunk_id,
        node_id=node.node_id,
        node_name=node.name,
        epoch=_EPOCH,
        name=DELTA,
        kind=ASSET,
        seq=1,
        clock=FixedClock(at),
        rng=random.Random(f"{chunk_id}/{ARTIFACT_PREFIX}/{DELTA}"),
        content=delta_content(run.scope_slug, run.measurement, entries),
    )

    def transition(source: str | None, target: str, choice: str | None, when: datetime) -> FactRow:
        return transition_row(
            chunk_id,
            run.graph.graph_id,
            source=source,
            target=target,
            choice=choice,
            epoch=_EPOCH,
            author=HUB_RUNNER_ID,
            at=when,
        )

    return [
        FactRow(
            "chunks",
            {
                "chunk_id": chunk_id,
                "graph_id": run.graph.graph_id,
                "minted_at": at,
                "project_id": run.project_id,
                "urgency_id": run.urgency_id,
            },
        ),
        accountable_row(chunk_id, at=at, project_id=run.project_id),
        FactRow("chunk_work_refs", {"chunk_id": chunk_id, "source": HUB_SOURCE, "ref": ref}),
        FactRow(
            "work_items",
            {
                "work_item_id": work_item_id,
                "source": HUB_SOURCE,
                "ref": ref,
                "title": f"{run.routine_name} run ({run.mode})",
                "body": f"{run.routine_name} over {run.scope_slug}",
                "author_kind": "user",
                "author_payload": _AUTHOR_PAYLOAD,
                "stated_priority": None,
                "created_at": at,
                "edited_at": at,
                "closed_at": ended,
                "closure": "delivered",
                "routine_name": run.routine,
                "scope_slug": run.scope_slug,
                "run_mode": run.mode,
                "project_id": run.project_id,
            },
        ),
        FactRow(
            "work_item_runs",
            {
                "work_item_id": work_item_id,
                "routine_name": run.routine,
                "scope_id": run.scope_id,
                "mode": run.mode,
                "project_id": run.project_id,
                "cadence_id": None,
                "chore_id": None,
            },
        ),
        FactRow("chunk_promoted", {"chunk_id": chunk_id, "promoted_at": at}),
        *compose_lease_rows(chunk_id=chunk_id, epoch=_EPOCH, runner_id=HUB_RUNNER_ID, minted_at=at),
        transition(None, node.node_id, None, at),
        artifact,
        FactRow(
            "finding_sets",
            {
                "finding_set_id": finding_set_id(chunk_id, at),
                "artifact_id": artifact.values["artifact_id"],
                "chunk_id": chunk_id,
                "scope_id": run.scope_id,
                "scope_slug": run.scope_slug,
                "routine_name": run.routine,
                "revisions": "{}",
                "measurement": run.measurement,
                "project_id": run.project_id,
            },
        ),
        transition(node.node_id, TERMINAL, choice, ended),
        FactRow(
            "work_item_closures",
            {
                "chunk_id": chunk_id,
                "source": HUB_SOURCE,
                "ref": ref,
                "outcome": "closed",
                "reason": None,
                "recorded_at": ended,
            },
        ),
    ]


def finding_row(finding: FindingPlacement) -> FactRow:
    return FactRow(
        "findings",
        {
            "finding_id": finding.finding_id,
            "routine_name": finding.routine,
            "scope_id": finding.scope_id,
            "scope_slug": finding.scope_slug,
            "class": finding.class_,
            "locus": finding.locus,
            "summary": finding.summary,
            "introduced": None,
            "introduced_at": None,
            "source": "routine",
            "severity": None,
            "raised_by_chunk_id": None,
            "project_id": finding.project_id,
        },
    )


def fact_rows(facts: Sequence[PlacedFact]) -> list[FactRow]:
    """Finding facts in the order given, which is the order the hub reads each chain in: time order."""
    return [
        FactRow(
            "finding_facts",
            {
                "finding_id": fact.finding_id,
                "kind": fact.kind,
                "recorded_at": fact.at,
                "note": fact.note,
                "actor": fact.actor,
                "proposal_id": fact.proposal_id,
                "superseded_by": fact.superseded_by,
                "finding_set_id": fact.finding_set_id,
                "ref": None,
            },
        )
        for fact in facts
    ]


def link_rows(proposal_id: str, finding_ids: Sequence[str]) -> list[FactRow]:
    return [
        FactRow("garden_proposal_findings", {"proposal_id": proposal_id, "finding_id": finding_id})
        for finding_id in finding_ids
    ]
