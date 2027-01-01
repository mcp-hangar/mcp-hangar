"""Tier 0 live verification: a gated call stays gated when its policy's channel plugin is not installed (#2437).

BLACK-BOX against a real ``mcp-hangar serve`` over stdio. The policy names a channel
no installed plugin provides, and its block is still in the file, as after an
uninstall. The upstream counts its own runs. Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live -m "live and t0" -o addopts=""
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.live import test_t0_approval_hold_outside_call_budget as hold

pytestmark = [pytest.mark.live, pytest.mark.t0]


@pytest.fixture
def config(tmp_path: Path) -> tuple[Path, Path]:
    head = hold._STDIO.format(approvals="approvals:\n  stdio_wait_seconds: 15\n  heron:\n    token: not-read\n")
    path, runs = hold._write_config(tmp_path, head, window=60)
    path.write_text(
        path.read_text().replace("approval_list: [echo]", "approval_list: [echo]\n      approval_channel: heron")
    )
    return path, runs


def test_a_call_nobody_approves_is_held_and_refused(config: tuple[Path, Path]) -> None:
    path, runs = config

    failed, text, _, took = hold._over_stdio(path, "never", approve=False)

    assert failed, text
    assert took > 15, took
    assert not runs.exists()
    assert len(hold._rows(path, "expired")) == 1


def test_an_approved_call_runs_once(config: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hold, "_APPROVE_AFTER_S", 0.0)
    path, runs = config

    failed, text, said, _ = hold._over_stdio(path, "released", approve=True)

    assert "approved by local-user" in said, said
    assert (failed, text) == (False, "released")
    assert runs.read_text().splitlines() == ["released"]
