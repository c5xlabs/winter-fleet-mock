"""The fenced engine runs location hooks against its own resolved inventory and speaks stdio MCP."""

from __future__ import annotations

import json
import os
import select
import subprocess
from pathlib import Path
from typing import cast

from ...opencode2_core.domain import rules
from ...opencode2_core.internal.sessions import Json, Session
from ..domain import fence

_HOOKS = """
import fs from 'node:fs';
const {source, names, sessionID, kind} = JSON.parse(fs.readFileSync(0, 'utf8'));
const plugin = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const hooks = {};
await plugin.default.setup({session:{hook:(key,fn)=>{hooks[key]=fn}, interrupt:()=>{throw Error('interrupted')}}});
if (kind === 'generate') {
  const body = JSON.stringify({tools:names.map(name=>({name}))});
  const event = {kind,sessionID,request:new Request('http://localhost/',{method:'POST',body})};
  await hooks['http.request'](event);
  console.log(await event.response.text());
} else {
  await hooks.context({sessionID,tools:Object.fromEntries(names.map(name=>[name,{}]))});
}
"""


def _location(session: Session) -> tuple[Path, Json, bool] | None:
    directory = Path(session.directory)
    plugin = directory / ".opencode/plugins/winter.js"
    if not plugin.is_file():
        return None
    if fence.refusal(directory, os.environ) or fence.refusal(
        directory, session.environment if session.environment is not None else os.environ
    ):
        return None
    config = directory / "opencode.json"
    if not config.is_file():
        return None
    settings = json.loads(config.read_text())
    server = settings.get("mcp", {}).get("winter")
    if not server or server.get("type") != "local" or server.get("codemode") is not False:
        return None
    search = settings.get("websearch", {})
    return plugin, cast(Json, server), search.get("provider") == "random"


def _mcp(server: Json, method: str, params: Json) -> Json:
    messages = [
        {
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "mock", "version": "1"},
            },
        },
        {"method": "notifications/initialized"},
        {"id": 2, "method": method, "params": params},
    ]
    with subprocess.Popen(
        cast(list[str], server["command"]),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env={**os.environ, **cast(dict[str, str], server.get("environment", {}))},
    ) as process:
        assert process.stdin and process.stdout
        try:
            for message in messages:
                print(json.dumps({"jsonrpc": "2.0", **message}), file=process.stdin, flush=True)
                if "id" not in message:
                    continue
                if not select.select([process.stdout], [], [], 15)[0]:
                    raise TimeoutError("MCP did not answer")
                response = json.loads(process.stdout.readline())
                if response.get("id") != message["id"] or "result" not in response:
                    raise ValueError("MCP request failed")
                if message["id"] == 2:
                    return cast(Json, response["result"])
        finally:
            process.kill()
    raise ValueError("Missing MCP result")


def hook(session: Session, kind: str) -> str:
    location = _location(session)
    if location is None:
        return ""
    plugin, server, search_enabled = location
    names = ["shell", "read", "subagent", "webfetch"]
    if search_enabled:
        names.append("websearch")
    names.extend("winter_" + str(t["name"]) for t in cast(list[Json], _mcp(server, "tools/list", {})["tools"]))
    data = {
        "sessionID": session.id,
        "kind": kind,
        "source": plugin.read_text(),
        "names": [n for n in names if not rules.withheld(session.permissions, n)],
    }
    return subprocess.run(
        ["node", "--input-type=module", "-e", _HOOKS],
        input=json.dumps(data),
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    ).stdout.strip()


def winter(session: Session, arguments: Json) -> str | None:
    location = _location(session)
    if location is None or rules.evaluate(session.permissions, "winter_winter", "*") != "allow":
        return None
    _, server, _ = location
    result = _mcp(server, "tools/call", {"name": "winter", "arguments": arguments})
    return "\n".join(str(item["text"]) for item in cast(list[Json], result["content"]))
