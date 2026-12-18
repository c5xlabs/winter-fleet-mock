"""Garden runs, findings and proposal links replay into one history, or refuse at the file and line at fault."""

import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from blizzard_mock.mock_data.domain.fixture.application import (
    ApplicationPlan,
    ApplicationRefusal,
    DeclarationView,
    Document,
    plan_application,
)
from blizzard_mock.mock_data.domain.fixture.garden_history import (
    FactInput,
    FindingInput,
    ProposalInput,
    RunInput,
    replay,
)
from blizzard_mock.mock_data.domain.fixture.gardening import GardeningHandler, GardeningSnapshot
from blizzard_mock.mock_data.domain.fixture.models import GardeningFixture
from blizzard_mock.mock_data.domain.fixture.prefix import prefix_fixtures
from blizzard_mock.mock_data.internal.fixture_loader import FixtureRefusal, parse_fixture
from blizzard_mock.mock_data.internal.fixture_locations import fixture_locations

NOW = datetime(2026, 1, 10, tzinfo=UTC)
SOURCE = "garden.yaml"
FULL_FORMAT = Path(__file__).resolve().parent / "support" / "full_format"

SHELL = """fixture: 1
kind: shell
name: shell
projects: [{slug: alpha}]
people: [{key: op, username: op, display_name: Op, email: op@example.com, role: admin}]
"""
GRAPHS = "fixture: 1\nkind: graphs\nname: graphs\ngraphs: [{definition: {name: review}}]\n"
GARDEN = """fixture: 1
kind: gardening
name: garden
scopes: [{slug: src, project: alpha}, {slug: lib, project: alpha}, {slug: other, project: alpha}]
routines:
- {slug: audit, project: alpha, graph_name: review, default_scope_slug: src, scopes: [src, lib]}
- {slug: lint, project: alpha, graph_name: review, default_scope_slug: src}
runs:
- {key: r1, routine: audit, at: -3d}
- {key: r2, routine: audit, at: -2d, mode: delta, measurement: '4 outdated'}
- {key: r3, routine: audit, at: -1d}
findings:
- key: f1
  class: dep
  locus: a.txt
  summary: Old.
  opened_by: r1
  facts:
  - {kind: observed, run: r2}
- key: f2
  class: dep
  locus: b.txt
  summary: Old too.
  opened_by: r1
"""


def document(text: str, source: str, variables: dict[str, str] | None = None) -> Document:
    fixture = parse_fixture(text, source, variables or {})
    lines = fixture_locations(text, source).lines

    def line_for(parts: tuple[str | int, ...]) -> int:
        while parts not in lines and parts:
            parts = parts[:-1]
        return lines.get(parts, 1)

    return Document(source, fixture, line_for)


class Reader:
    def snapshot(self, keys: frozenset[tuple[str, str]]) -> GardeningSnapshot:
        return GardeningSnapshot(config={}, instant=NOW)


class Empty:
    def validate(self, documents: Sequence[Document]) -> None:
        pass

    def plan(self, documents: Sequence[Document], prefix: str, declarations: DeclarationView) -> ApplicationPlan:
        return ApplicationPlan((), ())


def plan(garden: str, prefix: str = "") -> ApplicationPlan:
    documents = [document(SHELL, "shell.yaml"), document(GRAPHS, "graphs.yaml"), document(garden, SOURCE)]
    handlers = {"gardening": GardeningHandler(Reader()), "graphs": Empty(), "shell": Empty()}
    return plan_application(documents, handlers, prefix)


def line_of(text: str, needle: str) -> int:
    return next(number for number, line in enumerate(text.splitlines(), 1) if needle in line)


def _add_run(run: str) -> Callable[[str], str]:
    return lambda text: text.replace("findings:\n", f"- {run}\nfindings:\n")


def _f2_facts(*facts: str) -> Callable[[str], str]:
    return lambda text: text + "  facts:\n" + "".join(f"  - {fact}\n" for fact in facts)


def _proposal(body: str) -> Callable[[str], str]:
    return lambda text: (
        text + "proposals:\n- {key: p, routine: audit, class: dep, title: Bump, body: text, " + body + "}\n"
    )


REFUSALS: list[tuple[str, Callable[[str], str], str, str]] = [
    ("scope outside the routine's set", _add_run("{key: r9, routine: audit, scope: other, at: -1h}"), "r9",
     "scope other is outside routine audit's scopes"),
    ("two runs of a pair at one instant", _add_run("{key: r9, routine: audit, at: -3d}"), "r9",
     "run r9 repeats run r1"),
    ("delta with no earlier run", _add_run("{key: r9, routine: lint, at: -1h, mode: delta}"), "r9",
     "delta run r9 has no earlier run"),
    ("run after the apply", _add_run("{key: r9, routine: audit, at: +1h}"), "r9", "run r9 is dated after the apply"),
    ("fact after the apply", _f2_facts("{kind: resolved, by: op, at: +1h, note: x}"), "+1h",
     "resolved is dated after the apply"),
    ("fact not after its predecessor", _f2_facts("{kind: resolved, by: op, at: -3d, note: x}"), "-3d, note",
     "resolved is not after the fact before it"),
    ("run naming a finding twice", _f2_facts("{kind: observed, run: r1}"), "run: r1}",
     "run r1 names finding f2 twice"),
    ("run of another routine",
     lambda text: _f2_facts("{kind: observed, run: l1}")(_add_run("{key: l1, routine: lint, at: -1h}")(text)),
     "run: l1", "run l1 is of lint over src, not finding f2's audit over src"),
    ("run verb on an exited finding",
     _f2_facts("{kind: resolved, by: op, at: -2d, note: x}", "{kind: observed, run: r3}"), "run: r3",
     "observed is not allowed on finding f2: it is resolved"),
    ("exit verb on an exited finding",
     _f2_facts("{kind: wont-fix, by: op, at: -2d, note: x}", "{kind: resolved, by: op, at: -1d, note: y}"),
     "note: y", "resolved is not allowed on finding f2: it is wont-fix"),
    ("reopened on a live finding", _f2_facts("{kind: reopened, by: op, at: -1d, note: x}"), "reopened",
     "reopened is not allowed on finding f2: it is already live"),
    ("superseded into itself", _f2_facts("{kind: superseded, by: op, at: -1d, note: x, into: f2}"), "into",
     "finding f2 cannot supersede itself"),
    ("superseded into a finding not live",
     lambda text: _f2_facts("{kind: superseded, by: op, at: -1h, note: x, into: f1}")(
         text.replace("  - {kind: observed, run: r2}\n",
                      "  - {kind: observed, run: r2}\n  - {kind: wont-fix, by: op, at: -1d, note: nope}\n")),
     "into", "finding f1 is not live and cannot absorb f2"),
    ("blank class", lambda text: text.replace("locus: b.txt", "locus: ' '"), "locus: ' '",
     "locus must not be blank"),
    ("blank note", _f2_facts("{kind: gone, run: r2, note: ' '}"), "kind: gone", "gone requires a note"),
    ("proposal citing a finding twice", _proposal("at: -1h, findings: [f1, f1]"), "findings: [f1, f1]",
     "proposal p cites finding f1 twice"),
    ("proposal citing a finding not opened yet", _proposal("at: -4d, findings: [f1]"), "findings: [f1]",
     "finding f1 is not opened at proposal p"),
    ("proposal citing an exited finding",
     lambda text: _proposal("at: -1h, findings: [f2]")(_f2_facts("{kind: resolved, by: op, at: -1d, note: x}")(text)),
     "findings: [f2]", "finding f2 is already resolved at p"),
    ("proposal citing another routine's finding",
     lambda text: _proposal("at: -1h, findings: [f1]")(text).replace("routine: audit, class", "routine: lint, class"),
     "findings: [f1]", "finding f1 is of routine audit, not lint"),
    ("delivered at its closure",
     _proposal("at: -2h, findings: [f1], closure: {kind: accepted, item_outcome: minted, by: op, at: -1h, "
               "delivered: -1h}"),
     "delivered", "delivered must be after the closure"),
    ("duplicate run", _add_run("{key: r1, routine: audit, at: -1h}"), "at: -1h}", "duplicate run r1"),
    ("duplicate finding",
     lambda text: text + "- {key: f1, class: c, locus: l, summary: s, opened_by: r1}\n", "key: f1, class",
     "duplicate finding f1"),
    ("unresolved opening run", lambda text: text.replace("opened_by: r1\n", "opened_by: r8\n", 1), "- key: f1",
     "unresolved run reference r8"),
    ("unresolved absorber", _f2_facts("{kind: superseded, by: op, at: -1d, note: x, into: f7}"), "into",
     "unresolved finding reference f7"),
    ("unresolved cited finding", _proposal("at: -1h, findings: [f7]"), "findings: [f7]",
     "unresolved finding reference f7"),
    ("unresolved person", _f2_facts("{kind: resolved, by: nobody, at: -1d, note: x}"), "nobody",
     "unresolved person reference nobody"),
]  # fmt: skip


@pytest.mark.parametrize(("change", "needle", "message"), [case[1:] for case in REFUSALS], ids=[c[0] for c in REFUSALS])
def test_each_refusal_names_the_file_and_line(change: Callable[[str], str], needle: str, message: str) -> None:
    text = change(GARDEN)
    with pytest.raises(ApplicationRefusal, match=f"^{re.escape(f'{SOURCE}:{line_of(text, needle)}: {message}')}"):
        plan(text)


def test_the_base_world_plans_a_create_for_each_run_and_finding() -> None:
    result = plan(GARDEN)
    planned = {(intention.kind, intention.key): intention.action for intention in result.intentions}
    assert {key for kind, key in planned if kind == "run"} == {"r1", "r2", "r3"}
    assert all(action == "create" for (kind, _), action in planned.items() if kind in {"run", "finding"})


def test_delivered_is_only_valid_on_a_minted_accept() -> None:
    with pytest.raises(FixtureRefusal, match="delivered is only valid"):
        plan(_proposal("at: -1h, closure: {kind: passed, by: op, at: -1h, delivered: now}")(GARDEN))


def _run(key: str, days: int) -> RunInput:
    return RunInput(key, "audit", "src", frozenset({"src"}), NOW - timedelta(days=days), "full", f"r:{key}")


def test_runs_operations_share_one_order_and_a_gone_delivered_finding_settles_resolved() -> None:
    runs = [_run("r1", 5), _run("r2", 3), _run("r3", 1)]
    findings = [
        FindingInput("b", "f:b", "c", "l", "s", "r1", (FactInput("gone", "x", run="r3", note="fixed"),)),
        FindingInput("a", "f:a", "c", "l", "s", "r1", (FactInput("observed", "x", run="r3"),)),
        FindingInput("c", "f:c", "c", "l", "s", "r2"),
    ]
    proposal = ProposalInput(
        "p", "p", "audit", NOW - timedelta(days=4), ("b",), "p:f",
        closed_at=NOW - timedelta(days=4), closer="op", delivered=NOW - timedelta(days=2), delivered_note="delivered",
    )  # fmt: skip
    history = replay(runs, findings, [proposal], NOW)
    assert [(o.op, o.finding) for o in history.operations["r1"]] == [("add", "b"), ("add", "a")]
    assert [(o.op, o.finding, o.fact.kind, o.fact.actor) for o in history.operations["r3"]] == [
        ("gone", "b", "resolved", "op"),
        ("observed", "a", "observed", None),
    ]
    assert [(f.finding, f.kind) for f in history.facts] == [
        ("b", "add"),
        ("a", "add"),
        ("c", "add"),
        ("b", "delivered"),
        ("b", "resolved"),
        ("a", "observed"),
    ]
    assert [f.at for f in history.facts] == sorted(f.at for f in history.facts)
    assert history.states == {"a": "live", "b": "resolved", "c": "live"}


def test_a_recurring_finding_replays_live_after_gone() -> None:
    runs = [_run("r1", 3), _run("r2", 2), _run("r3", 1)]
    facts = (FactInput("gone", "x", run="r2", note="gone"), FactInput("observed", "y", run="r3"))
    history = replay(runs, [FindingInput("a", "f", "c", "l", "s", "r1", facts)], [], NOW)
    assert history.states == {"a": "live"} and [f.kind for f in history.facts] == ["add", "gone", "observed"]


def test_a_prefix_rewrites_declared_keys_and_links_and_leaves_held_references_alone() -> None:
    text = (
        _f2_facts("{kind: superseded, by: op, at: -1d, note: x, into: f1}")(GARDEN).replace(
            "findings:\n", "- {key: h1, routine: held, scope: kept, at: -1h}\nfindings:\n", 1
        )
        + "proposals:\n- {key: p, routine: audit, class: dep, at: -1h, title: T, body: b, findings: [f1, held-f]}\n"
    )
    shell = parse_fixture(SHELL, "shell.yaml", {})
    original = parse_fixture(text, SOURCE, {})
    _, garden = prefix_fixtures([shell, original], "one-")
    assert isinstance(garden, GardeningFixture)
    assert [(r.key, r.routine, r.scope) for r in garden.runs] == [
        ("one-r1", "one-audit", None),
        ("one-r2", "one-audit", None),
        ("one-r3", "one-audit", None),
        ("one-h1", "held", "kept"),
    ]
    f1, f2 = garden.findings
    assert (f1.key, f1.opened_by, f1.facts[0].model_dump()) == (
        "one-f1",
        "one-r1",
        {"kind": "observed", "run": "one-r2"},
    )
    assert f2.facts[0].model_dump() == {
        "kind": "superseded",
        "by": "one-op",
        "at": "-1d",
        "note": "x",
        "into": "one-f1",
    }
    assert garden.proposals[0].findings == ["one-f1", "held-f"]


def test_two_prefixes_plan_the_same_history() -> None:
    assert plan(GARDEN, "one-").intentions and plan(GARDEN, "two-").intentions


def test_proposal_findings_reach_the_plan_only_when_declared() -> None:
    plain = next(i for i in plan(_proposal("at: -1h")(GARDEN)).intentions if i.kind == "proposal")
    linked = next(i for i in plan(_proposal("at: -1h, findings: [f1]")(GARDEN)).intentions if i.kind == "proposal")
    assert "findings" not in plain.value and linked.value["findings"] == ["f1"]


def test_the_full_format_world_replays() -> None:
    documents = [
        document(
            (FULL_FORMAT / name).read_text(encoding="utf-8"), name, {"BZ_FORGE_PORT": "1", "BZ_BASE_BRANCH": "main"}
        )
        for name in ("shell.yaml", "gardening.yaml")
    ]
    result = plan_application(
        documents, {"gardening": GardeningHandler(Reader(), graph_inventory_unknown=True), "shell": Empty()}
    )
    assert any(intention.kind == "proposal" for intention in result.intentions)
