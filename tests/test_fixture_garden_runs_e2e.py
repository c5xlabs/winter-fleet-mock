"""Garden runs and findings applied through an isolated real hub, read back through the hub's own API."""

from __future__ import annotations

import sqlite3
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest

from tests.support.fixture_apply_environment import FixtureApplyEnvironment, persistence_failure_driver
from tests.support.fixture_runs import MOCK, command, report
from tests.test_fixture_apply_e2e import get
from tests.test_fixture_apply_e2e import target as target

pytestmark = [pytest.mark.e2e, pytest.mark.needs_blizzard]

SHELL = """\
fixture: 1
kind: shell
name: shell
projects:
  - {slug: orchard, name: Orchard}
people:
  - {key: alice, username: alice, display_name: Alice, email: alice@example.test, role: contributor}
"""

GRAPHS = "fixture: 1\nkind: graphs\nname: packaged\npackaged: [garden-routine]\n"

GARDEN = """\
fixture: 1
kind: gardening
name: garden
scopes:
  - {slug: trees, description: Trees, project: orchard}
routines:
  - {slug: prune, name: Prune, graph_name: garden-routine, default_scope_slug: trees, project: orchard}
runs:
  - {key: r1, routine: prune, at: -3d, measurement: '5 dead'}
  - {key: r2, routine: prune, at: -2d, mode: delta, measurement: '4 dead'}
  - {key: r3, routine: prune, at: -1d, measurement: '2 dead'}
findings:
  - key: recurring
    class: deadwood
    locus: north.txt
    summary: A dead branch.
    opened_by: r1
    facts:
      - {kind: gone, run: r2, note: cut}
      - {kind: observed, run: r3}
  - key: by-hand
    class: deadwood
    locus: east.txt
    summary: A split limb.
    opened_by: r1
    facts:
      - {kind: resolved, by: alice, at: -36h, note: braced}
  - key: answered
    class: pests
    locus: west.txt
    summary: Beetles.
    opened_by: r2
    facts:
      - {kind: gone, run: r3, note: sprayed}
  - key: absorbed
    class: pests
    locus: south.txt
    summary: Aphids.
    opened_by: r1
    facts:
      - {kind: superseded, by: alice, at: -12h, note: same infestation, into: fresh}
  - key: fresh
    class: pests
    locus: south-west.txt
    summary: Mites.
    opened_by: r3
proposals:
  - {key: spray, routine: prune, class: pests, at: -45h, title: Spray, body: Spray the beetles,
     findings: [answered],
     closure: {kind: accepted, item_outcome: minted, by: alice, at: -40h, delivered: -30h}}
  - {key: watch, routine: prune, class: pests, at: -6h, title: Watch, body: Watch the mites, findings: [fresh]}
"""


def documents(target: FixtureApplyEnvironment, garden: str = GARDEN) -> Path:
    tenant = get(target, "/api/me")["tenants"][0]["tenant_id"]
    httpx.post(
        target.env["BZ_HUB_URL"] + "/api/graphs/sync", headers={"X-Blizzard-Tenant": tenant}, trust_env=False
    ).raise_for_status()
    directory = target.scratch / "documents"
    directory.mkdir(exist_ok=True)
    (directory / "shell.yaml").write_text(SHELL)
    (directory / "graphs.yaml").write_text(GRAPHS)
    (directory / "garden.yaml").write_text(garden)
    return directory


def tenant_of(target: FixtureApplyEnvironment) -> str:
    return get(target, "/api/me")["tenants"][0]["tenant_id"]


def ledger_ids(target: FixtureApplyEnvironment, kind: str) -> dict[str, tuple[str, str]]:
    ledger = Path(target.env["BZ_HUB_RUNTIME"]) / "fixtures/ledger.db"
    with sqlite3.connect(ledger) as db:
        rows = db.execute("SELECT key, minted_id, state FROM fixture_keys WHERE kind = ?", (kind,)).fetchall()
    return {key: (minted, state) for key, minted, state in rows}


def store_rows(target: FixtureApplyEnvironment) -> dict[str, list[tuple[object, ...]]]:
    database = Path(target.env["BZ_HUB_RUNTIME"]) / "data/hub.db"
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
        return {
            table: db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            for table in (
                "chunks",
                "work_items",
                "work_item_runs",
                "findings",
                "finding_facts",
                "finding_sets",
                "garden_proposal_findings",
                "transitions",
                "artifacts",
            )
        }


def runs(target: FixtureApplyEnvironment, tenant: str, project: str = "orchard") -> list[dict[str, Any]]:
    since = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    return get(target, f"/api/runs?{httpx.QueryParams({'since': since, 'project': project})}", tenant)


def check_invariants(target: FixtureApplyEnvironment) -> None:
    drop = {"BZ_RUNNER_DIR", "BZ_RUNNER_URL", "BZ_RUNNER_RUNTIME", "BLIZZARD_RUNNER_URL", "BLIZZARD_LEASE_ID"}
    result = subprocess.run(
        [
            str(MOCK.parent / "blizzard/.venv/bin/blizzard"),
            "dev",
            "check-invariants",
            "--hub-url",
            target.env["BZ_HUB_URL"],
        ],
        cwd=target.layout.workspace,
        env={key: value for key, value in target.env.items() if key not in drop},
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_runs_and_findings_read_back_and_a_rerun_writes_nothing(target: FixtureApplyEnvironment) -> None:
    directory = documents(target)
    tenant = tenant_of(target)
    report(command(target, "apply", directory))
    chunks = {key: minted for key, (minted, _) in ledger_ids(target, "run").items()}
    found = {key: minted for key, (minted, _) in ledger_ids(target, "finding").items()}
    alice = next(item for item in get(target, "/api/members", tenant) if item["username"] == "alice")["user_id"]

    listed = runs(target, tenant)
    assert [row["chunk_id"] for row in listed] == [chunks["r3"], chunks["r2"], chunks["r1"]]
    for row in listed:
        assert (row["routine_name"], row["scope_slug"], row["outcome"]) == ("prune", "trees", "done")
    [r1_set] = listed[2]["delivered"]
    assert (r1_set["measurement"], r1_set["added_count"], r1_set["observed_count"]) == ("5 dead", 3, 0)
    [r3_set] = listed[0]["delivered"]
    assert (r3_set["added_count"], r3_set["observed_count"], r3_set["gone_count"]) == (1, 1, 0)
    minted = datetime.fromisoformat(listed[2]["minted_at"])
    assert abs(minted - (datetime.now(UTC) - timedelta(days=3))) < timedelta(minutes=10)
    assert listed[1]["mode"] == "delta"

    [delta] = get(target, f"/api/runs/{chunks['r2']}", tenant)["sets"]
    assert [item["finding_id"] for item in delta["added"]] == [found["answered"]]
    assert [(item["finding_id"], item["note"]) for item in delta["gone"]] == [(found["recurring"], "cut")]
    [r3_delta] = get(target, f"/api/runs/{chunks['r3']}", tenant)["sets"]
    assert [item["finding_id"] for item in r3_delta["observed"]] == [found["recurring"]]
    assert [item["finding_id"] for item in r3_delta["added"]] == [found["fresh"]]

    states = {key: get(target, f"/api/findings/{finding}", tenant) for key, finding in found.items()}
    assert {key: view["state"] for key, view in states.items()} == {
        "recurring": "live",
        "by-hand": "resolved",
        "answered": "resolved",
        "absorbed": "superseded",
        "fresh": "live",
    }
    assert [fact["kind"] for fact in states["recurring"]["facts"]] == ["add", "gone", "observed"]
    assert [(f["kind"], f["actor"]) for f in states["answered"]["facts"]] == [
        ("add", None),
        ("delivered", alice),
        ("resolved", alice),
    ]
    delivered = states["answered"]["facts"][1]
    assert delivered["note"] == f"delivered by hub:{delivered['proposal_id']}"
    assert states["absorbed"]["facts"][-1]["superseded_by"] == found["fresh"]
    assert states["by-hand"]["facts"][-1]["actor"] == alice
    listing = get(target, "/api/findings?project=orchard&include_gone=true&limit=50", tenant)["findings"]
    assert {item["finding_id"] for item in listing} >= {found["recurring"], found["fresh"]}

    proposals = get(target, "/api/projects/orchard/garden-proposals", tenant)["proposals"]
    assert {item["title"]: item["findings"] for item in proposals} == {
        "Spray": [found["answered"]],
        "Watch": [found["fresh"]],
    }

    [item] = get(target, f"/api/chunks/{chunks['r1']}/work-items", tenant)["items"]
    assert item["ref"] == "run-r1"
    assert get(target, "/api/work-sources/hub/items/run-r1", tenant)["ref"] == "run-r1"
    get(target, "/api/work-sources/hub/items?project=orchard", tenant)
    check_invariants(target)

    rows, ledger = store_rows(target), (Path(target.env["BZ_HUB_RUNTIME"]) / "fixtures/ledger.db").read_bytes()
    again = report(command(target, "apply", directory))
    assert not {kind for kind in again["created"] if kind in {"run", "finding", "proposal"}}
    assert store_rows(target) == rows
    assert (Path(target.env["BZ_HUB_RUNTIME"]) / "fixtures/ledger.db").read_bytes() == ledger


def test_a_changed_history_exits_3_and_writes_neither_it_nor_what_ties_to_it(target: FixtureApplyEnvironment) -> None:
    directory = documents(target)
    report(command(target, "apply", directory))
    rows = store_rows(target)
    changed = GARDEN.replace("note: braced", "note: splinted").replace(
        "findings:\n  - key: recurring", "  - {key: r4, routine: prune, at: -1h}\nfindings:\n  - key: recurring"
    )
    changed = changed.replace(
        "      - {kind: observed, run: r3}\n", "      - {kind: observed, run: r3}\n      - {kind: observed, run: r4}\n"
    )
    (directory / "garden.yaml").write_text(changed)
    for verb in ("check", "apply"):
        difference = report(command(target, verb, directory), 3)
        fields = {(item["kind"], item["key"], item["field"]) for item in difference["unreconciled"]}
        assert ("finding", "by-hand", "facts") in fields and ("finding", "recurring", "facts") in fields
        assert store_rows(target) == rows
    assert "r4" not in ledger_ids(target, "run")
    check_invariants(target)


def test_two_prefixes_write_two_separate_histories(target: FixtureApplyEnvironment) -> None:
    directory = documents(target)
    tenant = tenant_of(target)
    for prefix in ("one-", "two-"):
        report(command(target, "apply", directory, "--prefix", prefix))
    for prefix in ("one-", "two-"):
        listed = runs(target, tenant, f"{prefix}orchard")
        assert len(listed) == 3 and {row["routine_name"] for row in listed} == {f"{prefix}prune"}
        [item] = get(target, f"/api/chunks/{listed[0]['chunk_id']}/work-items", tenant)["items"]
        assert item["ref"] == f"run-{prefix}r3"
    assert len(ledger_ids(target, "finding")) == 10
    check_invariants(target)


@pytest.mark.parametrize("boundary", ["after_pending", "after_store_commit"])
def test_an_apply_stopped_either_side_of_the_store_commit_finishes_on_rerun(
    target: FixtureApplyEnvironment, boundary: str
) -> None:
    directory = documents(target)
    garden = directory / "garden.yaml"
    garden.write_text(GARDEN.split("runs:\n")[0])
    report(command(target, "apply", directory))
    garden.write_text(GARDEN)
    failed = subprocess.run(
        [
            str(MOCK / ".venv/bin/python"),
            "-c",
            persistence_failure_driver(boundary),
            "fixture",
            "apply",
            str(directory),
            "--env",
            "work",
            "--report",
            "json",
        ],
        cwd=target.layout.workspace,
        env=target.env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert failed.returncode == 4, (failed.stdout, failed.stderr)
    reserved = {**ledger_ids(target, "run"), **ledger_ids(target, "finding")}
    assert len(reserved) == 8 and all(state == "pending" for _, state in reserved.values())
    report(command(target, "check", directory))
    report(command(target, "apply", directory))
    done = {**ledger_ids(target, "run"), **ledger_ids(target, "finding")}
    assert done == {key: (minted, "done") for key, (minted, _) in reserved.items()}
    rows = store_rows(target)
    assert len(rows["chunks"]) == 3 and len(rows["findings"]) == 5 and len(rows["finding_sets"]) == 3
    report(command(target, "apply", directory))
    assert store_rows(target) == rows
    check_invariants(target)
