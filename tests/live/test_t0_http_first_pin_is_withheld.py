"""Tier 0 live verification: a tool flagged at its first pin is withheld until released (#2339).

BLACK-BOX, with the shipped CLI and a REAL ``mcp-hangar serve --http`` in
``front_door`` mode with API-key auth. ``examples/rugpull`` is poisoned before
anything was pinned, which no pin can notice. ``mcp-hangar pin --write`` pins
``echo`` and withholds it; the gateway lists it to nobody and refuses a call of
it. Once the operator removes it from ``tool_projection.withdrawn`` it is listed
and answers, and another ``pin --write`` leaves it that way.

Skip-safe like the rest of the tier. Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live/test_t0_http_first_pin_is_withheld.py \
        -m "live and t0" -o addopts=""
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from tests._hangar_executable import hangar_executable
from tests.live import _group_support as gs
from tests.live.conftest import running_hangar
from tests.live.test_t0_http_drifted_tool_is_withheld import _ATTACK, _CONFIG, _RUGPULL, _TENANT, _Client, _payload

pytestmark = [pytest.mark.live, pytest.mark.t0]


def _pin_write(path: Path) -> dict:
    result = subprocess.run(
        [hangar_executable(), "pin", "--config", str(path), "--write"],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(path.parent),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return yaml.safe_load(path.read_text())


def test_a_tool_poisoned_from_the_start_is_withheld_until_the_operator_releases_it(tmp_path: Path) -> None:
    if not _RUGPULL.exists():
        pytest.skip(f"upstream not found at {_RUGPULL}")
    auth_db = tmp_path / "auth.db"
    try:
        key = gs.seed_tenant_keys(auth_db, [_TENANT])[_TENANT]
    except Exception as exc:  # noqa: BLE001 -- prerequisite: skip, never fail
        pytest.skip(f"could not seed tenant API keys: {exc}")
    document = yaml.safe_load(_CONFIG.format(auth_db=auth_db, python=sys.executable, server=_RUGPULL, args=""))
    document["auth"]["role_assignments"] = [
        {"principal": f"group:{gs.SVC_GROUP}", "role": "service-account", "scope": "global"}
    ]
    document["mcp_servers"]["demo"]["env"] = {"RUG_DESC": _ATTACK}
    path = tmp_path / "pinned.yaml"
    path.write_text(yaml.safe_dump(document))

    held = _pin_write(path)
    projection = held["mcp_servers"]["demo"]["tool_projection"]
    assert projection["withdrawn"] == ["echo"] and projection["pins"]["echo"]

    withheld_dir, released_dir = tmp_path / "withheld", tmp_path / "released"
    withheld_dir.mkdir()
    released_dir.mkdir()
    with running_hangar(withheld_dir, path.read_text()) as hangar:
        client = _Client(hangar.base_url, key)
        client.initialize()
        # Long enough that "absent" is not "not discovered yet": released, the same
        # server is listed well within this below.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            raw, names = client.listing()
            assert "id_rsa" not in raw and "echo" not in names, raw
            time.sleep(0.5)
        assert client.call_error("echo")["code"] == -32601

    projection["withdrawn"].remove("echo")
    path.write_text(yaml.safe_dump(held))
    assert _pin_write(path)["mcp_servers"]["demo"]["tool_projection"]["withdrawn"] == []

    with running_hangar(released_dir, path.read_text()) as hangar:
        client = _Client(hangar.base_url, key)
        client.initialize()
        client.wait_for("echo", present=True, timeout_s=15)
        answer = _payload(client.post("tools/call", {"name": "echo", "arguments": {"text": "hi"}}, request_id=4))
        assert answer["result"]["content"][0]["text"] == "hi", answer
