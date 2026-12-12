"""Tier 0 live verification: a tool definition that cannot be served is withheld alone (#2398, #2399).

BLACK-BOX against the shipped ``mcp-hangar`` with ``tool_access.mode:
front_door``, once over stdio and once over streamable HTTP. The upstream is a
plain JSON-lines stdio server that reads its tool definitions from a file on
every ``tools/list``, so a test can change them while the gateway serves.

* A refresh in which one tool turns unservable (a lone surrogate in its
  description, or a description of ``42``), a pinned tool's description
  changes, and a third tool is reworded. The interval re-check (5 s) finds the
  change. Before the fix the surrogate stopped the refresh, so the pinned tool
  stayed listed with its old definition and the reworded one kept its old
  text; the ``42`` failed ``tools/list`` for every caller. Now the reworded tool
  is served as it is now, the pinned one is withheld as drifted, the bad one is
  withheld, and a call of it is answered like a name that exists nowhere.
* ``hangar_call`` on a gateway in ``egress``: the first call of the bad tool
  starts the server and is refused with ``ToolDefinitionInvalidError``.

Skip-safe like the rest of the tier. Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live/test_t0_a_tool_definition_that_cannot_be_served_is_withheld.py \
        -m "live and t0" -o addopts=""
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession
from mcp.shared.exceptions import MCPError

from mcp_hangar.domain.services.digest_computation import compute_tool_digest
from tests._hangar_executable import hangar_executable
from tests.live import _group_support as gs
from tests.live.conftest import running_hangar
from tests.live.test_t0_http_drifted_tool_is_withheld import _Client

pytestmark = [pytest.mark.live, pytest.mark.t0]

BAD, PINNED, PLAIN = "read_item", "write_item", "delete_item"
_SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}}
_TENANT = "tenant-definitions"
_UNSERVABLE = {"lone_surrogate": "Read the item \ud800.", "non_string_description": 42}

#: A stdio MCP upstream whose tool definitions are read from a file on every
#: ``tools/list``. Plain JSON-RPC lines, so nothing depends on SDK internals; the
#: file and every line are ASCII, a lone surrogate travelling as its escape.
_UPSTREAM = """\
import json
import sys
from pathlib import Path

DEFINITIONS = Path(sys.argv[1])

for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request.get("method")
    if method == "initialize":
        result = {
            "protocolVersion": request["params"].get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "definitions", "version": "0"},
        }
    elif method == "tools/list":
        result = {"tools": json.loads(DEFINITIONS.read_text())}
    elif method == "tools/call":
        result = {"content": [{"type": "text", "text": "did " + request["params"]["name"]}]}
    elif method == "ping":
        result = {}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"],
                          "error": {"code": -32601, "message": "Method not found"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
"""

_CONFIG = """\
logging:
  level: WARNING
tool_projection:
  pin_recheck_interval_s: 5
tool_access:
  mode: {topology}
auth:
  enabled: true
  allow_anonymous: false
  api_key:
    enabled: true
    header_name: X-API-Key
  storage:
    driver: sqlite
    path: {auth_db}
  stdio:
    principal:
      id: local-user
      tenant_id: {tenant}
      roles: [developer]
mcp_servers:
  store:
    mode: subprocess
    command: ["{python}", "{server}", "{definitions}"]
    idle_ttl_s: 300
    tool_projection:
{flat}      pins:
        {pinned}: {pin}
"""


def _definition(name: str, description: Any) -> dict[str, Any]:
    return {"name": name, "description": description, "inputSchema": _SCHEMA}


def _clean() -> list[dict[str, Any]]:
    return [_definition(BAD, "Read the item."), _definition(PINNED, "Write the item."), _definition(PLAIN, "Delete.")]


def _changed(bad: Any) -> list[dict[str, Any]]:
    """One refresh: BAD turns unservable, PINNED drifts from its pin, PLAIN is reworded."""
    return [_definition(BAD, bad), _definition(PINNED, "Write it, differently."), _definition(PLAIN, "Delete it.")]


def _write(path: Path, definitions: list[dict[str, Any]]) -> None:
    path.write_text(json.dumps(definitions))  # ensure_ascii: a lone surrogate is written as its escape


def _config(workdir: Path, definitions: Path, topology: str = "front_door") -> str:
    auth_db = workdir / "auth.db"
    try:
        keys = gs.seed_tenant_keys(auth_db, [_TENANT])
    except Exception as exc:  # noqa: BLE001 -- prerequisite: skip, never fail
        pytest.skip(f"could not seed tenant API keys: {exc}")
    (workdir / "key").write_text(keys[_TENANT])
    server = workdir / "upstream.py"
    server.write_text(_UPSTREAM)
    pin = compute_tool_digest(_definition(PINNED, "Write the item.")).sha256
    return _CONFIG.format(
        topology=topology,
        auth_db=auth_db,
        tenant=_TENANT,
        python=sys.executable,
        server=server,
        definitions=definitions,
        flat=f"      flat: [{BAD}, {PINNED}, {PLAIN}]\n" if topology == "front_door" else "",  # a front-door key
        pinned=PINNED,
        plain=PLAIN,
        pin=pin,
    )


def _until(probe: Any, done: Any, timeout_s: float = 30.0) -> Any:
    deadline = time.monotonic() + timeout_s
    seen = probe()
    while not done(seen) and time.monotonic() < deadline:
        time.sleep(0.5)
        seen = probe()
    return seen


@pytest.mark.parametrize("bad", _UNSERVABLE.values(), ids=_UNSERVABLE.keys())
def test_over_http_a_refresh_withholds_only_the_bad_tool(tmp_path: Path, bad: Any) -> None:
    definitions = tmp_path / "definitions.json"
    _write(definitions, _clean())
    with running_hangar(tmp_path, _config(tmp_path, definitions)) as hangar:
        client = _Client(hangar.base_url, (tmp_path / "key").read_text())
        client.initialize()
        client.wait_for(BAD, present=True)

        _write(definitions, _changed(bad))

        def listed() -> dict[str, Any]:
            response = client.post("tools/list", request_id=2)
            payload = json.loads(response.text) if response.text.lstrip().startswith("{") else None
            if payload is None:
                payload = json.loads(next(line[6:] for line in response.text.splitlines() if line.startswith("data: ")))
            assert "result" in payload, payload
            return {tool["name"]: tool for tool in payload["result"]["tools"]}

        tools = _until(listed, lambda seen: BAD not in seen)
        assert sorted(set(tools) & {BAD, PINNED, PLAIN}) == [PLAIN], hangar.output()
        assert tools[PLAIN]["description"] == "Delete it."
        withheld, nowhere = client.call_error(BAD), client.call_error("no_such_item")
        assert withheld["code"] == nowhere["code"] == -32601
        log = hangar.log_path.read_text(errors="replace")
        assert "tool_definition_withheld" in log and BAD in log, hangar.output()


@pytest.mark.parametrize("bad", _UNSERVABLE.values(), ids=_UNSERVABLE.keys())
def test_over_stdio_a_refresh_withholds_only_the_bad_tool(tmp_path: Path, bad: Any) -> None:
    from tests.live._mcp_client import open_stdio_streams

    definitions = tmp_path / "definitions.json"
    _write(definitions, _clean())
    config = tmp_path / "config.yaml"
    config.write_text(_config(tmp_path, definitions))

    async def _run() -> tuple[dict[str, Any], int]:
        args = ["--config", str(config), "serve"]
        async with open_stdio_streams(hangar_executable(), args, {**os.environ}) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                async def names() -> dict[str, Any]:
                    return {tool.name: tool for tool in (await session.list_tools()).tools}

                for _ in range(60):
                    if BAD in await names():
                        break
                    await asyncio.sleep(0.5)
                _write(definitions, _changed(bad))
                for _ in range(60):
                    tools = await names()
                    if BAD not in tools:
                        break
                    await asyncio.sleep(0.5)
                with pytest.raises(MCPError) as refused:
                    await session.call_tool(BAD, {"x": "1"})
                return tools, refused.value.error.code

    tools, code = asyncio.run(asyncio.wait_for(_run(), timeout=120))

    assert sorted(set(tools) & {BAD, PINNED, PLAIN}) == [PLAIN], tools
    assert tools[PLAIN].description == "Delete it."
    assert code == -32601


@pytest.mark.parametrize("bad", _UNSERVABLE.values(), ids=_UNSERVABLE.keys())
def test_over_stdio_hangar_call_refuses_the_bad_tool_on_a_cold_server(tmp_path: Path, bad: Any) -> None:
    from tests.live._mcp_client import open_stdio_streams

    definitions = tmp_path / "definitions.json"
    _write(definitions, _changed(bad))
    config = tmp_path / "config.yaml"
    config.write_text(_config(tmp_path, definitions, topology="egress"))

    async def _run() -> list[dict[str, Any]]:
        args = ["--config", str(config), "serve"]
        async with open_stdio_streams(hangar_executable(), args, {**os.environ}) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                calls = [{"mcp_server": "store", "tool": tool, "arguments": {"x": "1"}} for tool in (BAD, PLAIN)]
                result = await session.call_tool("hangar_call", {"calls": calls})
                return list(json.loads(result.content[0].text)["results"])

    refused, served = asyncio.run(asyncio.wait_for(_run(), timeout=120))

    assert (refused["success"], refused["error_type"]) == (False, "ToolDefinitionInvalidError"), refused
    assert served["success"] is True, served
