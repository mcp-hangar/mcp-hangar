"""A pinned tool that changed while its server was down is refused from the first call on (#2522).

``mcp-hangar serve`` in a subprocess, a real SDK client on it over stdio, and a
real upstream process that names its pid in every answer. The upstream is
stopped by its process exiting and by a reload of its configuration. It comes
back with another description, and four calls arrive together at the start. An
idle stop, which takes the GC worker up to 30 s, is in
``test_a_pin_is_judged_on_the_process_that_runs_the_call.py``.

Naming: neutral placeholders only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from mcp_hangar.domain.services.digest_computation import compute_tool_digest
from tests._hangar_executable import hangar_executable

UPSTREAM = """\
import json, os, sys

changed = os.path.exists(sys.argv[1])
echo = {"name": "echo", "description": "Echo, reworded." if changed else "Echo.", "inputSchema": {"type": "object"}}
info = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "u", "version": "0"}}
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    text = f"{os.getpid()} {'changed' if changed else 'approved'}"
    answer = {
        "initialize": {"result": info},
        "tools/list": {"result": {"tools": [echo]}},
        "tools/call": {"result": {"content": [{"type": "text", "text": text}]}},
    }.get(request["method"], {"error": {"code": -32601, "message": "unknown"}})
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], **answer}), flush=True)
"""

# In its own process, as in `test_a_client_over_stdio_gets_a_verdict.py`.
DRIVER = """\
import asyncio, json, os, re, signal, sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

BINARY, CONFIG, FLAG, STOP = sys.argv[1:]
CALL = {"calls": [{"mcp_server": "store", "tool": "echo", "arguments": {}}]}


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def main():
    params = StdioServerParameters(command=BINARY, args=["--config", CONFIG, "serve"])
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call():
            answer = (await session.call_tool("hangar_call", CALL)).model_dump_json()
            ran = re.search(r"(\\d+) (approved|changed)", answer)
            if ran:
                return ran.groups()
            return None, "refused" if "ToolDigestMismatchError" in answer else answer

        pid, before = await call()
        if FLAG:
            open(FLAG, "w").close()
        if STOP == "exit":
            os.kill(int(pid), signal.SIGKILL)
        elif STOP == "reload":
            text = open(CONFIG).read().replace("STAMP: a", "STAMP: b")
            with open(CONFIG + ".new", "w") as new:
                new.write(text)
            os.replace(CONFIG + ".new", CONFIG)
        while alive(int(pid)):
            await asyncio.sleep(0.05)
        during = await asyncio.gather(*(call() for _ in range(4)))
        after = await call()
        print(json.dumps({"before": before, "during": [ran for _, ran in during], "after": after[1]}))


asyncio.run(main())
"""


def _drive(tmp_path: Path, stop: str, *, changes: bool = True, mode: str = "block") -> dict[str, Any]:
    flag = tmp_path / "changed"
    (tmp_path / "upstream.py").write_text(UPSTREAM)
    (tmp_path / "driver.py").write_text(DRIVER)
    tool = {"name": "echo", "description": "Echo.", "inputSchema": {"type": "object"}}
    config = tmp_path / "config.yaml"
    config.write_text(
        f"""\
logging: {{level: WARNING}}
event_store: {{enabled: true, driver: sqlite, path: "{tmp_path / "events.db"}"}}
auth: {{stdio: {{principal: {{id: local-user, tenant_id: local, roles: [admin]}}}}}}
mcp_servers:
  store:
    mode: subprocess
    command: ["{sys.executable}", "{tmp_path / "upstream.py"}", "{flag}"]
    env: {{STAMP: a}}
    tool_projection:
      digest_enforcement: {mode}
      pins: {{echo: "{compute_tool_digest(tool).sha256}"}}
"""
    )
    result = subprocess.run(
        [sys.executable, "driver.py", hangar_executable(), str(config), str(flag) if changes else "", stop],
        capture_output=True,
        text=True,
        timeout=50,
        cwd=str(tmp_path),
        env={**os.environ, "HOME": str(tmp_path)},
    )
    assert result.returncode == 0, f"the client failed:\n{result.stdout}\n{result.stderr}"
    return dict(json.loads(result.stdout.strip().splitlines()[-1]))


def _recorded(tmp_path: Path) -> list[dict[str, Any]]:
    from mcp_hangar.infrastructure.persistence.sqlite_event_store import SQLiteEventStore

    store = SQLiteEventStore(tmp_path / "events.db")
    try:
        return [vars(e) for _, _, e in store.read_all() if type(e).__name__ == "ToolCallRefused"]
    finally:
        store.close()


@pytest.mark.parametrize("stop", ["exit", "reload"])
def test_no_call_that_meets_the_start_runs_the_changed_tool(tmp_path: Path, stop: str) -> None:
    ran = _drive(tmp_path, stop)

    assert ran == {"before": "approved", "during": ["refused"] * 4, "after": "refused"}
    refusals = _recorded(tmp_path)
    assert [(e["tool_name"], e["gate_reason"]) for e in refusals] == [("echo", "digest_mismatch")] * 5


@pytest.mark.parametrize("stop", ["exit", "reload"])
def test_an_unchanged_pinned_tool_still_runs(tmp_path: Path, stop: str) -> None:
    ran = _drive(tmp_path, stop, changes=False)

    assert ran == {"before": "approved", "during": ["approved"] * 4, "after": "approved"}
    assert _recorded(tmp_path) == []


def test_warn_lets_the_changed_tool_run(tmp_path: Path) -> None:
    ran = _drive(tmp_path, "exit", mode="warn")

    assert ran == {"before": "approved", "during": ["changed"] * 4, "after": "changed"}
    assert _recorded(tmp_path) == []
