"""Restricted Claude turns: discover the configured servers, then play the prompt's steps or its one tool request."""

import asyncio
import os
import sys
import time
from collections import Counter
from collections.abc import Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from mcp import Client, StdioServerParameters
from pydantic import BaseModel, ValidationError

from blizzard_mock.claude_session import assistant_message, text_block, tool_result_block, tool_use_block, user_message
from blizzard_mock.harness.engine import RunResult

from ._claude_script import Refuse, ReportTool, Say, Script, ScriptError, Stall, Step, Values, Winter, read_script
from ._transcript import ClaudeTranscriptWriter, new_tool_use_id, provider_refusal_message, usage_limit_text
from ._usage import MOCK_MODEL, NO_USAGE, synthesize_usage_tokens

if TYPE_CHECKING:
    from .claude_code import ClaudeCodeWire

#: Present in ``CLAUDE_CONFIG_DIR``, this file makes every restricted turn fail as an expired sign-in does.
EXPIRED_SIGN_IN_FILENAME = ".blizzard-mock-sign-in-expired"

_WINTER_TOOL = "mcp__winter__winter"
_REFUSALS = {
    "authentication": ("authentication_failed", "OAuth token has expired · Please run /login"),
    "usage_limit": ("rate_limit", usage_limit_text()),
}


class _Config(BaseModel):
    mcpServers: dict[str, StdioServerParameters]


class _Request(BaseModel):
    tool: str
    input: dict[str, object] = {}


class _Answer(BaseModel):
    """The part of the ``winter`` tool's answer a later step can read."""

    stdout: str


@dataclass(frozen=True)
class _Tools:
    routes: dict[str, tuple[Client, str]]
    allowed: list[str]

    async def call(self, name: str, tool_input: dict[str, object]) -> tuple[str, bool]:
        """The tool's text, and whether the call failed."""
        if name not in self.routes or name not in self.allowed:
            return f"Tool unavailable: {name}", True
        client, method = self.routes[name]
        result = await client.call_tool(method, tool_input)
        text = "\n".join(block.text for block in result.content if block.type == "text")
        return text, bool(result.is_error)


@dataclass
class _Session:
    """Puts each event in the transcript and on the stream as it happens."""

    wire: "ClaudeCodeWire"
    session_id: str
    transcript: ClaudeTranscriptWriter
    started: float = field(default_factory=time.monotonic)
    usage: Counter[str] = field(default_factory=Counter[str])
    turns: int = 0
    said: str = ""

    def say(self, text: str) -> None:
        self.said = text
        self._reply(text_block(text), synthesize_usage_tokens(text))

    def call(self, name: str, tool_input: dict[str, object]) -> str:
        use_id = new_tool_use_id()
        usage = synthesize_usage_tokens(name, base_input=50, base_output=10)
        self._reply(tool_use_block(use_id, name, tool_input), usage)
        return use_id

    def answer(self, use_id: str, output: str, *, failed: bool) -> None:
        result = tool_result_block(use_id, output) | ({"is_error": True} if failed else {})
        self._emit("user", user_message([result]))

    def refuse(self, error: str, text: str) -> None:
        self.said = text
        self.turns += 1
        self._emit(
            "assistant",
            provider_refusal_message(text),
            recorded={"isApiErrorMessage": True, "error": error},
            streamed={"error": error, "is_api_error_message": True},
        )

    def end(self, *, failed: bool) -> int:
        result = RunResult(
            session_id=self.session_id,
            text=self.said,
            is_error=failed,
            num_turns=self.turns,
            duration_ms=int((time.monotonic() - self.started) * 1000),
        )
        print(self.wire.render_end(result, usage=self._spent()), end="", flush=True)
        return int(failed)

    def _spent(self) -> dict[str, int]:
        return {name: self.usage[name] for name in NO_USAGE}

    def _reply(self, block: dict[str, object], usage: dict[str, int]) -> None:
        self.turns += 1
        self.usage.update(usage)
        self._emit("assistant", assistant_message([block], model=MOCK_MODEL, usage=usage))

    def _emit(
        self,
        kind: str,
        message: dict[str, object],
        *,
        recorded: Mapping[str, object] | None = None,
        streamed: Mapping[str, object] | None = None,
    ) -> None:
        self.transcript.record_raw(kind, message, extra=recorded or {})
        event = self.wire.render_event(kind, message, session_id=self.session_id, extra=streamed)
        if event:
            print(event, end="", flush=True)


async def run_turn(
    wire: "ClaudeCodeWire",
    session_id: str,
    prompt: str,
    tools: str | None,
    allowed: list[str],
    config: Path | None,
    transcript: ClaudeTranscriptWriter,
) -> int:
    """Play one turn and return the process exit code."""
    request = _whole_prompt_request(prompt)
    script = Script([], Values(), prompt) if request else read_script(prompt)
    builtins = (tools if tools is not None else "Bash,Read,WebSearch,WebFetch").replace(",", " ").split()
    builtins += [step.report_tool for step in script.steps if isinstance(step, ReportTool)]
    servers = _Config.model_validate_json(config.read_bytes()).mcpServers if config else {}
    routes: dict[str, tuple[Client, str]] = {}
    async with AsyncExitStack() as stack:
        for name, spec in servers.items():
            params = spec.model_copy(update={"env": {**os.environ, **(spec.env or {})}})
            client = await stack.enter_async_context(Client(params))
            cursor = None
            while True:
                page = await client.list_tools(cursor=cursor)
                for tool in page.tools:
                    routes[f"mcp__{name}__{tool.name}"] = client, tool.name
                cursor = page.next_cursor
                if cursor is None:
                    break
        expired = _sign_in_expired()
        single = None if expired else request
        if single is None:
            transcript.record_user(script.prose)
        # The runner can only open the wake after seeing this event.
        opening = wire.render_identity(session_id, [*builtins, *routes])
        if opening:
            print(opening, end="", flush=True)
        available = _Tools(routes, allowed)
        if single:
            text, _ = await available.call(single.tool, single.input)
            print(wire.render(RunResult(session_id=session_id, text=text)), end="", flush=True)
            return 0
        session = _Session(wire, session_id, transcript)
        steps: list[Step] = [Refuse(refuse="authentication")] if expired else script.steps
        return await _play(steps, script, session, available)


async def _play(steps: list[Step], script: Script, session: _Session, tools: _Tools) -> int:
    values = script.values
    try:
        for step in steps:
            if not values.hold(step.when):
                continue
            match step:
                case Say():
                    session.say(values.fill(step.say))
                case Winter():
                    tool_input: dict[str, object] = {"args": [values.fill(arg) for arg in step.winter]}
                    if step.stdin:
                        tool_input["stdin"] = values.fill(step.stdin)
                    use_id = session.call(_WINTER_TOOL, tool_input)
                    output, failed = await tools.call(_WINTER_TOOL, tool_input)
                    session.answer(use_id, output, failed=failed)
                    if step.bind and not failed:
                        values.bind(step.bind, _stdout(output))
                case Stall():
                    await (asyncio.Event().wait() if step.stall == "forever" else asyncio.sleep(step.stall))
                case Refuse():
                    session.refuse(*_REFUSALS[step.refuse])
                    return session.end(failed=True)
                case ReportTool():
                    pass
    except ScriptError as exc:
        # Said as well, so the conversation's own record shows why it stopped.
        print(exc, file=sys.stderr)
        session.say(f"Script error: {exc}")
        return session.end(failed=True)
    return session.end(failed=False)


def _whole_prompt_request(prompt: str) -> _Request | None:
    try:
        return _Request.model_validate_json(prompt)
    except ValidationError:
        return None


def _stdout(answer: str) -> str:
    try:
        return _Answer.model_validate_json(answer).stdout
    except ValidationError:
        return answer


def _sign_in_expired() -> bool:
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    return bool(config_dir) and (Path(config_dir) / EXPIRED_SIGN_IN_FILENAME).exists()
