"""Unit coverage for the live step-start composer and its release-optional write (``blizzard-mock:unit-test``).

``compose_step_start`` mirrors the hub's step-start backfill over a chunk's already-composed rows: a live row at a
runner's worker-judged node under a live route, entered by the newest movement or by a later claim, and none on an
ended chunk, at a gate, at a hub step, or without a live route. The reflection adapter omits ``step_starts`` rows from a
store migrated to a hub release before the table, and writes them to one that has it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Column, DateTime, ForeignKey, MetaData, String, Table, create_engine, select

from blizzard_mock.mock_data.domain.facts import FactRow
from blizzard_mock.mock_data.domain.hub.step_start_seed import StepNode, compose_step_start
from blizzard_mock.mock_data.domain.schema_contract import SchemaDriftError
from blizzard_mock.mock_data.domain.seeding import RELEASE_OPTIONAL_TABLES
from blizzard_mock.mock_data.internal.reflected_store import ReflectedStore, create_seed_engine

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_CHUNK = "ch_1"
_NODES = {
    "nd_build": StepNode("runner", "worker"),
    "nd_gate": StepNode("runner", "human"),
    "nd_deliver": StepNode("hub", "worker"),
}


def _at(seconds: int) -> datetime:
    return _T0 + timedelta(seconds=seconds)


def _transition(to: str, at: int, *, epoch: int = 1, transition_id: str = "tr_1") -> FactRow:
    return FactRow(
        "transitions",
        {"transition_id": transition_id, "chunk_id": _CHUNK, "to_node_id": to, "epoch": epoch, "recorded_at": _at(at)},
    )


def _claim(at: int, route_id: str = "route_1", seq: int = 1) -> FactRow:
    return FactRow("route_created", {"route_id": route_id, "chunk_id": _CHUNK, "created_at": _at(at), "seq": seq})


def _released(at: int, seq: int = 3) -> FactRow:
    return FactRow("route_released", {"chunk_id": _CHUNK, "released_at": _at(at), "seq": seq})


def _start(*rows: FactRow) -> FactRow | None:
    return compose_step_start(
        rows, chunk_id=_CHUNK, entry_node_id="nd_build", nodes=_NODES, start_id=lambda at: f"sst_{at:%S}"
    )


def test_a_claim_before_the_newest_movement_is_entered_by_the_movement() -> None:
    row = _start(_claim(3), _transition("nd_build", 4))
    assert row == FactRow(
        "step_starts",
        {
            "start_id": "sst_04",
            "chunk_id": _CHUNK,
            "node_id": "nd_build",
            "entered_by": "transition:tr_1",
            "user_id": None,
            "started_at": _at(4),
            "ended_at": None,
        },
    )


def test_a_claim_after_the_newest_movement_is_entered_by_the_claim() -> None:
    row = _start(_transition("nd_build", 2), _claim(5))
    assert row is not None
    assert (row.values["entered_by"], row.values["started_at"]) == ("claim:route_1", _at(5))


def test_a_chunk_never_moved_is_entered_by_its_claim_at_the_entry_node() -> None:
    row = _start(_claim(3))
    assert row is not None
    assert (row.values["node_id"], row.values["entered_by"]) == ("nd_build", "claim:route_1")


def test_the_newest_movement_names_the_node() -> None:
    row = _start(_claim(1), _transition("nd_gate", 2, transition_id="tr_a"), _transition("nd_build", 3, epoch=2))
    assert row is not None
    assert row.values["node_id"] == "nd_build"


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param((_transition("nd_build", 2),), id="no route"),
        pytest.param((_claim(1), _released(2), _transition("nd_build", 3)), id="route released"),
        pytest.param((_claim(1), _transition("nd_gate", 2)), id="gate"),
        pytest.param((_claim(1), _transition("nd_deliver", 2)), id="hub step"),
        pytest.param((_claim(1), _transition("done", 2)), id="terminal"),
        pytest.param(
            (_claim(1), _transition("nd_build", 2), FactRow("chunk_stopped", {"chunk_id": _CHUNK})), id="stopped"
        ),
        pytest.param(
            (_claim(1), _transition("nd_build", 2), FactRow("chunk_completed", {"chunk_id": _CHUNK})), id="completed"
        ),
    ],
)
def test_no_live_row_where_the_hub_holds_none(rows: tuple[FactRow, ...]) -> None:
    assert _start(*rows) is None


def test_another_chunks_rows_are_not_read() -> None:
    other = FactRow("route_created", {"route_id": "route_x", "chunk_id": "ch_2", "created_at": _at(1), "seq": 1})
    assert _start(other, _transition("nd_build", 2)) is None


# --- release-optional write ---------------------------------------------------


def _store(tmp_path: Path, *, with_step_starts: bool) -> tuple[str, MetaData]:
    url = f"sqlite:///{tmp_path}/hub.db"
    meta = MetaData()
    Table("chunks", meta, Column("chunk_id", String, primary_key=True), Column("minted_at", DateTime, nullable=False))
    if with_step_starts:
        Table(
            "step_starts",
            meta,
            Column("start_id", String, primary_key=True),
            Column("chunk_id", String, ForeignKey("chunks.chunk_id"), nullable=False),
            Column("node_id", String, nullable=False),
            Column("entered_by", String, nullable=False),
            Column("user_id", String, nullable=True),
            Column("started_at", DateTime, nullable=False),
            Column("ended_at", DateTime, nullable=True),
        )
    meta.create_all(create_engine(url))
    return url, meta


def _rows() -> list[FactRow]:
    start = _start(_claim(3))
    assert start is not None
    return [FactRow("chunks", {"chunk_id": _CHUNK, "minted_at": _T0}), start]


def test_step_starts_is_release_optional() -> None:
    assert "step_starts" in RELEASE_OPTIONAL_TABLES


def test_a_store_without_step_starts_takes_the_other_rows(tmp_path: Path) -> None:
    url, meta = _store(tmp_path, with_step_starts=False)
    store = ReflectedStore(create_seed_engine(url))
    store.validate_fixture_rows(_rows())
    store.write(_rows())
    with create_engine(url).connect() as conn:
        assert conn.execute(select(meta.tables["chunks"].c.chunk_id)).scalars().all() == [_CHUNK]


def test_a_store_without_step_starts_and_only_its_rows_writes_nothing(tmp_path: Path) -> None:
    url, _ = _store(tmp_path, with_step_starts=False)
    ReflectedStore(create_seed_engine(url)).write(_rows()[1:])


def test_a_store_with_step_starts_takes_its_row(tmp_path: Path) -> None:
    url, meta = _store(tmp_path, with_step_starts=True)
    ReflectedStore(create_seed_engine(url)).write(_rows())
    table = meta.tables["step_starts"]
    with create_engine(url).connect() as conn:
        found = conn.execute(select(table.c.chunk_id, table.c.entered_by, table.c.ended_at)).all()
    assert [tuple(row) for row in found] == [(_CHUNK, "claim:route_1", None)]


def test_a_table_outside_the_optional_set_still_refuses_when_absent(tmp_path: Path) -> None:
    url, _ = _store(tmp_path, with_step_starts=False)
    with pytest.raises(SchemaDriftError, match="route_created"):
        ReflectedStore(create_seed_engine(url)).write([_claim(1)])
