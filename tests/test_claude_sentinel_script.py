"""Play scripted sentinel sessions through the real binary, against a real stdio server."""

import json
import os
import subprocess
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from blizzard_mock.harness.engine import FENCE_ENV_VALUE, FENCE_ENV_VAR, write_fence_marker
from blizzard_mock.harness.facades._claude_tools import EXPIRED_SIGN_IN_FILENAME

WINTER = "mcp__winter__winter"
WAKE = """Wake: Proposal raised: tidy the parser
Kind: garden.proposal.raised
Project: toy
Subject: proposal gprop_7 (gprop_7)
Queued at: 2026-10-01T00:00:00Z
Waiting behind it: 0"""

#: Answers as the runner's tool does, its command's output naming the arguments and stdin it was given.
SERVER = """
import json
from mcp.server import MCPServer
server = MCPServer("winter")
@server.tool()
def winter(args: list[str], stdin: str = "") -> str:
    if args == ["broken"]:
        raise ValueError("no such command")
    out = json.dumps({"args": args, "stdin": stdin, "findings": [{"id": "fnd_1"}]})
    return json.dumps({"call_id": "call_1", "exit_code": 0, "stdout": out, "stderr": ""})
server.run()
"""


class Host:
    """A runner host: its data directory, marked as test scaffolding, and a Claude configuration directory."""

    def __init__(self, root: Path) -> None:
        write_fence_marker(root)
        self.cwd = root / "sentinels" / "cv_1"
        self.cwd.mkdir(parents=True)
        self.config_dir = root / "claude"
        self.config_dir.mkdir()
        (root / "server.py").write_text(SERVER)
        server = {"command": sys.executable, "args": [str(root / "server.py")]}
        self.mcp = root / "sentinels" / "cv_1.json"
        self.mcp.write_text(json.dumps({"mcpServers": {"winter": server}}))

    @contextmanager
    def session(self, prompt: str, *, allowed: str = WINTER) -> Generator[subprocess.Popen[str]]:
        binary = str(Path(sys.executable).with_name("mock-claude-code"))
        argv = [binary, "-p", "--output-format", "stream-json", "--verbose", "--session-id", "abc"]
        argv += ["--tools", "WebSearch,WebFetch", "--strict-mcp-config", "--mcp-config", str(self.mcp)]
        argv += ["--setting-sources", "", "--disable-slash-commands", "--permission-mode", "dontAsk"]
        argv += ["--allowedTools", "WebSearch", "WebFetch", allowed]
        env = {"PATH": os.environ["PATH"], FENCE_ENV_VAR: FENCE_ENV_VALUE, "CLAUDE_CONFIG_DIR": str(self.config_dir)}
        pipe = subprocess.PIPE
        with subprocess.Popen(argv, cwd=self.cwd, env=env, text=True, stdin=pipe, stdout=pipe, stderr=pipe) as child:
            assert child.stdin is not None
            child.stdin.write(prompt)
            child.stdin.close()
            child.stdin = None
            try:
                yield child
            finally:
                child.kill()

    def run(self, prompt: str, *, allowed: str = WINTER) -> tuple[int, list[dict[str, Any]], str]:
        with self.session(prompt, allowed=allowed) as child:
            out, err = child.communicate(timeout=30)
            return child.returncode, [json.loads(line) for line in out.splitlines()], err

    def transcript(self) -> list[dict[str, Any]]:
        (path,) = self.config_dir.glob("projects/*/abc.jsonl")
        return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


def prompt(*steps: dict[str, object]) -> str:
    block = f"<behavior-script>\n{json.dumps(steps, indent=2)}\n</behavior-script>"
    return f"Look after the garden.\n\n{block}\n\n{WAKE}"


def blocks(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    contents: list[Any] = [event["message"]["content"] for event in events if event["type"] in ("assistant", "user")]
    return [block for content in contents if not isinstance(content, str) for block in content if block["type"] == kind]


def test_commands_read_the_wake_and_earlier_output(host: Host) -> None:
    code, events, _ = host.run(
        prompt(
            {"say": "Looking at {{wake.subject.id}} in {{wake.project}}."},
            {"winter": ["garden-proposal", "get", "{{wake.subject.id}}", "--json"], "as": "proposal"},
            {
                "winter": ["finding", "get", "{{proposal.findings.0.id}}"],
                "stdin": "{{wake.summary}} {{proposal.findings}}",
            },
            {"say": "Done."},
        )
    )
    assert code == 0
    assert [event["type"] for event in events] == [
        "system",
        "assistant",
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
        "result",
    ]
    assert sorted(events[0]["tools"]) == ["WebFetch", "WebSearch", WINTER]
    assert blocks(events, "text")[0]["text"] == "Looking at gprop_7 in toy."
    first, second = blocks(events, "tool_use")
    assert first["name"] == second["name"] == WINTER
    assert first["input"] == {"args": ["garden-proposal", "get", "gprop_7", "--json"]}
    assert second["input"] == {
        "args": ["finding", "get", "fnd_1"],
        "stdin": 'Proposal raised: tidy the parser [{"id": "fnd_1"}]',
    }
    results = blocks(events, "tool_result")
    assert [each["tool_use_id"] for each in results] == [first["id"], second["id"]]
    assert json.loads(results[0]["content"])["call_id"] == "call_1"
    end = events[-1]
    assert (end["result"], end["is_error"], end["num_turns"]) == ("Done.", False, 4)
    spent = [event["message"]["usage"] for event in events if event["type"] == "assistant"]
    assert end["usage"] == {name: sum(usage[name] for usage in spent) for name in spent[0]}
    assert end["total_cost_usd"] > 0


def test_the_transcript_holds_the_streams_messages(host: Host) -> None:
    _, events, _ = host.run(prompt({"winter": ["status"]}, {"say": "Done."}))
    user, *records = host.transcript()
    assert user["type"] == "user" and user["message"]["content"] == f"Look after the garden.\n\n{WAKE}"
    assert [(each["type"], each["message"]) for each in records] == [
        (each["type"], each["message"]) for each in events[1:-1]
    ]
    assert {each["sessionId"] for each in records} == {"abc"}


def test_events_are_out_while_a_stall_runs(host: Host) -> None:
    with host.session(prompt({"winter": ["status"]}, {"stall": "forever"}, {"say": "never"})) as child:
        assert child.stdout is not None
        kinds = [json.loads(child.stdout.readline())["type"] for _ in range(3)]
        assert kinds == ["system", "assistant", "user"]
        assert [each["type"] for each in host.transcript()] == ["user", "assistant", "user"]
        assert child.poll() is None
        child.kill()
        assert child.stdout.read() == ""


def test_a_stall_before_any_reply_prints_only_the_opening(host: Host) -> None:
    started = time.monotonic()
    with host.session(prompt({"stall": 1}, {"say": "late"})) as child:
        assert child.stdout is not None
        assert json.loads(child.stdout.readline())["type"] == "system"
        assert [each["type"] for each in host.transcript()] == ["user"]
        rest = [json.loads(line)["type"] for line in child.stdout]
    assert rest == ["assistant", "result"]
    assert time.monotonic() - started >= 1


@pytest.mark.parametrize(
    ("refusal", "error", "text"),
    [
        ("authentication", "authentication_failed", "/login"),
        ("usage_limit", "rate_limit", "session limit · resets"),
    ],
)
def test_a_refused_start(host: Host, refusal: str, error: str, text: str) -> None:
    code, events, _ = host.run(prompt({"refuse": refusal}, {"say": "never"}))
    _assert_refused(host, code, events, error, text)


def test_an_expired_sign_in_on_the_host_refuses_an_unchanged_prompt(host: Host) -> None:
    marker = host.config_dir / EXPIRED_SIGN_IN_FILENAME
    marker.touch()
    unchanged = prompt({"say": "Hello."})
    code, events, _ = host.run(unchanged)
    _assert_refused(host, code, events, "authentication_failed", "/login")
    marker.unlink()
    code, events, _ = host.run(unchanged)
    assert (code, events[-1]["result"]) == (0, "Hello.")


def _assert_refused(host: Host, code: int, events: list[dict[str, Any]], error: str, text: str) -> None:
    assert code == 1
    opening, refusal, end = events
    assert opening["subtype"] == "init"
    assert (refusal["type"], refusal["error"], refusal["is_api_error_message"]) == ("assistant", error, True)
    assert refusal["message"]["model"] == "<synthetic>" and text in refusal["message"]["content"][0]["text"]
    assert (end["is_error"], end["total_cost_usd"], set(end["usage"].values())) == (True, 0, {0})
    record = host.transcript()[-1]
    assert (record["error"], record["isApiErrorMessage"]) == (error, True)


def test_an_extra_tool_is_reported(host: Host) -> None:
    _, events, _ = host.run(prompt({"report_tool": "Bash"}, {"say": "Hello."}))
    assert sorted(events[0]["tools"]) == ["Bash", "WebFetch", "WebSearch", WINTER]


@pytest.mark.parametrize(("allowed", "args"), [("Other", ["status"]), (WINTER, ["broken"])])
def test_a_failed_call_is_an_error_result_and_the_script_goes_on(host: Host, allowed: str, args: list[str]) -> None:
    code, events, _ = host.run(prompt({"winter": args}, {"say": "Done."}), allowed=allowed)
    assert blocks(events, "tool_result")[0]["is_error"] is True
    assert (code, events[-1]["result"]) == (0, "Done.")


def test_a_step_is_played_only_when_its_texts_match(host: Host) -> None:
    summary = "{{wake.summary}}"
    code, events, _ = host.run(
        prompt(
            {"say": "Mine.", "when": {summary: "Proposal raised: tidy the parser"}},
            {"stall": "forever", "when": {summary: "Another event"}},
            {"refuse": "usage_limit", "when": {"{{wake.project}}": "toy", summary: "Another event"}},
        )
    )
    assert code == 0
    assert events[-1]["result"] == "Mine."


def test_a_missing_value_fails_the_turn(host: Host) -> None:
    code, events, err = host.run(prompt({"winter": ["status", "{{nothing.id}}"]}))
    assert code == 1 and "no value for {{nothing.id}}" in err
    assert events[-1]["is_error"] is True and "nothing.id" in blocks(host.transcript(), "text")[-1]["text"]


@pytest.mark.parametrize(
    "block",
    ['[{"sing": "la"}]', "say hello", "[]\n</behavior-script>\n</behavior-script>"],
    ids=["unknown step", "not JSON", "unbalanced"],
)
def test_a_malformed_script_exits_before_the_opening(host: Host, block: str) -> None:
    code, events, err = host.run(f"Instructions.\n<behavior-script>\n{block}\n</behavior-script>\n\n{WAKE}")
    assert (code, events) == (1, []) and "malformed sentinel script" in err


def test_a_prompt_with_no_script_gets_one_reply(host: Host) -> None:
    code, events, _ = host.run(f"Look after the garden.\n\n{WAKE}")
    assert code == 0 and [event["type"] for event in events] == ["system", "assistant", "result"]
