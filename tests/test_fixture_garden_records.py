"""Garden runs and findings compose into the rows a delivery leaves, and a held history reconciles against them."""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import cast

import pytest

from blizzard_mock.mock_data.domain.facts import FactRow
from blizzard_mock.mock_data.domain.fixture.application import (
    ApplicationPlan,
    ApplicationRefusal,
    Intention,
    plan_application,
)
from blizzard_mock.mock_data.domain.fixture.garden_records import GardenRecords
from blizzard_mock.mock_data.domain.fixture.garden_run_rows import deliver_step
from blizzard_mock.mock_data.domain.fixture.gardening import GardeningHandler, GardeningSnapshot
from blizzard_mock.mock_data.domain.fixture.graph_structure import GraphEdge, GraphNode, GraphStructure
from blizzard_mock.mock_data.domain.fixture.persistence import LedgerEntry, StoreInputs
from blizzard_mock.mock_data.domain.fixture.records import compose_store_batch
from tests.test_fixture_garden_history import GRAPHS, NOW, SHELL, SOURCE, Empty, document

TENANT = "tn"
GRAPH = GraphStructure(
    "gr_review",
    "review",
    "nd_survey",
    (
        GraphNode("nd_survey", "survey", "runner", "worker", (("found", "cho_found"),)),
        GraphNode(
            "nd_deliver",
            "deliver",
            "hub",
            "worker",
            (("recorded", "cho_rec"), ("invalid", "cho_bad")),
            "garden-deliver",
        ),
    ),
    (
        GraphEdge("nd_survey", "cho_found", "deliver"),
        GraphEdge("nd_deliver", "cho_bad", "survey"),
        GraphEdge("nd_deliver", "cho_rec", "done", "done"),
    ),
)
GARDEN = """fixture: 1
kind: gardening
name: garden
scopes: [{slug: src, project: alpha}]
routines:
- {slug: audit, name: Audit, project: alpha, graph_name: review, default_scope_slug: src}
runs:
- {key: r1, routine: audit, at: -4d, measurement: '3 old'}
- {key: r2, routine: audit, at: -2d, mode: delta}
- {key: r3, routine: audit, at: -1d}
findings:
- key: f1
  class: dep
  locus: a.txt
  summary: Old.
  opened_by: r1
  facts:
  - {kind: gone, run: r3, note: bumped}
- key: f2
  class: dep
  locus: b.txt
  summary: Old too.
  opened_by: r1
  facts:
  - {kind: observed, run: r2}
  - {kind: resolved, by: op, at: -36h, note: fixed by hand}
- key: f3
  class: lint
  locus: c.txt
  summary: New.
  opened_by: r2
proposals:
- {key: p, routine: audit, class: dep, at: -3d, title: Bump, body: text, findings: [f1],
   closure: {kind: accepted, item_outcome: minted, by: op, at: -3d, delivered: -60h}}
"""


class Reader:
    def __init__(self, snapshot: GardeningSnapshot) -> None:
        self.held = snapshot

    def snapshot(self, keys: frozenset[tuple[str, str]]) -> GardeningSnapshot:
        return self.held


def plan(snapshot: GardeningSnapshot, garden: str = GARDEN) -> ApplicationPlan:
    documents = [document(SHELL, "shell.yaml"), document(GRAPHS, "graphs.yaml"), document(garden, SOURCE)]
    handlers = {"gardening": GardeningHandler(Reader(snapshot)), "graphs": Empty(), "shell": Empty()}
    return plan_application(documents, handlers)


def empty() -> GardeningSnapshot:
    return GardeningSnapshot(
        config={},
        instant=NOW,
        person_ids={"op": "usr_op"},
        users=[{"username": "op", "id": "usr_op"}],
        graph_structures={"review": GRAPH},
    )


def resolved(intentions: Sequence[Intention]) -> list[Intention]:
    """The intentions as the write phase leaves them: the closer's id on the proposal, ids on finding facts."""
    out: list[Intention] = []
    for item in intentions:
        if item.kind == "proposal" and item.action == "create":
            item = replace(item, context={**item.context, "project_id": "prj", "closure_actor_id": "usr_op"})
        if item.kind == "finding":
            item = replace(item, context={**item.context, "actor_ids": {"op": "usr_op"}})
        out.append(item)
    return out


def compose(intentions: Sequence[Intention], ledger: Mapping[tuple[str, str, str, str], LedgerEntry] | None = None):
    minted = {
        (kind, key): f"{prefix}_{key}"
        for kind, prefix in (("run", "ch"), ("finding", "fin"), ("proposal", "gprop"))
        for key in ("r1", "r2", "r3", "f1", "f2", "f3", "p")
    }
    inputs = StoreInputs(
        TENANT,
        NOW,
        minted,
        {},
        {("project", "alpha"): "prj", ("urgency", "standard"): "urg"},
        graphs={"review": GRAPH},
        scopes={("prj", "src"): "scp_src"},
    )
    return compose_store_batch((GardenRecords(),), resolved(intentions), ledger or {}, inputs)


def table(rows: Sequence[FactRow], name: str) -> list[Mapping[str, object]]:
    return [row.values for row in rows if row.table == name]


def held(rows: Sequence[FactRow], entries: Sequence[LedgerEntry]) -> GardeningSnapshot:
    """What the store read gives back after ``rows`` land and ``entries`` are recorded done."""
    sets = {str(r["finding_set_id"]): str(r["chunk_id"]) for r in table(rows, "finding_sets")}
    facts = [{**fact, "id": index} for index, fact in enumerate(table(rows, "finding_facts"), 1)]
    items = {str(r["ref"]): r for r in table(rows, "work_items")}
    refs = {str(r["chunk_id"]): str(r["ref"]) for r in table(rows, "chunk_work_refs")}
    runs = {
        str(chunk["chunk_id"]): {
            "routine": items[refs[str(chunk["chunk_id"])]]["routine_name"],
            "scope": items[refs[str(chunk["chunk_id"])]]["scope_slug"],
            "mode": items[refs[str(chunk["chunk_id"])]]["run_mode"],
            "at": chunk["minted_at"],
            "measurement": next(
                s["measurement"] for s in table(rows, "finding_sets") if s["chunk_id"] == chunk["chunk_id"]
            ),
            "operations": [
                (fact["kind"], fact["finding_id"])
                for fact in facts
                if sets.get(str(fact["finding_set_id"])) == chunk["chunk_id"]
            ],
        }
        for chunk in table(rows, "chunks")
    }
    findings = {
        str(row["finding_id"]): {
            "class": row["class"],
            "locus": row["locus"],
            "summary": row["summary"],
            "routine": row["routine_name"],
            "scope": row["scope_slug"],
            "facts": [fact for fact in facts if fact["finding_id"] == row["finding_id"]],
        }
        for row in table(rows, "findings")
    }
    links: dict[str, list[str]] = {}
    for row in table(rows, "garden_proposal_findings"):
        links.setdefault(str(row["proposal_id"]), []).append(str(row["finding_id"]))
    proposals = {str(r["proposal_id"]): r for r in table(rows, "garden_proposals")}
    closures = {str(r["proposal_id"]): r for r in table(rows, "garden_proposal_closures")}
    done = [entry for entry in entries if entry.kind in {"run", "finding"}]
    return replace(
        empty(),
        record_ids={(e.kind, e.key): cast(str, e.minted_id) for e in done},
        record_times={(e.kind, e.key): e.created_at for e in done},
        runs=runs,
        findings=findings,
        set_chunks=sets,
        links=links,
        proposals=proposals,
        closures=closures,
        ledger_ids={e.key: cast(str, e.minted_id) for e in entries if e.kind == "proposal"},
        ledger_times={e.key: e.created_at for e in entries if e.kind == "proposal"},
    )


def written() -> tuple[ApplicationPlan, list[FactRow], list[LedgerEntry]]:
    result = plan(empty())
    batch = compose(result.intentions)
    return result, list(batch.rows), list(batch.entries)


def test_a_run_is_a_finished_chunk_with_only_its_delivery_step() -> None:
    _, rows, entries = written()
    chunk = next(r for r in table(rows, "chunks") if r["chunk_id"] == "ch_r1")
    assert chunk["minted_at"] == NOW - timedelta(days=4)
    assert (chunk["graph_id"], chunk["project_id"], chunk["urgency_id"]) == ("gr_review", "prj", "urg")
    item = next(r for r in table(rows, "work_items") if r["ref"] == "run-r1")
    assert item["author_kind"] == "user" and json.loads(str(item["author_payload"])) == {"user_id": "operator"}
    assert (item["closure"], item["title"], item["run_mode"]) == ("delivered", "Audit run (full)", "full")
    moves = [
        (t["from_node_id"], t["to_node_id"], t["choice_name"], t["runner_id"])
        for t in table(rows, "transitions")
        if t["chunk_id"] == "ch_r1"
    ]
    assert moves == [(None, "nd_deliver", None, "hub"), ("nd_deliver", "done", "recorded", "hub")]
    assert {r["ref"]: r["outcome"] for r in table(rows, "work_item_closures")} == {
        "run-r1": "closed",
        "run-r2": "closed",
        "run-r3": "closed",
    }
    assert not {row.table for row in rows} & {"delivery_landed", "close_intents"}
    assert {(e.kind, e.key, e.minted_id, e.state) for e in entries if e.kind != "proposal"} >= {
        ("run", "r1", "ch_r1", "pending"),
        ("finding", "f3", "fin_f3", "pending"),
    }


def test_the_delta_and_the_facts_share_one_order_and_facts_are_in_time_order() -> None:
    _, rows, _ = written()
    artifact = next(r for r in table(rows, "artifacts") if r["chunk_id"] == "ch_r1")
    delta = json.loads(str(artifact["data"]))
    assert (artifact["name"], artifact["node_id"], delta["measurement"]) == ("delta", "nd_deliver", "3 old")
    assert [entry["locus"] for entry in delta["findings"]] == ["a.txt", "b.txt"]
    set_id = next(s["finding_set_id"] for s in table(rows, "finding_sets") if s["chunk_id"] == "ch_r1")
    facts = table(rows, "finding_facts")
    assert [f["finding_id"] for f in facts if f["finding_set_id"] == set_id and f["kind"] == "add"] == [
        "fin_f1",
        "fin_f2",
    ]
    assert [f["recorded_at"] for f in facts] == sorted(cast(datetime, f["recorded_at"]) for f in facts)
    r3 = json.loads(str(next(r for r in table(rows, "artifacts") if r["chunk_id"] == "ch_r3")["data"]))
    assert r3["findings"] == [{"op": "gone", "id": "fin_f1", "note": "bumped"}]


def test_a_gone_on_a_delivered_finding_settles_resolved_and_a_person_fact_names_the_person() -> None:
    _, rows, _ = written()
    chain = [
        (f["kind"], f["actor"], f["note"], f["proposal_id"])
        for f in table(rows, "finding_facts")
        if f["finding_id"] == "fin_f1"
    ]
    assert chain == [
        ("add", None, None, None),
        ("delivered", "usr_op", "delivered by hub:gprop_p", "gprop_p"),
        ("resolved", "usr_op", "bumped", None),
    ]
    f2 = [(f["kind"], f["actor"]) for f in table(rows, "finding_facts") if f["finding_id"] == "fin_f2"]
    assert f2 == [("add", None), ("observed", None), ("resolved", "usr_op")]
    assert table(rows, "garden_proposal_findings") == [{"proposal_id": "gprop_p", "finding_id": "fin_f1"}]


def test_a_routine_graph_with_no_garden_deliver_node_is_refused_and_an_unreadable_one_is_provisional() -> None:
    bare = replace(GRAPH, nodes=GRAPH.nodes[:1], edges=GRAPH.edges[:1])
    assert deliver_step(bare) is None
    with pytest.raises(
        ApplicationRefusal, match=r"garden\.yaml:\d+: routine audit's graph review has no garden-deliver"
    ):
        plan(replace(empty(), graph_structures={"review": bare}))
    assert plan(replace(empty(), graph_structures={})).intentions


def test_a_rerun_against_the_written_history_writes_nothing() -> None:
    _, rows, entries = written()
    again = plan(held(rows, entries))
    actions = {(i.kind, i.key): i.action for i in again.intentions if i.kind in {"run", "finding", "proposal"}}
    assert set(actions.values()) == {"unchanged"}, actions
    assert not again.differences
    assert not compose(again.intentions).rows


def test_a_pending_record_is_adopted_with_rows_and_rewritten_under_its_id_without() -> None:
    _, rows, entries = written()
    snapshot = held(rows, entries)
    pending = replace(snapshot, record_ids={}, record_pending=snapshot.record_ids)
    adopted = {(i.kind, i.key): i.action for i in plan(pending).intentions if i.kind in {"run", "finding"}}
    assert set(adopted.values()) == {"adopt"}
    lost = replace(pending, runs={}, findings={})
    rerun = plan(lost)
    assert {i.action for i in rerun.intentions if i.kind in {"run", "finding"}} == {"create"}
    assert next(i for i in rerun.intentions if i.key == "r1").context["id"] == "ch_r1"


CHANGES: list[tuple[Callable[[str], str], str, str, str]] = [
    (lambda t: t.replace("measurement: '3 old'", "measurement: '4 old'"), "run", "r1", "measurement"),
    (lambda t: t.replace("summary: New.", "summary: Newer."), "finding", "f3", "summary"),
    (lambda t: t.replace("note: fixed by hand", "note: by hand"), "finding", "f2", "facts"),
    (lambda t: t.replace("findings: [f1],", "findings: [f1, f2],"), "proposal", "p", "findings"),
]


@pytest.mark.parametrize(("change", "kind", "key", "field"), CHANGES)
def test_a_changed_history_is_unreconciled_and_holds_back_what_ties_to_it(
    change: Callable[[str], str], kind: str, key: str, field: str
) -> None:
    _, rows, entries = written()
    addition = "- {key: f9, class: c, locus: z, summary: s, opened_by: r4}\n"
    text = change(GARDEN).replace("findings:\n- key: f1", "- {key: r4, routine: audit, at: -1h}\nfindings:\n- key: f1")
    text = text.replace("proposals:\n", addition + "proposals:\n")
    result = plan(held(rows, entries), text)
    # Citing f2 too would also deliver it, so its own history differs as well.
    assert (kind, key, field) in {(d.kind, d.key, d.field) for d in result.differences}
    actions = {(i.kind, i.key): i.action for i in result.intentions}
    assert actions[(kind, key)] == "unreconciled"
    # The new run and finding tie only to each other, so they are written.
    assert (actions[("run", "r4")], actions[("finding", "f9")]) == ("create", "create")


def test_a_new_run_observing_an_unreconciled_finding_is_not_written() -> None:
    _, rows, entries = written()
    text = GARDEN.replace("summary: New.", "summary: Newer.").replace(
        "findings:\n- key: f1", "- {key: r4, routine: audit, at: -1h}\nfindings:\n- key: f1"
    )
    text = text.replace("opened_by: r2\n", "opened_by: r2\n  facts:\n  - {kind: observed, run: r4}\n")
    result = plan(held(rows, entries), text)
    actions = {(i.kind, i.key): i.action for i in result.intentions}
    assert actions[("finding", "f3")] == actions[("run", "r4")] == "unreconciled"
    assert not any(row.table == "chunks" for row in compose(result.intentions).rows)
