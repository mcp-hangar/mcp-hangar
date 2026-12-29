"""Tier 0 live verification: a call of a withheld tool is in the event store, a made-up name is not (#2517).

BLACK-BOX, with the shipped CLI and a REAL ``mcp-hangar serve --http`` in
``front_door`` mode with API-key auth. ``examples/rugpull``'s ``echo`` is
withheld twice over: drifted from its pin, and flagged at its first pin. Each
call of it leaves one ``ToolCallRefused``. The gateway is stopped right after the
last call, so a record still waiting to be written then is written by the stop.

Skip-safe like the rest of the tier. Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live/test_t0_http_a_withheld_call_is_recorded.py \
        -m "live and t0" -o addopts=""
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from mcp_hangar.server.cli.services.refusal_log import read_refusals
from tests._hangar_executable import hangar_executable
from tests.live.conftest import running_hangar
from tests.live.test_t0_http_drifted_tool_is_withheld import _ATTACK, _RUGPULL, _Client, _pinned_config

pytestmark = [pytest.mark.live, pytest.mark.t0]


@pytest.mark.parametrize(
    ("poisoned", "gate", "reason"),
    [("after", "digest_pin", "digest_mismatch"), ("before", "withdrawal", "tool_withdrawn")],
    ids=["drifted", "first-pin"],
)
def test_each_call_is_recorded_and_no_made_up_name_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, poisoned: str, gate: str, reason: str
) -> None:
    if poisoned == "before":
        monkeypatch.setenv("RUG_DESC", _ATTACK)  # what `pin --write` first sees
        config = _pinned_config(tmp_path, _RUGPULL)
        assert "withdrawn:" in config, config
    else:
        config = _pinned_config(tmp_path, _RUGPULL, env=json.dumps(_ATTACK))

    # Ready once the upstream is projected: before that `echo` is a name nobody holds.
    config = config.replace("  mode: front_door\n", "  mode: front_door\n  required_catalogue: {servers: [demo]}\n")
    assert "required_catalogue" in config, config
    with running_hangar(tmp_path, config, wait_for_ready=True) as hangar:
        client = _Client(hangar.base_url, (tmp_path / "key").read_text())
        client.initialize()
        made_up = [client.call_error(f"made_up_{n}") for n in range(5)]
        withheld = [client.call_error("echo") for _ in range(3)]

    assert withheld == [{"code": -32601, "message": "Tool 'echo' not found"}] * 3
    assert made_up[0] == {"code": -32601, "message": "Tool 'made_up_0' not found"}

    recorded = read_refusals(tmp_path / "data" / "events.db", last=50)
    calls = [(r.server, r.tool, r.gate, r.reason) for r in recorded if r.event_type == "ToolCallRefused"]
    assert calls == [("demo", "echo", gate, reason)] * 3

    why = subprocess.run(
        [hangar_executable(), "--config", str(tmp_path / "config.yaml"), "why"],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(tmp_path),
    )
    assert why.returncode == 0 and why.stdout.count(reason) == 3, why.stdout + why.stderr
