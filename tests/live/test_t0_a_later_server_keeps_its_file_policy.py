"""Tier 0 live verification: a stored row of an earlier server does not govern a later one under its id (#2331).

Black-box against a REAL ``mcp-hangar serve --http`` with a SQLite auth store.
The file declares a server that gates ``subtract``; a policy denying ``divide``
is set over REST with ``POST /api/auth/policies/provider/<id>``, so the stored
row carries the earlier server's gate and its own deny list. The gateway is
stopped, started on a file without the server, stopped again, and started on a
file that declares a different upstream under the same id, which denies
``add`` and gates ``multiply``. Every call goes through ``hangar_call`` over
the shipped streamable-HTTP ``/mcp`` surface.

The claim: the later server is governed by its file. ``add`` is refused and
``multiply`` is held for approval. The replay used to put the earlier server's
row over the file's lists, so ``add`` ran and ``multiply`` was not gated.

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
_SERVER = "reused"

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


def _servers(command: list[str], tools: dict[str, Any]) -> str:
    server = {"mode": "subprocess", "command": command, "env": {"MCP_TRANSPORT": "stdio"}, "idle_ttl_s": 60}
    return json.dumps({_SERVER: {**server, "tools": tools}})


def _call(base_url: str, key: str, tool: str) -> dict[str, Any]:
    """One call through ``hangar_call`` over streamable-HTTP; its outcome."""
    from mcp import ClientSession

    from tests.live._mcp_client import open_mcp_streams

    calls = [{"mcp_server": _SERVER, "tool": tool, "arguments": {"a": 6, "b": 3}}]

    async def _run():
        async with open_mcp_streams(f"{base_url}/mcp", {"X-API-Key": key}) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool("hangar_call", {"calls": calls})

    result = asyncio.run(asyncio.wait_for(_run(), timeout=60))
    text = "".join(getattr(block, "text", "") or "" for block in result.content or [])
    (outcome,) = json.loads(text)["results"]
    return dict(outcome)


def test_a_later_server_under_a_reused_id_is_governed_by_its_file(tmp_path: Path) -> None:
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

    earlier = _servers([sys.executable, str(_MATH_SERVER)], {"approval_list": ["subtract"]})
    with running_hangar(tmp_path, config(earlier)) as hangar:
        stored = httpx.post(
            f"{hangar.base_url}/api/auth/policies/provider/{_SERVER}",
            json={"deny_list": ["divide"]},
            headers={"X-API-Key": key},
            timeout=30.0,
        )
        assert stored.status_code == 200, stored.text
        assert not _call(hangar.base_url, key, "divide")["success"], "the policy set over REST did not apply"
        assert _call(hangar.base_url, key, "add")["success"]

    with running_hangar(tmp_path, config("{}")):
        pass  # the server left the file

    # A different upstream under the same id: another command line.
    later = _servers(
        [sys.executable, "-u", str(_MATH_SERVER)],
        {"deny_list": ["add"], "approval_list": ["multiply"], "approval_timeout_seconds": 2},
    )
    with running_hangar(tmp_path, config(later)) as hangar:
        added = _call(hangar.base_url, key, "add")
        assert not added["success"], "the earlier server's row lifted the file's deny list"
        assert added["error_type"] == "ToolAccessDeniedError", added

        multiplied = _call(hangar.base_url, key, "multiply")
        assert not multiplied["success"], "the earlier server's row lifted the file's approval gate"
        assert multiplied["error_type"] == "approval_timeout", multiplied

        assert _call(hangar.base_url, key, "divide")["success"], "the earlier server's deny list governs the later one"
