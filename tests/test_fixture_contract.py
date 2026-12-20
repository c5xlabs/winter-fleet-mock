"""Fixture vocabularies must track the sibling's authoritative contracts."""

import json
import subprocess
from typing import Any, get_args

import pytest

from blizzard_mock.mock_data.domain.fixture import enums
from blizzard_mock.mock_data.domain.fixture.garden_history import FINDING_TRANSITIONS
from blizzard_mock.mock_data.domain.hub.chunk_seed import ESCALATION_CAUSES, STATUSES
from blizzard_mock.mock_data.domain.runner.lease_seed import PUBLISHED_REASONS
from blizzard_mock.mock_data.domain.runner.outbound_fact_seed import RUNNER_LOCALLY_PAUSED
from tests.support.application import CHECKOUT, script

pytestmark = pytest.mark.needs_blizzard

_DRIVER = """
import enum, importlib, json, typing
symbols = {
    "Status": "APPLICATION.foundation.chunk_status:ChunkStatus",
    "EscalationCause": "APPLICATION.foundation.escalation_causes:EscalationCause",
    "Lever": "APPLICATION.foundation.declared_lever:DeclaredLever",
    "ClosureKind": "APPLICATION.foundation.garden_proposals:GardenProposalClosureKind",
    "ItemOutcome": "APPLICATION.foundation.garden_proposals:GardenProposalItemOutcome",
    "FindingFactKind": "APPLICATION.foundation.findings:FindingFactKind",
    "Role": "APPLICATION.auth_core:Role",
    "MissReason": "APPLICATION.foundation.subscription_miss:SampleMissReason",
    "Priority": "APPLICATION.foundation.work_items:WorkItemPriority",
    "LandingPolicy": "APPLICATION.foundation.landing_policy:LandingPolicy",
    "UsageKind": "APPLICATION.foundation.usage_kind:UsageKind",
    "VersionRefusal": "APPLICATION.foundation.runner_version:VersionRefusalReason",
    "EventKind": "APPLICATION.foundation.event_log:EventLogKind",
    "EventSeverity": "APPLICATION.foundation.event_log:EventLogSeverity",
    "LeaseClosureReason": "APPLICATION.foundation.leases:LeaseClosureReason",
}
result = {}
for name, path in symbols.items():
    module, symbol = path.split(":")
    value = getattr(importlib.import_module(module), symbol)
    if isinstance(value, type) and issubclass(value, enum.Enum):
        result[name] = [member.value for member in value]
    else:
        result[name] = list(typing.get_args(getattr(value, "__value__", value)))
from APPLICATION.foundation.event_log import EVENT_LOG_SEVERITY
result["severity_map"] = {key: value.value for key, value in EVENT_LOG_SEVERITY.items()}
from APPLICATION.foundation.fact_kinds import RUNNER_LOCALLY_PAUSED
result["paused_report"] = RUNNER_LOCALLY_PAUSED
from APPLICATION.hub.domain.garden.findings.model import FINDING_TRANSITIONS
result["finding_transitions"] = {kind: sorted(states) for kind, states in FINDING_TRANSITIONS.items()}
print(json.dumps(result))
"""


def _authoritative() -> dict[str, Any]:
    python = CHECKOUT.resolve() / ".venv" / "bin" / "python"
    assert python.is_file(), f"no sibling blizzard interpreter at {python}; parity is unverifiable"
    result = subprocess.run([str(python), "-c", script(_DRIVER)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _assert_parity(real: dict[str, Any]) -> None:
    for name in (
        "Status",
        "EscalationCause",
        "Lever",
        "ClosureKind",
        "ItemOutcome",
        "FindingFactKind",
        "MissReason",
        "Priority",
        "LandingPolicy",
        "UsageKind",
        "VersionRefusal",
        "EventKind",
        "EventSeverity",
    ):
        assert set(get_args(getattr(enums, name))) == set(real[name]), f"{name} vocabulary differs"
    assert set(get_args(enums.Role)) == {"guest", "contributor", "admin"}
    assert set(get_args(enums.Role)) <= set(real["Role"])
    assert set(STATUSES) == set(real["Status"])
    assert set(ESCALATION_CAUSES) == set(real["EscalationCause"])
    assert real["severity_map"] == enums.EVENT_LOG_SEVERITY
    mirrored = {kind: sorted(states) for kind, states in FINDING_TRANSITIONS.items()}
    assert real["finding_transitions"] == mirrored, "finding transitions differ"


def test_vocabulary_contract() -> None:
    _assert_parity(_authoritative())


def test_guard_detects_divergence() -> None:
    real = _authoritative()
    real["UsageKind"] = [*real["UsageKind"], "future"]
    with pytest.raises(AssertionError, match="UsageKind vocabulary differs"):
        _assert_parity(real)


def test_guard_detects_finding_vocabulary_divergence() -> None:
    real = _authoritative()
    real["FindingFactKind"] = [*real["FindingFactKind"], "future"]
    with pytest.raises(AssertionError, match="FindingFactKind vocabulary differs"):
        _assert_parity(real)


def test_guard_detects_finding_transition_divergence() -> None:
    real = _authoritative()
    real["finding_transitions"]["reopened"] = [*real["finding_transitions"]["reopened"], "live"]
    with pytest.raises(AssertionError, match="finding transitions differ"):
        _assert_parity(real)


def test_the_brakes_report_is_the_fact_kind_the_runner_reports_its_pause_as() -> None:
    assert _authoritative()["paused_report"] == RUNNER_LOCALLY_PAUSED


def test_the_closure_reasons_a_mirror_writes_are_the_runners_published_ones() -> None:
    assert sorted(PUBLISHED_REASONS) == sorted(_authoritative()["LeaseClosureReason"])
