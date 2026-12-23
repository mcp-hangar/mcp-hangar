"""Tier 0 live verification: a call through a group checks the pin of the member it reaches (#2460).

BLACK-BOX against a REAL ``mcp-hangar serve --http``, over streamable HTTP. A
tool can be pinned on a group and on its members, each scope with its own
``digest_enforcement``. A call naming the group used to read a member's pin only
when the group had none, and always in the group's mode. Both directions are
driven here, through ``hangar_call`` in ``egress`` and through the front door
with two members of which one no longer matches its pin.

Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live/test_t0_group_call_checks_member_pin.py \
        -m "live and t0" -o addopts=""
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from mcp_hangar.domain.services.digest_computation import compute_tool_digest
from tests.live import _group_support as gs
from tests.live.conftest import running_hangar
from tests.live.test_t0_http_drifted_tool_is_withheld import _Client, _payload

pytestmark = [pytest.mark.live, pytest.mark.t0]

_TENANT = "tenant-pins"
_TOOL = {
    "name": "echo",
    "description": "Echo the text back.",
    "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
}
_CURRENT = compute_tool_digest(_TOOL).sha256
_STALE = "a" * 64  # matches no definition

#: A stdio MCP upstream whose one tool answers with the member's id.
_UPSTREAM = f"""\
import json
import sys

TOOL = json.loads({json.dumps(_TOOL)!r})

for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    result = {{}}
    if method == "initialize":
        result = {{
            "protocolVersion": request["params"].get("protocolVersion", "2025-06-18"),
            "capabilities": {{"tools": {{}}}},
            "serverInfo": {{"name": sys.argv[1], "version": "0"}},
        }}
    elif method == "tools/list":
        result = {{"tools": [TOOL]}}
    elif method == "tools/call":
        result = {{"content": [{{"type": "text", "text": "served by " + sys.argv[1]}}]}}
    print(json.dumps({{"jsonrpc": "2.0", "id": request["id"], "result": result}}), flush=True)
"""


def _config(
    workdir: Path, *, front_door: bool, group: dict[str, Any], members: dict[str, dict[str, Any]]
) -> tuple[str, str]:
    """A group ``pool`` of *members*, each scope with its ``tool_projection``; and an API key that may call it."""
    upstream = workdir / "upstream.py"
    upstream.write_text(_UPSTREAM)
    auth_db = workdir / "auth.db"
    key = gs.seed_tenant_keys(auth_db, [_TENANT])[_TENANT]
    flat = {"flat": ["echo"]} if front_door else {}
    servers: dict[str, Any] = {
        member: {
            "mode": "subprocess",
            "command": [sys.executable, str(upstream), member],
            "tool_projection": {**projection, **flat},
        }
        for member, projection in members.items()
    }
    servers["pool"] = {
        "mode": "group",
        "strategy": "round_robin",
        "members": [{"id": member} for member in members],
        "tool_projection": {**group, **flat},
    }
    config = {
        "logging": {"level": "WARNING"},
        "tool_access": {"mode": "front_door" if front_door else "egress"},
        "auth": {
            "enabled": True,
            "allow_anonymous": False,
            "api_key": {"enabled": True, "header_name": "X-API-Key"},
            "storage": {"driver": "sqlite", "path": str(auth_db)},
            "role_assignments": [
                {"principal": f"group:{gs.SVC_GROUP}", "role": "service-account", "scope": "global"},
            ],
        },
        "mcp_servers": servers,
    }
    return yaml.safe_dump(config), key


def _pin(digest: str, mode: str) -> dict[str, Any]:
    return {"pins": {"echo": digest}, "digest_enforcement": mode}


def _hangar_call(client: _Client, target: str) -> dict[str, Any]:
    calls = [{"mcp_server": target, "tool": "echo", "arguments": {"text": "hi"}}]
    result = _payload(client.post("tools/call", {"name": "hangar_call", "arguments": {"calls": calls}}))["result"]
    batch = result.get("structuredContent") or json.loads(result["content"][0]["text"])
    return dict(batch["results"][0])


def _flat_calls(client: _Client, count: int) -> list[str]:
    """What *count* front-door calls answered, the text of each."""
    answers = []
    for _ in range(count):
        payload = _payload(client.post("tools/call", {"name": "echo", "arguments": {"text": "hi"}}))
        answers.append(str(payload["result"]["content"][0]["text"]))
    return answers


@pytest.mark.parametrize(
    ("group", "member", "error_type"),
    [
        pytest.param(_pin(_STALE, "audit"), _pin(_STALE, "block"), "ToolDigestMismatchError", id="member-blocks"),
        pytest.param({"digest_enforcement": "audit"}, _pin(_STALE, "block"), "ToolDigestMismatchError", id="mode-only"),
        pytest.param({}, _pin(_STALE, "audit"), None, id="member-audits"),
    ],
)
def test_hangar_call_answers_the_group_and_the_member_alike(
    tmp_path: Path, group: dict[str, Any], member: dict[str, Any], error_type: str | None
) -> None:
    config, key = _config(tmp_path, front_door=False, group=group, members={"alpha": member})
    with running_hangar(tmp_path, config) as hangar:
        client = _Client(hangar.base_url, key)
        client.initialize()

        for target in ("pool", "alpha"):
            answer = _hangar_call(client, target)
            assert answer["success"] is (error_type is None), (target, answer, hangar.output())
            assert answer["error_type"] == error_type, (target, answer)


def test_the_front_door_refuses_only_the_member_whose_block_pin_does_not_match(tmp_path: Path) -> None:
    config, key = _config(
        tmp_path,
        front_door=True,
        group=_pin(_STALE, "audit"),
        members={"alpha": _pin(_STALE, "block"), "beta": _pin(_CURRENT, "block")},
    )
    with running_hangar(tmp_path, config) as hangar:
        client = _Client(hangar.base_url, key)
        client.initialize()
        client.wait_for("echo", present=True)

        answers = _flat_calls(client, 4)

    assert "served by alpha" not in answers, answers
    assert answers.count("served by beta") == 2, answers
    assert sum("digest_mismatch" in answer for answer in answers) == 2, answers


def test_the_front_door_serves_a_member_whose_pin_only_audits(tmp_path: Path) -> None:
    config, key = _config(
        tmp_path, front_door=True, group={}, members={"alpha": _pin(_STALE, "audit"), "beta": _pin(_CURRENT, "block")}
    )
    with running_hangar(tmp_path, config) as hangar:
        client = _Client(hangar.base_url, key)
        client.initialize()
        client.wait_for("echo", present=True)

        answers = _flat_calls(client, 4)

    assert sorted(answers) == ["served by alpha"] * 2 + ["served by beta"] * 2, answers
