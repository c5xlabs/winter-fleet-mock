"""Compose a chunk's live ``step_starts`` row from the facts already composed for it (``bzh:facts-not-status``).

The hub opens a step start when a visit begins; a seed that writes a chunk's facts directly writes the live row the
hub's own backfill would leave beside them. A chunk not ended stands where its newest movement — transition, migration,
or restart, ordered by (recorded_at, epoch, family) — put it, else at its graph's entry node. It holds a live row there
when that node is a runner's, judged by a worker, and a route not released holds the chunk. The row is entered by the
newest movement, or by the live route's claim when that came later or the chunk never moved. A seed writes no hub
turns, so a hub step holds no row, and a gate holds none.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from blizzard_mock.mock_data.domain.facts import FactRow

STEP_STARTS_TABLE = "step_starts"
#: The hub's reserved terminal node, mirrored independently.
_TERMINAL = "done"
#: The tables whose row beside a chunk ends it.
_ENDED_TABLES = ("chunk_completed", "chunk_stopped", "chunk_deleted", "chunk_grouped")


@dataclass(frozen=True)
class StepNode:
    """The facets of a node that decide whether a claim starts a visit there."""

    executor: str
    judged_by: str

    @property
    def starts_on_claim(self) -> bool:
        return self.executor == "runner" and self.judged_by == "worker"


@dataclass(frozen=True)
class _Movement:
    at: datetime
    epoch: int
    rank: int
    ref: str
    node_id: str


def _of(rows: Iterable[FactRow], table: str, chunk_id: str) -> list[Mapping[str, object]]:
    return [row.values for row in rows if row.table == table and row.values.get("chunk_id") == chunk_id]


def _movements(rows: Sequence[FactRow], chunk_id: str) -> list[_Movement]:
    families = (
        ("transitions", "transition", "transition_id", "to_node_id"),
        ("chunk_migrations", "migration", "migration_id", "landed_node_id"),
        ("chunk_restarts", "restart", "id", "to_node_id"),
    )
    found: list[_Movement] = []
    for rank, (table, kind, key, column) in enumerate(families):
        for values in _of(rows, table, chunk_id):
            target = values.get(column)
            if target is None or values.get(key) is None:
                continue
            at = values["recorded_at"]
            assert isinstance(at, datetime)
            found.append(_Movement(at, int(str(values["epoch"])), rank, f"{kind}:{values[key]}", str(target)))
    return found


def _live_claim(rows: Sequence[FactRow], chunk_id: str) -> Mapping[str, object] | None:
    def order(values: Mapping[str, object], column: str) -> tuple[datetime, int]:
        at = values[column]
        assert isinstance(at, datetime)
        return at, int(str(values["seq"]))

    created = max(_of(rows, "route_created", chunk_id), key=lambda v: order(v, "created_at"), default=None)
    if created is None:
        return None
    claimed = order(created, "created_at")
    released = any(order(v, "released_at") > claimed for v in _of(rows, "route_released", chunk_id))
    return None if released else created


def compose_step_start(
    rows: Sequence[FactRow],
    *,
    chunk_id: str,
    entry_node_id: str,
    nodes: Mapping[str, StepNode],
    start_id: Callable[[datetime], str],
) -> FactRow | None:
    """The live ``step_starts`` row the hub would hold beside ``chunk_id``'s ``rows``, or ``None`` where it would hold
    none. ``nodes`` maps each node id of the chunk's graph to its facets; ``start_id`` mints the row's id from its start
    instant."""
    if any(_of(rows, table, chunk_id) for table in _ENDED_TABLES):
        return None
    movements = _movements(rows, chunk_id)
    newest = max(movements, key=lambda m: (m.at, m.epoch, m.rank, m.ref), default=None)
    node_id = entry_node_id if newest is None else newest.node_id
    if node_id == _TERMINAL:
        return None
    node = nodes.get(node_id)
    claim = _live_claim(rows, chunk_id)
    if node is None or not node.starts_on_claim or claim is None:
        return None
    claimed_at = claim["created_at"]
    assert isinstance(claimed_at, datetime)
    if newest is None or claimed_at > newest.at:
        entered_by, started_at = f"claim:{claim['route_id']}", claimed_at
    else:
        entered_by, started_at = newest.ref, newest.at
    return FactRow(
        STEP_STARTS_TABLE,
        {
            "start_id": start_id(started_at),
            "chunk_id": chunk_id,
            "node_id": node_id,
            "entered_by": entered_by,
            "user_id": None,
            "started_at": started_at,
            "ended_at": None,
        },
    )
