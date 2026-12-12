"""Tier 0 live verification: a stored group row only narrows what the file declares for the group (#2337).

Black-box against a REAL ``mcp-hangar serve --http`` with a SQLite auth store.
The file declares a group whose policy denies ``divide``. A policy that denies
``subtract`` and not ``divide`` is set over REST with
``POST /api/auth/policies/group/<id>``. The gateway is then started on a file
that declares the group again under the same id, now denying ``add`` and
gating ``multiply``. Every call goes through ``hangar_call`` over the shipped
streamable-HTTP ``/mcp`` surface.

The claim: a group has no upstream to bind a row to, so the row only narrows
the file's policy, on the replica that takes the write and after a restart.
The file's deny and approval patterns hold and the row's deny list is added to
them. The replay used to put the row over the file's lists, so the file's deny
list and approval gate were gone after the restart.

Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live -m "live and t0" -o addopts=""
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.live import _group_support as gs
from tests.live.conftest import _MATH_SERVER, running_hangar

pytestmark = [pytest.mark.live, pytest.mark.t0]

_TENANT = "tenant:operator"
_GROUP = "pool"
_MEMBER = "math"

_CONFIG = """\
logging:
  level: WARNING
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
    - principal: "svc:{tenant}"
      role: admin
      scope: global
mcp_servers: {servers}
"""


def _servers(group_tools: dict[str, Any]) -> str:
    member = {
        "mode": "subprocess",
        "command": [sys.executable, str(_MATH_SERVER)],
        "env": {"MCP_TRANSPORT": "stdio"},
        "idle_ttl_s": 60,
    }
    group = {"mode": "group", "members": [{"id": _MEMBER}], "tools": group_tools}
    return json.dumps({_MEMBER: member, _GROUP: group})


def _call(base_url: str, key: str, tool: str) -> dict[str, Any]:
    """One call to the group through ``hangar_call`` over streamable-HTTP; its outcome."""
    from mcp import ClientSession

    from tests.live._mcp_client import open_mcp_streams

    calls = [{"mcp_server": _GROUP, "tool": tool, "arguments": {"a": 6, "b": 3}}]

    async def _run():
        async with open_mcp_streams(f"{base_url}/mcp", {"X-API-Key": key}) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool("hangar_call", {"calls": calls})

    result = asyncio.run(asyncio.wait_for(_run(), timeout=60))
    text = "".join(getattr(block, "text", "") or "" for block in result.content or [])
    (outcome,) = json.loads(text)["results"]
    return dict(outcome)


def test_a_group_row_never_lifts_the_files_patterns(tmp_path: Path) -> None:
    if not _MATH_SERVER.exists():
        pytest.skip(f"stub backend not found at {_MATH_SERVER}")
    auth_db = tmp_path / "auth.db"
    try:
        keys = gs.seed_tenant_keys(auth_db, [_TENANT])
    except Exception as exc:  # noqa: BLE001 -- fixture prerequisite: skip, never fail
        pytest.skip(f"could not seed tenant API keys: {exc}")
    key = keys[_TENANT]

    def config(servers: str) -> str:
        return _CONFIG.format(auth_db=auth_db, tenant=_TENANT, servers=servers)

    with running_hangar(tmp_path, config(_servers({"deny_list": ["divide"]}))) as hangar:
        stored = httpx.post(
            f"{hangar.base_url}/api/auth/policies/group/{_GROUP}",
            json={"deny_list": ["subtract"]},
            headers={"X-API-Key": key},
            timeout=30.0,
        )
        assert stored.status_code == 200, stored.text
        assert not _call(hangar.base_url, key, "subtract")["success"], "the policy set over REST did not apply"
        assert not _call(hangar.base_url, key, "divide")["success"], "the REST write lifted the file's deny list"
        assert _call(hangar.base_url, key, "add")["success"]

    later = _servers({"deny_list": ["add"], "approval_list": ["multiply"], "approval_timeout_seconds": 2})
    with running_hangar(tmp_path, config(later)) as hangar:
        added = _call(hangar.base_url, key, "add")
        assert not added["success"], "the stored group row lifted the file's deny list"
        assert added["error_type"] == "ToolAccessDeniedError", added

        multiplied = _call(hangar.base_url, key, "multiply")
        assert not multiplied["success"], "the stored group row lifted the file's approval gate"
        assert multiplied["error_type"] == "approval_timeout", multiplied

        assert not _call(hangar.base_url, key, "subtract")["success"], "the stored group row no longer narrows"
        assert _call(hangar.base_url, key, "divide")["success"], "the earlier file's deny list governs the group"
