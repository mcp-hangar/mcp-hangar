"""Tier 0 live verification: a tool pinned with three digests, over real streamable HTTP (ADR-033, #2443).

BLACK-BOX against a REAL ``mcp-hangar serve --http`` with
``tool_access.mode: front_door`` and API-key auth. The upstream reads its tool
definitions from a file on every ``tools/list``, so a test changes them while
the gateway serves; the interval re-check (5 s) finds the change.

Three tools carry the same ``title``, ``annotations`` and ``_meta``:
``read_item`` is pinned with three digests, ``write_item`` with the single
digest of 2.41.0, and ``delete_item`` with a mapping that lacks a member.

* ``read_item`` is listed with its ``annotations``, ``write_item`` without, and
  neither with ``title`` or ``_meta``. ``delete_item`` is not listed and a call
  of it is answered like a name that exists nowhere.
* An annotation change withholds ``read_item``, on the listing, the call and
  REST. ``write_item``, which changed the same way, is still served: its pin
  never covered annotations.
* An annotation RFC 8785 cannot represent withholds its tool alone.

Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live/test_t0_http_three_digest_pin.py \
        -m "live and t0" -o addopts=""
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from mcp_hangar.domain.services.digest_computation import compute_three_digests, compute_tool_digest
from tests.live import _group_support as gs
from tests.live.conftest import RunningHangar, running_hangar
from tests.live.test_t0_a_tool_definition_that_cannot_be_served_is_withheld import _UPSTREAM, _until, _write
from tests.live.test_t0_http_drifted_tool_is_withheld import _Client, _payload

pytestmark = [pytest.mark.live, pytest.mark.t0]

THREE, LEGACY, MALFORMED = "read_item", "write_item", "delete_item"
_TENANT = "tenant-three-digests"
_HINTS = {"readOnlyHint": False, "destructiveHint": True}


def _definition(name: str, annotations: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "description": f"The {name} tool.",
        "inputSchema": {"type": "object", "properties": {"x": {"type": "string"}}},
        "annotations": _HINTS if annotations is None else annotations,
        "title": "A title no pin covers",
        "_meta": {"k": "v"},
    }


def _mapping(tool: dict[str, Any]) -> dict[str, str]:
    parts = compute_three_digests(tool)
    return {"structure": parts.structure, "description": parts.description, "annotations": parts.annotations}


def _config(workdir: Path, definitions: Path) -> tuple[str, str]:
    auth_db = workdir / "auth.db"
    key = gs.seed_tenant_keys(auth_db, [_TENANT])[_TENANT]
    upstream = workdir / "upstream.py"
    upstream.write_text(_UPSTREAM)
    incomplete = _mapping(_definition(MALFORMED))
    del incomplete["annotations"]
    config = {
        "logging": {"level": "WARNING"},
        "tool_projection": {"pin_recheck_interval_s": 5},
        "tool_access": {"mode": "front_door"},
        "auth": {
            "enabled": True,
            "allow_anonymous": False,
            "api_key": {"enabled": True, "header_name": "X-API-Key"},
            "storage": {"driver": "sqlite", "path": str(auth_db)},
            "role_assignments": [{"principal": f"group:{gs.SVC_GROUP}", "role": "admin", "scope": "global"}],
        },
        "mcp_servers": {
            "store": {
                "mode": "subprocess",
                "command": [sys.executable, str(upstream), str(definitions)],
                "idle_ttl_s": 300,
                "tool_projection": {
                    "flat": [THREE, LEGACY, MALFORMED],
                    "pins": {
                        THREE: _mapping(_definition(THREE)),
                        LEGACY: compute_tool_digest(_definition(LEGACY)).sha256,
                        MALFORMED: incomplete,
                    },
                },
            }
        },
    }
    return yaml.safe_dump(config), key


def _listed(client: _Client) -> dict[str, dict[str, Any]]:
    tools = _payload(client.post("tools/list", request_id=2))["result"]["tools"]
    return {tool["name"]: tool for tool in tools if tool["name"] in (THREE, LEGACY, MALFORMED)}


def _over_rest(hangar: RunningHangar, key: str) -> dict[str, dict[str, Any]]:
    response = httpx.get(f"{hangar.base_url}/api/mcp_servers/store/tools", headers={"X-API-Key": key}, timeout=30.0)
    assert response.status_code == 200, response.text
    return {tool["name"]: tool for tool in response.json()["tools"]}


def _call(client: _Client, name: str) -> dict[str, Any]:
    return _payload(client.post("tools/call", {"name": name, "arguments": {"x": "1"}}, request_id=3))


def test_each_tool_is_held_to_the_form_of_its_pin(tmp_path: Path) -> None:
    definitions = tmp_path / "definitions.json"
    _write(definitions, [_definition(name) for name in (THREE, LEGACY, MALFORMED)])
    config, key = _config(tmp_path, definitions)
    with running_hangar(tmp_path, config) as hangar:
        client = _Client(hangar.base_url, key)
        client.initialize()

        tools = _until(lambda: _listed(client), lambda seen: {THREE, LEGACY} <= set(seen))
        assert sorted(tools) == [THREE, LEGACY], hangar.output()
        assert tools[THREE]["annotations"] == _HINTS
        assert "annotations" not in tools[LEGACY]
        assert not {"title", "_meta"} & (set(tools[THREE]) | set(tools[LEGACY])), tools
        assert "result" in _call(client, THREE)
        refused, nowhere = client.call_error(MALFORMED), client.call_error("no_such_item")
        assert refused["code"] == nowhere["code"] == -32601
        rest = _over_rest(hangar, key)
        assert rest[THREE]["digest"] == rest[THREE]["pinned_digest"]
        assert rest[THREE]["annotations"] == _HINTS
        assert rest[LEGACY]["digest"] == rest[LEGACY]["pinned_digest"]
        assert rest[MALFORMED]["withheld"] == "digest_drift"

        # A server that starts to call its tools safe, and says nothing else.
        safer = {"readOnlyHint": True, "destructiveHint": False}
        _write(definitions, [_definition(name, safer) for name in (THREE, LEGACY, MALFORMED)])
        tools = _until(lambda: _listed(client), lambda seen: THREE not in seen)
        assert sorted(tools) == [LEGACY], hangar.output()
        assert client.call_error(THREE)["code"] == -32601
        assert "result" in _call(client, LEGACY)
        rest = _over_rest(hangar, key)
        assert rest[THREE]["withheld"] == "digest_drift"
        assert rest[THREE]["digest"] != rest[THREE]["pinned_digest"]
        assert "annotations" not in rest[THREE]
        assert "tool_digest_pin_drift_detected" in hangar.log_path.read_text(errors="replace")

        # As pinned again, beside a definition that has no digest.
        _write(definitions, [_definition(THREE), _definition(LEGACY, {"x": 2**60})])
        tools = _until(lambda: _listed(client), lambda seen: THREE in seen)
        assert sorted(tools) == [THREE], hangar.output()
        assert _over_rest(hangar, key)[LEGACY] == {"name": LEGACY, "withheld": "invalid_definition"}
