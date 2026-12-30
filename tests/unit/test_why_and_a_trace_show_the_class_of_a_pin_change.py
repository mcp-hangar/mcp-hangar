"""Where the class of a pin change is shown: `mcp-hangar why` with its reason, a trace without (ADR-033 §3, #2446)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mcp_hangar.application.read_models import tool_projection
from mcp_hangar.domain.events import DigestMismatchEvent
from mcp_hangar.domain.services.digest_computation import compute_three_digests
from mcp_hangar.domain.services.digest_validator import DigestValidator
from mcp_hangar.domain.value_objects.tool_digest import DigestEnforcement, DigestPolicy, DigestUnknownPolicy, ToolDigest
from mcp_hangar.infrastructure.persistence.sqlite_event_store import SQLiteEventStore
from mcp_hangar.observability import tracing
from mcp_hangar.pin_recheck import RECHECK_CORRELATION_ID
from mcp_hangar.server import config as config_module
from mcp_hangar.server.cli.main import app
from mcp_hangar.server.cli.services.refusal_log import read_refusals

HOSTILE = "[red]\x1b[31mvalue"


def _event(change: dict[str, Any] | None, refused: bool | None = True) -> DigestMismatchEvent:
    return DigestMismatchEvent(
        mcp_server_id="store",
        tool_name="read_item",
        expected_digest="a" * 64,
        observed_digest="b" * 64,
        enforcement="block",
        correlation_id="c",
        refused=refused,
        change=change,
    )


def _why(tmp_path: Path, event: DigestMismatchEvent, *args: str) -> str:
    db = tmp_path / "events.db"
    SQLiteEventStore(str(db)).append_at_end("refusals", [event])
    result = CliRunner().invoke(app, ["why", "--db", str(db), *args], terminal_width=300)
    assert result.exit_code == 0, result.output
    return result.output


def _reason(tmp_path: Path, event: DigestMismatchEvent) -> str:
    """The reason `why` lists, which the table folds to the terminal."""
    db = tmp_path / "events.db"
    SQLiteEventStore(str(db)).append_at_end("refusals", [event])
    (refusal,) = read_refusals(db, last=1)
    return refusal.reason


def test_the_list_names_the_class_the_reason_and_the_outcome(tmp_path: Path) -> None:
    assert _reason(tmp_path, _event({"class": "description_cue", "reason": "new_cue"})) == (
        "digest differs from the pin; enforcement block; description_cue (new_cue), refused"
    )


def test_a_pin_without_a_class_says_which_it_is(tmp_path: Path) -> None:
    assert _reason(tmp_path, _event({"class": None, "reason": "legacy_pin"}, refused=False)) == (
        "digest differs from the pin; enforcement block; no class (legacy_pin), served"
    )


def test_an_event_older_than_the_class_reads_as_before(tmp_path: Path) -> None:
    assert _reason(tmp_path, _event(None, refused=None)) == "digest differs from the pin; enforcement block"


def test_one_event_in_full_escapes_the_text_the_upstream_wrote(tmp_path: Path) -> None:
    event = _event(
        {"class": "description_cue", "reason": "new_cue", "cues": [{"cue": "url_or_path", "matched_text": HOSTILE}]}
    )
    output = _why(tmp_path, event, event.event_id)

    assert "[red]" in output and "\\u001b[31mvalue" in output
    assert "\x1b" not in output


def test_an_annotation_value_in_the_event_is_bounded() -> None:
    old = {"name": "t", "description": "d", "inputSchema": {}, "annotations": {"note": "x"}}
    new = {**old, "annotations": {"note": "y" * 50_000}}
    parts = compute_three_digests(old)
    pin = ToolDigest(tool_name="t", sha256=parts.sha256, parts=parts)
    policy = DigestPolicy(DigestEnforcement.BLOCK, DigestUnknownPolicy.BLOCK, frozenset({pin}))
    approved = tool_projection.ApprovedDefinition("d", {"note": "x"})

    event = DigestValidator(policy).validate_tool(new, "s", "c", approved=lambda: approved).event

    assert event is not None and event.change is not None
    assert event.change["reason"] == "annotation_without_direction" and len(event.change["new"]) == 1024


def test_a_trace_gets_the_class_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    attributes: dict[str, Any] = {}

    class Span:
        def set_attribute(self, key: str, value: Any) -> None:
            attributes[key] = value

    monkeypatch.setattr(tracing, "_ambient_span", Span)
    tracing.record_pin_change_class("structural")

    assert attributes == {"hangar.pin.change_class": "structural"}


def test_a_reload_that_moves_a_server_and_its_pins_reports_no_change() -> None:
    """The listeners hear of the new pins once the servers they are bound to are in place."""
    from mcp_hangar.server.state import get_runtime

    def servers(port: int) -> dict[str, Any]:
        return {
            "moving": {
                "mode": "remote",
                "endpoint": f"http://host.example:{port}/mcp",
                "tool_projection": {"upstream": f"remote:http://host.example:{port}", "pins": {"t": "a" * 64}},
            }
        }

    seen: list[tuple[str | None, str]] = []
    config_module.build_config(servers(1)).commit(replace=True)

    def listen() -> None:
        pin = tool_projection.get_tool_projection_registry().resolve_pin("moving", "t", None)
        server = get_runtime().repository.get("moving")
        if pin is not None and server is not None:
            seen.append((pin.upstream, server.upstream_identity()))

    tool_projection.add_change_listener(listen)
    try:
        config_module.build_config(servers(2)).commit(replace=True)
    finally:
        tool_projection.remove_change_listener(listen)
        config_module.build_config({}).commit(replace=True)
        get_runtime().repository.remove("moving")
        tool_projection.reset_tool_projection_registry()

    assert seen == [("remote:http://host.example:2",) * 2]


def test_the_change_found_by_a_check_is_told_from_a_refused_call(tmp_path: Path) -> None:
    """The row written when the tool was withheld says no call made it (#2517)."""
    found = _event({"class": "description_cue", "reason": "new_cue"})
    found.correlation_id = RECHECK_CORRELATION_ID
    assert _reason(tmp_path, found).endswith("refused; when the change was found, not a call")
