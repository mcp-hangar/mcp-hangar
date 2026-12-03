"""Tier 0 live verification: a front-door listing records no authorization denial (#2345).

BLACK-BOX against a REAL ``mcp-hangar serve --http`` over the shipped
streamable-HTTP ``/mcp`` surface with ``tool_access.mode: front_door`` and API-key
auth. Which ``hangar_*`` tools a caller is shown used to be decided by one
``authorize`` per tool, so every ``tools/list`` by a caller without a management
grant wrote an ``authorization_denied`` WARNING for each tool it lacked. The
server's own JSON log is read back:

- a ``tools/list`` by a caller with no grant, and by a ``viewer``, writes no
  ``authorization_denied`` line;
- a ``viewer`` calling ``hangar_list`` is served;
- a ``viewer`` calling ``hangar_stop``, which it is not shown, gets the plain
  ``-32601`` and leaves exactly one ``authorization_denied`` line, for
  ``mcp_servers:lifecycle``.

This is the shipped bootstrap's authorizer behind the shipped transport, which a
unit test with a hand-built authorizer cannot vouch for. Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live/test_t0_management_visibility_records_no_denial.py \
        -m "live and t0" -o addopts=""
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.live import _group_support as gs
from tests.live.conftest import _MATH_SERVER, running_hangar

pytestmark = [pytest.mark.live, pytest.mark.t0]

_NO_GRANT = "tenant-nogrant"
_VIEWER = "tenant-viewer"

_CONFIG = """\
logging:
  level: INFO
  json_format: true
tool_access:
  mode: front_door
auth:
  enabled: true
  allow_anonymous: false
  api_key:
    enabled: true
    header_name: X-API-Key
  storage:
    driver: sqlite
    path: {auth_db}
  role_assignments:
    - principal: "svc:{viewer}"
      role: viewer
      scope: global
mcp_servers:
  math:
    mode: subprocess
    command: ["{python}", "{server}"]
    env:
      MCP_TRANSPORT: stdio
    idle_ttl_s: 60
    tool_projection:
      flat: [add]
"""


@dataclass
class _FrontDoor:
    base_url: str
    keys: dict[str, str]
    log_path: Path

    def denials(self) -> list[dict[str, Any]]:
        lines = []
        for raw in self.log_path.read_text(errors="replace").splitlines():
            if not raw.startswith("{"):
                continue
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if line.get("event") == "authorization_denied":
                lines.append(line)
        return lines


@pytest.fixture(scope="module")
def front_door(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_FrontDoor]:
    if not _MATH_SERVER.exists():
        pytest.skip(f"stub backend not found at {_MATH_SERVER}")
    workdir = tmp_path_factory.mktemp("management_visibility")
    auth_db = workdir / "auth.db"
    try:
        keys = gs.seed_tenant_keys(auth_db, [_NO_GRANT, _VIEWER])
    except Exception as exc:  # noqa: BLE001 -- fixture prerequisite: skip, never fail
        pytest.skip(f"could not seed tenant API keys: {exc}")

    config = _CONFIG.format(auth_db=str(auth_db), viewer=_VIEWER, python=sys.executable, server=str(_MATH_SERVER))
    with running_hangar(workdir, config) as hangar:
        yield _FrontDoor(base_url=hangar.base_url, keys=keys, log_path=hangar.log_path)


def _session(front_door: _FrontDoor, tenant: str, calls: list[str]) -> tuple[set[str], list[str]]:
    """List, then call each of *calls* with no arguments; return (listed names, how each call ended)."""
    from mcp import ClientSession

    from mcp_hangar._sdk_compat import McpError
    from tests.live._mcp_client import open_mcp_streams

    async def _run() -> tuple[set[str], list[str]]:
        headers = {"X-API-Key": front_door.keys[tenant]}
        async with open_mcp_streams(f"{front_door.base_url}/mcp", headers) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = {tool.name for tool in (await session.list_tools()).tools}
                seen = []
                for tool in calls:
                    try:
                        result = await session.call_tool(tool, {})
                    except McpError as exc:
                        seen.append(f"jsonrpc {exc.error.code}")
                        continue
                    seen.append("isError" if getattr(result, "is_error", False) else "result")
        return listed, seen

    return asyncio.run(_run())


def test_a_listing_without_a_management_grant_records_no_denial(front_door: _FrontDoor) -> None:
    before = len(front_door.denials())

    listed, _ = _session(front_door, _NO_GRANT, [])

    assert "hangar_list" not in listed and "hangar_whoami" in listed, listed
    assert front_door.denials()[before:] == []


def test_a_viewer_is_shown_its_tools_without_a_denial_and_a_hidden_call_is_recorded_once(
    front_door: _FrontDoor,
) -> None:
    before = len(front_door.denials())

    listed, seen = _session(front_door, _VIEWER, ["hangar_list", "hangar_stop"])

    assert "hangar_list" in listed and "hangar_stop" not in listed, listed
    assert seen == ["result", "jsonrpc -32601"], seen
    denials = front_door.denials()[before:]
    assert [(d["principal_id"], d["resource_type"], d["action"]) for d in denials] == [
        (f"svc:{_VIEWER}", "mcp_servers", "lifecycle")
    ], denials
