"""A mismatch with a pin is recorded with its class, on a call and by the re-check (ADR-033 §3, #2446).

What the class decides under ``description_changes`` is elsewhere: here every class
follows ``digest_enforcement``, and the event says which it is and why.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mcp_hangar.application.read_models.tool_projection import get_tool_projection_registry
from mcp_hangar.domain.services.description_screen import SCREEN_VERSION
from mcp_hangar.domain.value_objects.tool_digest import UNREADABLE_PIN_SHA256, DigestEnforcement, ToolDigest
from mcp_hangar.server.context import get_context

from ._front_door_harness import SERVER
from ._pin_change_harness import (
    CHANGES,
    MATCHED,
    READ,
    approved,
    call,
    pin,
    recheck,
    serve,
    served,
    single_digest_pin,
    smuggled,
    three_digest_pin,
)


@pytest.mark.parametrize("name", CHANGES)
def test_a_call_and_the_recheck_name_one_class_and_the_answer_names_none(tmp_path: Path, name: str) -> None:
    """T1, T2, T8 and the call's half of T13."""
    change, expected, cause = CHANGES[name]
    with approved(tmp_path) as (door, events):
        pinned = three_digest_pin(served())
        pin(pinned)
        assert call(door)[0] is None and events == []

        serve(door, **change)
        error, answer = call(door)

        assert error == "ToolDigestMismatchError" and door.upstream.called == [READ]
        assert not smuggled(answer), answer
        by_recheck, by_call = events
        assert by_recheck.change == by_call.change and by_recheck.refused is by_call.refused is True
        seen = by_call.change or {}
        assert (seen["class"], seen["reason"], seen["screen_version"]) == (expected, cause, SCREEN_VERSION)
        parts = three_digest_pin(served()).parts
        assert pinned.parts and parts
        assert seen["expected"] == vars(pinned.parts) and seen["observed"] == vars(parts)
        assert (by_call.expected_digest, by_call.observed_digest) == (pinned.sha256, parts.sha256)


def test_a_new_cue_names_what_it_matched_in_the_event(tmp_path: Path) -> None:
    with approved(tmp_path) as (door, events):
        pin(three_digest_pin(served()))
        serve(door, **CHANGES["cue"][0])

        change = events[0].change or {}
        assert change["subject"] == "description"
        assert {"cue": "url_or_path", "matched_text": MATCHED} in change["cues"]


def test_a_second_rewording_is_judged_against_the_approved_text(tmp_path: Path) -> None:
    """T3, its last part: the cue of the first change is not approved by having been seen."""
    with approved(tmp_path) as (door, events):
        pin(three_digest_pin(served()))
        for description in (f"See {MATCHED}.", f"See {MATCHED}. Thanks.", "One item is read."):
            serve(door, description=description)

        assert [(e.change or {})["class"] for e in events] == ["description_cue"] * 2 + ["description_plain"]


@pytest.mark.parametrize("mode", [DigestEnforcement.WARN, DigestEnforcement.AUDIT])
@pytest.mark.parametrize("name", CHANGES)
def test_a_mode_that_serves_the_change_records_it_as_served(tmp_path: Path, name: str, mode: DigestEnforcement) -> None:
    with approved(tmp_path) as (door, events):
        pin(three_digest_pin(served()))
        get_tool_projection_registry().set_digest_enforcement(SERVER, mode)
        serve(door, **CHANGES[name][0])

        assert call(door)[0] is None
        assert [(e.refused, e.enforcement) for e in events] == [(False, mode.value)] * 2
        assert [(e.change or {})["class"] for e in events] == [CHANGES[name][1]] * 2


@pytest.mark.parametrize(
    ("digest", "reason"),
    [
        (None, "legacy_pin"),
        (ToolDigest(tool_name=READ, sha256=UNREADABLE_PIN_SHA256), "unreadable_pin"),
    ],
)
def test_a_pin_that_cannot_be_classified_says_so(tmp_path: Path, digest: ToolDigest | None, reason: str) -> None:
    """T6, second half: a single digest has no class, and the event carries both digests."""
    with approved(tmp_path) as (door, events):
        pinned = digest or single_digest_pin(served())
        pin(pinned)
        serve(door, description="Reads a single item.")

        assert call(door)[0] == "ToolDigestMismatchError"
        assert [e.change for e in events] == [{"class": None, "reason": reason}] * len(events)
        assert (events[-1].expected_digest, events[-1].observed_digest) == (
            pinned.sha256,
            single_digest_pin(served()).sha256,
        )


@pytest.mark.parametrize("make", [three_digest_pin, single_digest_pin])
def test_a_tool_served_from_another_upstream_is_upstream(tmp_path: Path, make: Any) -> None:
    """T18, the call and the re-check: the definition is the pinned one, so only the binding differs."""
    from dataclasses import replace

    with approved(tmp_path) as (door, events):
        identity = get_context().repository.get(SERVER).upstream_identity()
        pin(replace(make(served()), upstream=identity))
        recheck()
        assert call(door)[0] is None and events == []

        pin(replace(make(served()), upstream="remote:http://elsewhere.example"))
        recheck(passes=2)
        assert call(door)[0] == "ToolDigestMismatchError"

        assert len(events) == 2, "the re-check reports it once, and the call once"
        assert {(e.change or {})["class"] for e in events} == {"upstream"}
        assert {(e.expected_upstream, e.observed_upstream) for e in events} == {
            ("remote:http://elsewhere.example", identity)
        }


def test_a_ledger_that_cannot_be_read_gives_the_stricter_class(tmp_path: Path, monkeypatch: Any) -> None:
    with approved(tmp_path) as (door, events):
        pin(three_digest_pin(served()))

        def broken(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError("the store is gone")

        monkeypatch.setattr(get_context().event_bus.event_store, "read_stream", broken)
        serve(door, description="Reads a single item.")

        assert call(door)[0] == "ToolDigestMismatchError"
        assert {((e.change or {})["class"], (e.change or {})["reason"]) for e in events} == {
            ("description_cue", "approved_text_unavailable")
        }
