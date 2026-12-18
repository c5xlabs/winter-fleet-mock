"""Plan garden configuration, historical proposals, routine runs and their findings without writing any of them.

Runs and findings are judged as one history (``garden_history``) and compared with what the store holds for the
same keys; a record whose history ties to an unreconciled one is not written either.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol, cast

from pydantic import BaseModel

from .application import ApplicationPlan, ApplicationRefusal, DeclarationView, Difference, Document, Intention
from .fillers.text import generate_text
from .garden_history import FactInput, FactRecord, FindingInput, History, ProposalInput, RunInput, replay
from .garden_run_rows import GARDEN_DELIVER, deliver_step, delivery_label
from .graph_structure import GraphStructure
from .models import Finding, GardeningFixture, Gone, Observed, Person, Superseded
from .models.configuration import Cadence, Routine
from .time import resolve_fixture_instant


def _declared(model: BaseModel) -> dict[str, object]:
    return model.model_dump(exclude_unset=True, mode="json", by_alias=True)


def _diagnostic(value: object) -> object:
    """Keep normalized timestamps comparable while making report values JSON-safe."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _diagnostic(item) for key, item in cast(dict[object, object], value).items()}
    if isinstance(value, (list, tuple)):
        return [_diagnostic(item) for item in cast(Sequence[object], value)]
    return value


def _difference(kind: str, key: str, field: str, actual: object, expected: object) -> Difference:
    return Difference(kind, key, field, _diagnostic(actual), _diagnostic(expected))


def _diffs(kind: str, key: str, model: BaseModel, held: Mapping[str, object], path: str = "") -> Iterator[Difference]:
    for name, value in _declared(model).items():
        full_name = f"{path}.{name}" if path else name
        actual = held.get(name)
        field_name = next(n for n, info in type(model).model_fields.items() if (info.alias or n) == name)
        nested: object = getattr(model, field_name)
        if isinstance(nested, BaseModel) and isinstance(actual, dict):
            yield from _diffs(kind, key, nested, cast(dict[str, object], actual), full_name)
        elif isinstance(nested, list) and isinstance(actual, list):
            items = cast(list[object], nested)
            current_items = cast(list[object], actual)
            if (
                len(items) == len(current_items)
                and all(isinstance(item, BaseModel) for item in items)
                and all(isinstance(item, dict) for item in current_items)
            ):
                for index, (item, current) in enumerate(zip(items, current_items, strict=True)):
                    yield from _diffs(
                        kind, key, cast(BaseModel, item), cast(dict[str, object], current), f"{full_name}.{index}"
                    )
            elif value != actual:
                yield _difference(kind, key, full_name, current_items, value)
        elif value != actual:
            yield _difference(kind, key, full_name, actual, value)


@dataclass(frozen=True)
class GardeningSnapshot:
    """Tenant-scoped export and batched store/identity reads.

    Proposal and closure rows are indexed by proposal id; ledger/pending ids and
    times are indexed by fixture proposal key. Person ids are indexed by fixture
    person key. Project ids are indexed by project slug.
    """

    config: Mapping[str, object]
    graphs: Mapping[str, object] = field(default_factory=dict[str, object])
    proposals: Mapping[str, Mapping[str, object]] = field(default_factory=dict[str, Mapping[str, object]])
    closures: Mapping[str, Mapping[str, object]] = field(default_factory=dict[str, Mapping[str, object]])
    person_ids: Mapping[str, str] = field(default_factory=dict[str, str])
    project_ids: Mapping[str, str] = field(default_factory=dict[str, str])
    ledger_ids: Mapping[str, str] = field(default_factory=dict[str, str])
    pending_ids: Mapping[str, str] = field(default_factory=dict[str, str])
    ledger_times: Mapping[str, str] = field(default_factory=dict[str, str])
    instant: datetime = datetime(1970, 1, 1, tzinfo=UTC)
    users: Sequence[Mapping[str, object]] = ()
    pending_routine_names: Mapping[tuple[str, str], str] = field(default_factory=dict[tuple[str, str], str])
    #: Each readable routine graph's structure by graph name.
    graph_structures: Mapping[str, GraphStructure] = field(default_factory=dict[str, GraphStructure])
    #: Run and finding ids by ``(kind, key)``: recorded done, still pending, and when each was first reserved.
    record_ids: Mapping[tuple[str, str], str] = field(default_factory=dict[tuple[str, str], str])
    record_pending: Mapping[tuple[str, str], str] = field(default_factory=dict[tuple[str, str], str])
    record_times: Mapping[tuple[str, str], str] = field(default_factory=dict[tuple[str, str], str])
    #: Held runs by chunk id: ``routine``, ``scope``, ``mode``, ``at``, ``measurement`` and ``operations``, each
    #: operation a ``(fact kind, finding id)`` of the run's finding set.
    runs: Mapping[str, Mapping[str, object]] = field(default_factory=dict[str, Mapping[str, object]])
    #: Held findings by finding id: ``class``, ``locus``, ``summary``, ``routine``, ``scope`` and ``facts``, each fact
    #: its row in insertion order.
    findings: Mapping[str, Mapping[str, object]] = field(default_factory=dict[str, Mapping[str, object]])
    #: A held finding set's run chunk, by finding set id.
    set_chunks: Mapping[str, str] = field(default_factory=dict[str, str])
    #: The finding ids a held proposal answers, by proposal id.
    links: Mapping[str, Sequence[str]] = field(default_factory=dict[str, Sequence[str]])


def _identity(snapshot: GardeningSnapshot, kind: str, key: str) -> tuple[str | None, bool]:
    """A run's or finding's id, reserved or recorded, and whether the store holds its rows.

    A recorded id whose rows are gone is dropped, so the record is written again under a new one."""
    held = snapshot.runs if kind == "run" else snapshot.findings
    pending = snapshot.record_pending.get((kind, key))
    if pending is not None:
        return pending, pending in held
    done = snapshot.record_ids.get((kind, key))
    if done is not None and done in held:
        return done, True
    return None, False


def _op(kind: object) -> str:
    """The delta entry a run's finding fact stands for; a ``gone`` settled to ``resolved`` is still a ``gone``."""
    return str(kind) if kind in {"add", "observed"} else "gone"


def _plan_history(
    history: History,
    run_values: Mapping[str, tuple[Mapping[str, object], Mapping[str, object]]],
    finding_models: Mapping[str, Finding],
    snapshot: GardeningSnapshot,
    person_ids: Mapping[str, str],
    record_keys: Mapping[tuple[str, str], str],
    proposal_ids: Mapping[str, str],
    proposal_keys: Mapping[str, str],
) -> tuple[tuple[Intention, ...], list[Difference]]:
    """One intention per run and finding, each compared whole with the rows the store holds for its key."""
    intentions: list[Intention] = []
    differences: list[Difference] = []

    def action(kind: str, key: str, identity: str | None, present: bool, changes: list[Difference]) -> str:
        if not present:
            return "create"
        differences.extend(changes)
        if changes:
            return "unreconciled"
        return "unchanged" if snapshot.record_ids.get((kind, key)) == identity else "adopt"

    def compare(kind: str, key: str, expected: Mapping[str, object], actual: Mapping[str, object]) -> list[Difference]:
        return [
            _difference(kind, key, name, actual.get(name), value)
            for name, value in expected.items()
            if actual.get(name) != value
        ]

    for key, (run_value, context) in run_values.items():
        value = dict(run_value)
        operations = history.operations[key]
        expected = {**value, "operations": sorted([op.op, op.finding] for op in operations)}
        identity, present = _identity(snapshot, "run", key)
        changes: list[Difference] = []
        if present:
            held = snapshot.runs[cast(str, identity)]
            actual = {
                **{name: held.get(name) for name in ("routine", "scope", "mode", "measurement")},
                "at": _utc(held.get("at")),
                "operations": sorted(
                    [_op(kind), record_keys.get(("finding", str(finding)), str(finding))]
                    for kind, finding in cast(Sequence[tuple[object, object]], held.get("operations") or ())
                ),
            }
            changes = compare("run", key, expected, actual)
        run_context: dict[str, object] = {**context, "operations": operations}
        if identity is not None:
            run_context["id"] = identity
        intentions.append(
            Intention(
                "run",
                key,
                action("run", key, identity, present, changes),
                {**value, "at": cast(datetime, value["at"]).isoformat()},
                run_context,
            )
        )

    facts: dict[str, list[tuple[int, FactRecord]]] = {}
    for ordinal, fact in enumerate(history.facts):
        facts.setdefault(fact.finding, []).append((ordinal, fact))

    def expected_fact(fact: FactRecord) -> dict[str, object]:
        note = fact.note
        if fact.kind == "delivered":
            note = delivery_label(proposal_ids.get(cast(str, fact.proposal), cast(str, fact.proposal)))
        return {
            "kind": fact.kind,
            "at": fact.at,
            "note": note,
            "actor": person_ids.get(fact.actor, fact.actor) if fact.actor is not None else None,
            "run": fact.run,
            "into": fact.into,
            "proposal": fact.proposal,
        }

    def held_fact(row: Mapping[str, object]) -> dict[str, object]:
        chunk = snapshot.set_chunks.get(str(row.get("finding_set_id")))
        into, proposal = row.get("superseded_by"), row.get("proposal_id")
        return {
            "kind": row.get("kind"),
            "at": _utc(row.get("recorded_at")),
            "note": row.get("note"),
            "actor": row.get("actor"),
            "run": None if chunk is None else record_keys.get(("run", chunk), chunk),
            "into": None if into is None else record_keys.get(("finding", str(into)), into),
            "proposal": None if proposal is None else proposal_keys.get(str(proposal), proposal),
        }

    for key, finding in finding_models.items():
        routine, scope = history.homes[key]
        chain = facts.get(key, [])
        value = {
            "class": finding.class_,
            "locus": finding.locus,
            "summary": finding.summary,
            "opened_by": finding.opened_by,
        }
        identity, present = _identity(snapshot, "finding", key)
        changes = []
        if present:
            held = snapshot.findings[cast(str, identity)]
            expected = {
                "class": finding.class_,
                "locus": finding.locus,
                "summary": finding.summary,
                "routine": routine,
                "scope": scope,
                "facts": [expected_fact(fact) for _, fact in chain],
            }
            actual = {
                **{name: held.get(name) for name in ("class", "locus", "summary", "routine", "scope")},
                "facts": [held_fact(row) for row in cast(Sequence[Mapping[str, object]], held.get("facts") or ())],
            }
            changes = compare("finding", key, expected, actual)
        finding_context: dict[str, object] = {
            "project": run_values[finding.opened_by][1]["project"],
            "routine": routine,
            "scope": scope,
            "facts": tuple(chain),
            "actor_keys": tuple(sorted({fact.actor for _, fact in chain if fact.actor is not None})),
            "actor_ids": {
                actor: person_ids[actor]
                for _, fact in chain
                if (actor := fact.actor) is not None and actor in person_ids
            },
        }
        if identity is not None:
            finding_context["id"] = identity
        intentions.append(
            Intention("finding", key, action("finding", key, identity, present, changes), value, finding_context)
        )
    return tuple(intentions), differences


def _block_ties(intentions: tuple[Intention, ...], history: History) -> tuple[Intention, ...]:
    """Hold back every record the plan would write whose history ties, however indirectly, to an unreconciled one."""
    ties: dict[tuple[str, str], set[tuple[str, str]]] = {}

    def tie(one: tuple[str, str], other: tuple[str, str]) -> None:
        ties.setdefault(one, set()).add(other)
        ties.setdefault(other, set()).add(one)

    for run, operations in history.operations.items():
        for operation in operations:
            tie(("run", run), ("finding", operation.finding))
    for fact in history.facts:
        if fact.into is not None:
            tie(("finding", fact.finding), ("finding", fact.into))
        if fact.proposal is not None:
            tie(("finding", fact.finding), ("proposal", fact.proposal))
    for item in intentions:
        if item.kind == "proposal":
            for key in cast(Sequence[str], item.context.get("finding_keys", ())):
                tie(("proposal", item.key), ("finding", key))
    pending = [
        (item.kind, item.key)
        for item in intentions
        if item.action == "unreconciled" and item.kind in {"run", "finding", "proposal"}
    ]
    blocked = set(pending)
    while pending:
        for other in ties.get(pending.pop(), set()):
            if other not in blocked:
                blocked.add(other)
                pending.append(other)
    return tuple(
        replace(item, action="unreconciled")
        if (item.kind, item.key) in blocked and item.action in {"create", "adopt"}
        else item
        for item in intentions
    )


class GardeningReader(Protocol):
    def snapshot(self, keys: frozenset[tuple[str, str]]) -> GardeningSnapshot: ...


def _time(value: str, anchor: datetime, location: str) -> datetime:
    try:
        return resolve_fixture_instant(value, anchor)
    except ValueError as exc:
        raise ApplicationRefusal(f"{location}: {exc}") from None


def _utc(value: object) -> object:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return value


class GardeningHandler:
    def __init__(self, reader: GardeningReader, seed: int = 1, *, graph_inventory_unknown: bool = False) -> None:
        self._reader = reader
        self._seed = seed
        self._graph_inventory_unknown = graph_inventory_unknown

    def validate(self, documents: Sequence[Document]) -> None:
        seen: set[tuple[str, str | None, str]] = set()
        for document in documents:
            fixture = cast(GardeningFixture, document.fixture)
            for section, kind in (("scopes", "scope"), ("routines", "routine"), ("cadences", "cadence")):
                for index, record in enumerate(getattr(fixture, section)):
                    key = (record.slug or record.name) if kind == "routine" else record.slug
                    if not key:
                        raise ApplicationRefusal(
                            f"{document.location((section, index))}: {kind} requires a slug or name"
                        )
                    identity = (kind, record.project, key)
                    if identity in seen:
                        raise ApplicationRefusal(f"{document.location((section, index))}: duplicate {kind} {key}")
                    seen.add(identity)
            for index, proposal in enumerate(fixture.proposals):
                identity = ("proposal", None, proposal.key)
                if identity in seen:
                    raise ApplicationRefusal(
                        f"{document.location(('proposals', index))}: duplicate proposal {proposal.key}"
                    )
                seen.add(identity)

    def plan(self, documents: Sequence[Document], prefix: str, declarations: DeclarationView) -> ApplicationPlan:
        fixtures = [cast(GardeningFixture, document.fixture) for document in documents]
        keys = frozenset(
            [("proposal", proposal.key) for fixture in fixtures for proposal in fixture.proposals]
            + [("person", p.closure.by) for fixture in fixtures for p in fixture.proposals if p.closure]
            + [
                ("person", fact.by)
                for fixture in fixtures
                for finding in fixture.findings
                for fact in finding.facts
                if not isinstance(fact, Observed | Gone)
            ]
            + [
                (kind, str(record.slug or record.name) if kind == "routine" else str(record.slug))
                for fixture in fixtures
                for section, kind in (("scopes", "scope"), ("routines", "routine"), ("cadences", "cadence"))
                for record in getattr(fixture, section)
            ]
            + [("run", run.key) for fixture in fixtures for run in fixture.runs]
            + [("routine-graph", routine.graph_name) for fixture in fixtures for routine in fixture.routines]
            + [("finding", finding.key) for fixture in fixtures for finding in fixture.findings]
        )
        snapshot = self._reader.snapshot(keys)
        person_ids = dict(snapshot.person_ids)
        users = {str(user["username"]): str(user["id"]) for user in snapshot.users}
        for (kind, project, key), record in declarations.records.items():
            if kind == "person" and project is None and isinstance(record, Person):
                person_ids.pop(key, None)
                if record.username in users:
                    person_ids[key] = users[record.username]
        project_names = set(snapshot.project_ids)
        project_names.update(
            str(row["slug"]) for row in cast(list[Mapping[str, object]], snapshot.config.get("projects", []))
        )
        project_names.update(
            key for kind, project, key in declarations.records if kind == "project" and project is None
        )
        ids_to_project = {value: key for key, value in snapshot.project_ids.items()}

        def project_of(value: object, where: str) -> str:
            if value is None:
                if len(project_names) != 1:
                    raise ApplicationRefusal(f"{where}: project is required when there is not exactly one project")
                return next(iter(project_names))
            project = ids_to_project.get(str(value), str(value))
            if project not in project_names:
                raise ApplicationRefusal(f"{where}: unresolved project reference {value}")
            return project

        held: dict[tuple[str, str, str], Mapping[str, object]] = {}
        for section, kind in (("scopes", "scope"), ("routines", "routine"), ("cadences", "cadence")):
            for row in cast(list[Mapping[str, object]], snapshot.config.get(section, [])):
                project = project_of(row.get("project"), f"held {kind}")
                key = str(row.get("slug") or row.get("name"))
                held[(kind, project, key)] = row
        declared: dict[tuple[str, str, str], BaseModel] = {}
        entries: list[tuple[Document, str, int, str, str, str, BaseModel]] = []
        for document, fixture in zip(documents, fixtures, strict=True):
            for section, kind in (("scopes", "scope"), ("routines", "routine"), ("cadences", "cadence")):
                for index, record in enumerate(getattr(fixture, section)):
                    project = project_of(record.project, document.location((section, index, "project")))
                    key = str((record.slug or record.name) if kind == "routine" else record.slug)
                    identity = (kind, project, key)
                    if identity in declared:
                        raise ApplicationRefusal(
                            f"{document.location((section, index))}: duplicate {kind} {key} in {project}"
                        )
                    declared[identity] = record
                    entries.append((document, section, index, kind, project, key, record))

        def require(kind: str, key: str | None, project: str | None, where: str) -> None:
            if key is None:
                return
            if kind in {"scope", "routine"}:
                found = (kind, cast(str, project), key) in declared or (kind, cast(str, project), key) in held
            elif kind == "graph":
                found = (
                    self._graph_inventory_unknown
                    or key in snapshot.graphs
                    or declarations.resolve(kind, key, {}) is not None
                )
            elif kind == "person":
                found = key in person_ids or declarations.resolve(kind, key, {}) is not None
            else:
                found = declarations.resolve(kind, key, {}) is not None or any(
                    row.get("slug") == key
                    for row in cast(list[Mapping[str, object]], snapshot.config.get("urgencies", []))
                )
            if not found:
                raise ApplicationRefusal(f"{where}: unresolved {kind} reference {key}")

        def routine_project(routine: str, where: str) -> str:
            candidates = {project for kind, project, key in held if kind == "routine" and key == routine}
            candidates.update(project for kind, project, key in declared if kind == "routine" and key == routine)
            if not candidates:
                raise ApplicationRefusal(f"{where}: unresolved routine reference {routine}")
            if len(candidates) != 1:
                raise ApplicationRefusal(f"{where}: ambiguous routine reference {routine}: multiple projects")
            return next(iter(candidates))

        def routine_scopes(routine: str, project: str) -> tuple[str, frozenset[str]]:
            record = declared.get(("routine", project, routine))
            if isinstance(record, Routine):
                return record.default_scope_slug, frozenset([*record.scopes, record.default_scope_slug])
            row = held[("routine", project, routine)]
            default = str(row.get("default_scope_slug"))
            return default, frozenset([*(str(s) for s in cast(list[object], row.get("scopes") or [])), default])

        settings = cast(Mapping[str, object], snapshot.config.get("settings") or {})
        tenant_urgency = str(settings.get("default_urgency") or "standard")

        def routine_run(routine: str, project: str) -> dict[str, object]:
            """What a run's rows name of its routine: its graph, urgency and display name."""
            record = declared.get(("routine", project, routine))
            if isinstance(record, Routine):
                graph, urgency, name = record.graph_name, record.default_urgency, record.name
            else:
                row = held[("routine", project, routine)]
                graph, urgency, name = row.get("graph_name"), row.get("default_urgency"), row.get("name")
            return {
                "graph": str(graph),
                "urgency": str(urgency or tenant_urgency),
                "routine_name": str(name or routine),
            }

        # A history is anchored where its first record was reserved, so a rerun resolves the same instants.
        anchors = [snapshot.record_times[key] for key in sorted(keys) if key in snapshot.record_times]
        history_anchor = datetime.fromisoformat(min(anchors)) if anchors else snapshot.instant

        intentions: list[Intention] = []
        differences: list[Difference] = []
        for document, section, index, kind, project, key, model in entries:
            path = (section, index)
            if kind == "routine":
                routine = cast(Routine, model)
                require("graph", routine.graph_name, None, document.location((*path, "graph_name")))
                require("scope", routine.default_scope_slug, project, document.location((*path, "default_scope_slug")))
                for scope in routine.scopes:
                    require("scope", scope, project, document.location((*path, "scopes")))
                require("urgency", routine.default_urgency, None, document.location((*path, "default_urgency")))
            elif kind == "cadence":
                cadence = cast(Cadence, model)
                for chore in cadence.chores:
                    require("routine", chore.routine, project, document.location((*path, "chores")))
                    if isinstance(chore.scopes, list):
                        for scope in chore.scopes:
                            require("scope", scope, project, document.location((*path, "chores")))
                    require("urgency", chore.urgency, None, document.location((*path, "chores")))
            current = held.get((kind, project, key))
            value = _declared(model)
            if current is None:
                context: dict[str, object] = {"project": project}
                if kind == "routine":
                    routine = cast(Routine, model)
                    if routine.has_synthetic_slug():
                        context["synthetic_slug"] = True
                    elif routine.slug is not None and not re.fullmatch(r"[a-z0-9-]+", routine.slug):
                        raise ApplicationRefusal(
                            f"{document.location((*path, 'slug'))}: invalid routine slug {routine.slug}"
                        )
                intentions.append(Intention(kind, key, "create", value, context))
            else:
                # Project is identity, not a mutable field; the export can name it by id.
                current = dict(current)
                if "project" in value:
                    current["project"] = value["project"]
                changes = list(_diffs(kind, key, model, current))
                pending_name = snapshot.pending_routine_names.get((project, key)) if kind == "routine" else None
                recovering = (
                    pending_name is not None
                    and pending_name == value.get("name")
                    and current.get("name") in (key, pending_name)
                )
                if recovering:
                    changes = [change for change in changes if change.field != "name"]
                differences.extend(changes)
                action = "unreconciled" if changes else "unchanged"
                if not changes and recovering:
                    action = "recover" if current.get("name") != pending_name else "acknowledge"
                intentions.append(Intention(kind, key, action, value, {"project": project}))

        runs: list[RunInput] = []
        findings: list[FindingInput] = []
        links: list[ProposalInput] = []
        run_values: dict[str, tuple[dict[str, object], dict[str, object]]] = {}
        for document, fixture in zip(documents, fixtures, strict=True):
            for index, run in enumerate(fixture.runs):
                where = document.location(("runs", index))
                project = routine_project(run.routine, where)
                default_scope, scopes = routine_scopes(run.routine, project)
                scope = run.scope or default_scope
                require("scope", scope, project, document.location(("runs", index, "scope")))
                at = _time(run.at, history_anchor, document.location(("runs", index, "at")))
                runs.append(RunInput(run.key, run.routine, scope, scopes, at, run.mode, where))
                routine_context = routine_run(run.routine, project)
                structure = snapshot.graph_structures.get(str(routine_context["graph"]))
                if structure is not None and deliver_step(structure) is None:
                    raise ApplicationRefusal(
                        f"{where}: routine {run.routine}'s graph {routine_context['graph']} has no {GARDEN_DELIVER}"
                        " node to deliver its finding set"
                    )
                run_values[run.key] = (
                    {
                        "routine": run.routine,
                        "scope": scope,
                        "at": at,
                        "mode": run.mode,
                        "measurement": run.measurement,
                    },
                    {"project": project, **routine_context},
                )
            for index, finding in enumerate(fixture.findings):
                facts: list[FactInput] = []
                for position, fact in enumerate(finding.facts):
                    where = document.location(("findings", index, "facts", position))
                    if isinstance(fact, Observed):
                        facts.append(FactInput(fact.kind, where, run=fact.run))
                    elif isinstance(fact, Gone):
                        facts.append(FactInput(fact.kind, where, run=fact.run, note=fact.note))
                    else:
                        require("person", fact.by, None, where)
                        facts.append(
                            FactInput(
                                fact.kind,
                                where,
                                actor=fact.by,
                                at=_time(fact.at, history_anchor, where),
                                note=fact.note,
                                into=fact.into if isinstance(fact, Superseded) else None,
                            )
                        )
                findings.append(
                    FindingInput(
                        finding.key,
                        document.location(("findings", index)),
                        finding.class_,
                        finding.locus,
                        finding.summary,
                        finding.opened_by,
                        tuple(facts),
                        {name: document.location(("findings", index, name)) for name in ("class", "locus", "summary")},
                    )
                )

        record_keys = {
            **{(kind, identity): key for (kind, key), identity in snapshot.record_ids.items()},
            **{(kind, identity): key for (kind, key), identity in snapshot.record_pending.items()},
        }
        proposal_keys = {
            **{identity: key for key, identity in snapshot.ledger_ids.items()},
            **{identity: key for key, identity in snapshot.pending_ids.items()},
        }
        proposal_ids: dict[str, str] = {}
        for document, fixture in zip(documents, fixtures, strict=True):
            for index, proposal in enumerate(fixture.proposals):
                where = document.location(("proposals", index))
                project = routine_project(proposal.routine, where)
                actor = proposal.closure.by if proposal.closure else None
                require("person", actor, None, where)
                pending_id = snapshot.pending_ids.get(proposal.key)
                done_id = snapshot.ledger_ids.get(proposal.key)
                identity = pending_id or (done_id if done_id in snapshot.proposals else None)
                saved = snapshot.ledger_times.get(proposal.key) if identity else None
                anchor = datetime.fromisoformat(saved) if saved else snapshot.instant
                at = _time(proposal.at, anchor, where)
                closure = _declared(proposal.closure) if proposal.closure else None
                closed_at = _time(proposal.closure.at, anchor, where) if proposal.closure else None
                delivered_where = document.location(("proposals", index, "closure", "delivered"))
                delivered = (
                    _time(proposal.closure.delivered, anchor, delivered_where)
                    if proposal.closure and proposal.closure.delivered is not None
                    else None
                )
                links.append(
                    ProposalInput(
                        proposal.key,
                        where,
                        proposal.routine,
                        at,
                        tuple(proposal.findings),
                        document.location(("proposals", index, "findings")),
                        closed_at,
                        actor,
                        delivered,
                        delivered_where,
                        f"delivered by {proposal.key}",
                    )
                )
                value: dict[str, object] = {
                    "routine": proposal.routine,
                    "class": proposal.class_,
                    "at": proposal.at,
                    "title": proposal.title,
                    "body": generate_text(
                        proposal.body, seed=self._seed, prefix=prefix, key=proposal.key, field="body"
                    ),
                    "closure": closure,
                }
                if "findings" in proposal.model_fields_set:
                    value["findings"] = list(proposal.findings)
                for name in ("class", "title", "body"):
                    if not cast(str, value[name]).strip():
                        raise ApplicationRefusal(
                            f"{document.location(('proposals', index, name))}: {name} must not be blank"
                        )
                context: dict[str, object] = {
                    "project": project,
                    "project_id": snapshot.project_ids.get(project),
                    "closure_actor_key": actor,
                    "closure_actor_id": person_ids.get(actor) if actor else None,
                }
                if identity:
                    context["id"] = identity
                    proposal_ids[proposal.key] = identity
                context["finding_keys"] = tuple(proposal.findings)
                current = snapshot.proposals.get(identity or "")
                if current is None:
                    intentions.append(Intention("proposal", proposal.key, "create", value, context))
                    continue
                changes: list[Difference] = []
                for field_name, actual, expected in (
                    ("routine", current.get("routine_name"), proposal.routine),
                    ("class", current.get("class", current.get("class_")), proposal.class_),
                    ("title", current.get("title"), proposal.title),
                    ("body", current.get("body"), value["body"]),
                    ("at", _utc(current.get("created_at")), at),
                    ("project", current.get("project_id"), snapshot.project_ids.get(project)),
                ):
                    if field_name == "project" and expected is None:
                        continue
                    if actual != expected:
                        changes.append(_difference("proposal", proposal.key, field_name, actual, expected))
                if "closure" in proposal.model_fields_set:
                    actual_closure = snapshot.closures.get(identity or "")
                    expected_closure = (
                        None
                        if closure is None
                        else {
                            "closure": closure["kind"],
                            "item_outcome": closure.get("item_outcome"),
                            "closed_by": person_ids.get(cast(str, actor)),
                            "closed_at": _time(cast(str, closure["at"]), anchor, where),
                        }
                    )
                    normalized = (
                        None
                        if actual_closure is None
                        else {
                            "closure": actual_closure.get("closure"),
                            "item_outcome": actual_closure.get("item_outcome"),
                            "closed_by": actual_closure.get("closed_by"),
                            "closed_at": _utc(actual_closure.get("closed_at")),
                        }
                    )
                    if normalized != expected_closure:
                        changes.append(_difference("proposal", proposal.key, "closure", normalized, expected_closure))
                if "findings" in proposal.model_fields_set:
                    held_links = sorted(
                        record_keys.get(("finding", finding_id), finding_id)
                        for finding_id in snapshot.links.get(identity or "", ())
                    )
                    if held_links != sorted(proposal.findings):
                        changes.append(
                            _difference("proposal", proposal.key, "findings", held_links, sorted(proposal.findings))
                        )
                differences.extend(changes)
                action = (
                    "unreconciled" if changes else ("unchanged" if proposal.key in snapshot.ledger_ids else "adopt")
                )
                intentions.append(Intention("proposal", proposal.key, action, value, context))
        history = replay(runs, findings, links, snapshot.instant)
        planned, found = _plan_history(
            history,
            run_values,
            {finding.key: finding for fixture in fixtures for finding in fixture.findings},
            snapshot,
            person_ids,
            record_keys,
            proposal_ids,
            proposal_keys,
        )
        differences.extend(found)
        return ApplicationPlan(_block_ties(tuple(intentions) + planned, history), tuple(differences))
