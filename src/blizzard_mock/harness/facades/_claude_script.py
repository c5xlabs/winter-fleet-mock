"""The steps a restricted Claude turn plays, found inside its prompt, and the values they refer to."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, TypeAdapter, ValidationError

from blizzard_mock.harness.engine import BehaviorScriptTagError, split_behavior_script

_REFERENCE = re.compile(r"\{\{\s*([\w-]+(?:\.[\w-]+)*)\s*\}\}")


class ScriptError(ValueError):
    """The prompt's steps cannot be read, or name a value the session does not have."""


class _Step(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    #: The step is played only when each text, once filled, is the one given for it.
    when: dict[str, str] = Field(default_factory=dict[str, str])


class Say(_Step):
    say: str


class Winter(_Step):
    winter: list[str]
    stdin: str = ""
    #: The name later steps read the command's output by.
    bind: str | None = Field(default=None, alias="as")


class Stall(_Step):
    stall: NonNegativeFloat | Literal["forever"]


class Refuse(_Step):
    refuse: Literal["authentication", "usage_limit"]


class ReportTool(_Step):
    report_tool: str


type Step = Say | Winter | Stall | Refuse | ReportTool
_STEPS: TypeAdapter[list[Step]] = TypeAdapter(list[Step])


@dataclass
class Values:
    """What ``{{name.field.0}}`` reads: the wake, and each named command's output."""

    _named: dict[str, object] = field(default_factory=dict[str, object])

    def bind(self, name: str, output: str) -> None:
        try:
            self._named[name] = json.loads(output)
        except ValueError:
            self._named[name] = output

    def fill(self, text: str) -> str:
        return _REFERENCE.sub(lambda found: self._read(found[1]), text)

    def hold(self, when: dict[str, str]) -> bool:
        return all(self.fill(text) == expected for text, expected in when.items())

    def _read(self, path: str) -> str:
        value: Any = self._named
        for part in path.split("."):
            try:
                value = value[int(part) if isinstance(value, list) else part]
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise ScriptError(f"no value for {{{{{path}}}}}") from exc
        return value if isinstance(value, str) else json.dumps(value)


@dataclass(frozen=True)
class Script:
    steps: list[Step]
    values: Values
    #: The prompt without its steps.
    prose: str


def read_script(prompt: str) -> Script:
    """The steps in the prompt's ``<behavior-script>`` block; a prompt with none gets one plain reply."""
    try:
        tagged = split_behavior_script(prompt)
        steps: list[Step] = [Say(say="No script in the prompt.")]
        if tagged:
            steps = _STEPS.validate_json(tagged.script)
    except (BehaviorScriptTagError, ValidationError) as exc:
        raise ScriptError(f"malformed sentinel script: {exc}") from exc
    prose = tagged.prose if tagged else prompt
    return Script(steps, Values({"wake": _wake(prose)}), prose)


def _wake(prose: str) -> dict[str, object]:
    """The wake's ``Label: value`` lines, which end the prompt, keyed by label."""
    _, found, rest = f"\n{prose}".rpartition("\nWake: ")
    if not found:
        return {}
    summary, *lines = rest.splitlines() or [""]
    wake: dict[str, object] = {"summary": summary}
    for line in lines:
        label, _, value = line.partition(": ")
        wake[label.lower().replace(" ", "_")] = value
    if isinstance(subject := wake.get("subject"), str):
        kind, _, named = subject.partition(" ")
        wake["subject"] = {"kind": kind, "id": named.partition(" ")[0]}
    return wake
