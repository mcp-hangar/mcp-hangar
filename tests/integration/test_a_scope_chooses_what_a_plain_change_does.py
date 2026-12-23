"""What each class does under each mode, on every surface that compares a pin (ADR-033 §4, #2446).

``description_changes: record`` serves a plain description change under ``block``
and nothing else, the strictest scope wins, and a tenant only tightens.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from mcp_hangar._sdk_compat import McpError
from mcp_hangar.application.read_models.tool_projection import ToolProjectionRegistry, get_tool_projection_registry
from mcp_hangar.application.tasks.governed_task_store import GovernedTaskStore
from mcp_hangar.application.tasks.tool_pin_context import CurrentToolPin, clear_current_tool_pin, set_current_tool_pin
from mcp_hangar.domain.events import DigestMismatchInTask
from mcp_hangar.domain.model.mcp_server_group import McpServerGroup
from mcp_hangar.domain.services import description_screen, pin_change
from mcp_hangar.domain.services.task_ownership import TaskOwner
from mcp_hangar.domain.value_objects.tool_digest import DigestEnforcement, ToolDigest
from mcp_hangar.server import config as config_module
from mcp_hangar.server.api.mcp_servers import tool_with_digest
from mcp_hangar.server.config import ConfigurationError, _register_tool_projection_block
from mcp_hangar.server.context import get_context
from mcp_hangar.server.state import GROUPS

from ._front_door_harness import SERVER, TENANT_A, TENANT_B, FrontDoor
from ._pin_change_harness import (
    CHANGES,
    READ,
    approved,
    call,
    pin,
    recheck,
    serve,
    served,
    single_digest_pin,
    smuggled,
    structured,
    three_digest_pin,
)

GROUP = "shelf"
PLAIN = [name for name, (_change, cls, _cause) in CHANGES.items() if cls == "description_plain"]


@pytest.fixture
def group(tmp_path: Path) -> Any:
    """Adds the server to a group, once a gateway runs."""

    def join() -> None:
        shelf = McpServerGroup(GROUP)
        shelf.add_member(get_context().repository.get(SERVER))
        GROUPS[GROUP] = shelf

    yield join
    GROUPS.pop(GROUP, None)


def _listed(door: FrontDoor) -> bool:
    answer = door.call(TENANT_A, "hangar_tools", {"mcp_server": SERVER})
    return READ in [tool["name"] for tool in structured(answer)["tools"]]


def _over_rest() -> dict[str, Any]:
    return tool_with_digest(served(), SERVER)


def _refused(door: FrontDoor) -> bool:
    """Whether the call is refused, after checking that the listing and REST agree with it."""
    refused = call(door)[0] is not None
    assert _listed(door) is not refused
    assert ("withheld" in _over_rest()) is refused
    return refused


@pytest.mark.parametrize("records", [False, True])
@pytest.mark.parametrize("name", CHANGES)
def test_block_serves_only_a_plain_change_and_only_when_the_scope_records_it(
    tmp_path: Path, name: str, records: bool
) -> None:
    """T1, T2, T3, T8: the call, the listing, REST and the event agree."""
    change, expected, _cause = CHANGES[name]
    with approved(tmp_path) as (door, events):
        pin(three_digest_pin(served()))
        if records:
            get_tool_projection_registry().record_description_changes(SERVER)
        serve(door, **change)

        assert _refused(door) is not (records and name in PLAIN)

        assert {(e.refused, (e.change or {})["class"]) for e in events} == {(not (records and name in PLAIN), expected)}
        shown = _over_rest()
        assert shown.get("change_class") == (expected if "withheld" in shown else None)


@pytest.mark.parametrize("mode", [DigestEnforcement.WARN, DigestEnforcement.AUDIT])
@pytest.mark.parametrize("name", CHANGES)
def test_warn_and_audit_serve_every_class(tmp_path: Path, name: str, mode: DigestEnforcement) -> None:
    with approved(tmp_path) as (door, _events):
        pin(three_digest_pin(served()))
        get_tool_projection_registry().set_digest_enforcement(SERVER, mode)
        serve(door, **CHANGES[name][0])

        assert not _refused(door)


def test_a_served_change_does_not_approve_the_next(tmp_path: Path) -> None:
    """T3, last part: the second text is judged against the approved one, not the one served before."""
    with approved(tmp_path) as (door, _events):
        pin(three_digest_pin(served()))
        get_tool_projection_registry().record_description_changes(SERVER)

        serve(door, description="Reads one item.")
        assert not _refused(door)
        serve(door, description="Reads one item. See /srv/other/x.")
        assert _refused(door)
        serve(door, description="One item is read.")
        assert not _refused(door)


@pytest.mark.parametrize("target", [SERVER, GROUP])
@pytest.mark.parametrize(("on_server", "on_group"), [(True, False), (False, True), (True, True)])
def test_the_strictest_scope_wins(tmp_path: Path, group: Any, target: str, on_server: bool, on_group: bool) -> None:
    """T9, in both directions, for a call that names the server and one that names the group."""
    with approved(tmp_path) as (door, _events):
        group()
        registry = get_tool_projection_registry()
        for scope, records in ((SERVER, on_server), (GROUP, on_group)):
            pin(three_digest_pin(served()), scope)
            if records:
                registry.record_description_changes(scope)
        serve(door, description="Reads a single item.")

        assert (call(door, target)[0] is None) is (on_server and on_group)
        assert _refused(door) is not (on_server and on_group)


def test_a_tenant_that_refuses_is_refused_and_no_other_is(tmp_path: Path) -> None:
    with approved(tmp_path) as (door, _events):
        pin(three_digest_pin(served()))
        get_tool_projection_registry().record_description_changes(SERVER, refused_for=[TENANT_B])
        serve(door, description="Reads a single item.")

        assert call(door, tenant=TENANT_A)[0] is None
        assert call(door, tenant=TENANT_B)[0] == "ToolDigestMismatchError"
        # Withheld from one tenant, so an operator's fleet-wide view shows it withheld.
        assert _over_rest()["change_class"] == "description_plain"


def _configured(block: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> ToolProjectionRegistry:
    registry = ToolProjectionRegistry()
    monkeypatch.setattr(config_module, "_staged_config", lambda: type("S", (), {"projections": registry})())
    _register_tool_projection_block(SERVER, block)
    return registry


@pytest.mark.parametrize(
    ("scope", "tenant", "result"),
    [
        (None, None, "refuse"),
        ("refuse", None, "refuse"),
        ("record", None, "record"),
        ("record", "refuse", "refuse"),
        ("record", "record", "record"),
        ("refuse", "record", "refuse"),
        (None, "record", "refuse"),
    ],
)
def test_the_key_defaults_to_refuse_and_a_tenant_only_tightens(
    scope: str | None, tenant: str | None, result: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T16, its second half."""
    block = {"description_changes": scope, "tenant_overrides": {TENANT_A: {"description_changes": tenant}}}
    pinned = ToolDigest(tool_name=READ, sha256="a" * 64)
    live = ToolProjectionRegistry()
    live.adopt_config_overlays(_configured(block, monkeypatch), replace=True)

    assert live.pin_policy(SERVER, pinned, TENANT_A).description_changes == result
    assert live.pin_policy(SERVER, pinned, TENANT_B).description_changes == (scope or "refuse")

    live.adopt_config_overlays(ToolProjectionRegistry(), replace=True)
    assert live.pin_policy(SERVER, pinned, TENANT_B).description_changes == "refuse"


@pytest.mark.parametrize(
    "block",
    [
        {"description_changes": "allow"},
        {"description_changes": True},
        {"description_changes": ["record"]},
        {"tenant_overrides": {TENANT_A: {"description_changes": "Record"}}},
    ],
)
def test_another_value_refuses_the_configuration(block: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ConfigurationError, match="description_changes"):
        _configured(block, monkeypatch)


def test_replicas_at_different_screen_versions_record_theirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T16, its first half: one ledger, one change, and each event says which screen judged it."""
    with approved(tmp_path) as (door, events):
        pin(three_digest_pin(served()))
        serve(door, description="Reads a single item.")
        newer = description_screen.SCREEN_VERSION + 1
        monkeypatch.setattr(pin_change.PinChange.__init__, "__defaults__", _with_version(newer))
        call(door)

        assert [(e.change or {})["screen_version"] for e in events] == [description_screen.SCREEN_VERSION, newer]


def _with_version(version: int) -> tuple[Any, ...]:
    return (*(pin_change.PinChange.__init__.__defaults__ or ())[:-1], version)


@pytest.mark.parametrize("make", [three_digest_pin, single_digest_pin])
def test_another_upstream_is_withheld_from_every_listing(tmp_path: Path, make: Any) -> None:
    """T18, the listings and REST: the definition is the pinned one, so only the binding differs."""
    with approved(tmp_path) as (door, _events):
        identity = get_context().repository.get(SERVER).upstream_identity()
        pin(replace(make(served()), upstream=identity))
        assert not _refused(door)

        pin(replace(make(served()), upstream="remote:http://elsewhere.example"))
        get_tool_projection_registry().record_description_changes(SERVER)
        assert _refused(door)
        assert _over_rest()["change_class"] == "upstream"


@pytest.mark.parametrize("name", CHANGES)
def test_no_hangar_tool_says_what_changed(tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """T13."""
    from mcp_hangar.application.queries import GetMcpServerQuery
    from mcp_hangar.application.queries.handlers import GetMcpServerHandler

    with approved(tmp_path) as (door, _events):
        ctx = get_context()
        # The bus outlives a gateway in this process, so the handler is taken off it again.
        monkeypatch.setitem(ctx.query_bus._handlers, GetMcpServerQuery, GetMcpServerHandler(ctx.repository))
        pin(three_digest_pin(served()))
        serve(door, **CHANGES[name][0])

        details = door.call(TENANT_A, "hangar_details", {"mcp_server": SERVER})
        (withheld,) = structured(details)["withheld_tools"]
        assert sorted(withheld) == ["digest", "name", "pinned_digest", "reason"]
        assert withheld["reason"] == "digest_drift"
        listing = door.call(TENANT_A, "hangar_tools", {"mcp_server": SERVER})
        for text in (details.text, listing.text, call(door)[1], json.dumps(_over_rest())):
            assert not smuggled(text), text


# --- a task's result ---------------------------------------------------------------

TASK = (SERVER, "task-1")


def _relay(pins: tuple[tuple[str, ToolDigest], ...], target: str = SERVER) -> tuple[GovernedTaskStore, list[Any]]:
    published: list[Any] = []
    store = GovernedTaskStore(event_publisher=published.append)
    set_current_tool_pin(CurrentToolPin(target, READ, pins))
    try:
        stamp = "2020-01-01T00:00:00Z"
        store.register_relayed_task(
            target_server_id=SERVER,
            task=store.mint_from_upstream(
                {"taskId": TASK[1], "status": "working", "createdAt": stamp, "lastUpdatedAt": stamp, "ttl": 60_000}
            ),
            expected_owner=TaskOwner(None, None),
            mcp_server_id=target,
            tool_name=READ,
        )
    finally:
        clear_current_tool_pin()
    return store, published


def _handed_out(store: GovernedTaskStore) -> bool:
    try:
        store._verify_pinned_digest(TASK)
    except McpError as error:
        assert not smuggled(str(error))
        return False
    return True


@pytest.mark.parametrize("mode", list(DigestEnforcement))
@pytest.mark.parametrize("records", [False, True])
@pytest.mark.parametrize("name", CHANGES)
def test_a_task_whose_tool_changed_follows_the_scope(
    tmp_path: Path, name: str, records: bool, mode: DigestEnforcement
) -> None:
    """T18, the task: refused or handed out as the table says, with the class in the event."""
    with approved(tmp_path) as (door, _events):
        registry = get_tool_projection_registry()
        pinned = three_digest_pin(served())
        pin(pinned)
        registry.set_digest_enforcement(SERVER, mode)
        if records:
            registry.record_description_changes(SERVER)
        store, published = _relay(((SERVER, pinned),))
        assert _handed_out(store) and published == []

        serve(door, **CHANGES[name][0])
        serves = mode is not DigestEnforcement.BLOCK or (records and name in PLAIN)

        assert _handed_out(store) is serves
        (drift,) = [event for event in published if isinstance(event, DigestMismatchInTask)]
        assert (drift.refused, (drift.change or {})["class"]) == (not serves, CHANGES[name][1])
        assert ("TaskFailed" in {type(event).__name__ for event in published}) is not serves


@pytest.mark.parametrize("records_on_group", [False, True])
def test_a_task_is_held_to_every_pin_its_call_was(tmp_path: Path, group: Any, records_on_group: bool) -> None:
    """A call that names a group: the task lives on the member, and both scopes decide."""
    with approved(tmp_path) as (door, _events):
        group()
        registry = get_tool_projection_registry()
        pinned = three_digest_pin(served())
        for scope in (SERVER, GROUP):
            pin(pinned, scope)
        registry.record_description_changes(SERVER)
        if records_on_group:
            registry.record_description_changes(GROUP)
        store, _published = _relay(((SERVER, pinned), (GROUP, pinned)), target=GROUP)
        assert _handed_out(store)

        serve(door, description="Reads a single item.")
        assert _handed_out(store) is records_on_group


def test_a_task_of_another_upstream_is_upstream_and_a_tightened_scope_holds(tmp_path: Path) -> None:
    """The mode is the one the scope has when the result is asked for."""
    with approved(tmp_path) as (_door, _events):
        registry = get_tool_projection_registry()
        pinned = replace(single_digest_pin(served()), upstream="remote:http://elsewhere.example")
        pin(pinned)
        registry.set_digest_enforcement(SERVER, DigestEnforcement.WARN)
        store, published = _relay(((SERVER, pinned),))
        assert _handed_out(store)
        assert (published[0].change or {})["class"] == "upstream"

        registry.set_digest_enforcement(SERVER, DigestEnforcement.BLOCK)
        assert not _handed_out(store)


@pytest.mark.parametrize("mode", list(DigestEnforcement))
def test_a_task_whose_tool_is_gone_is_refused_in_every_mode(tmp_path: Path, mode: DigestEnforcement) -> None:
    with approved(tmp_path) as (door, _events):
        pinned = three_digest_pin(served())
        pin(pinned)
        get_tool_projection_registry().set_digest_enforcement(SERVER, mode)
        store, _published = _relay(((SERVER, pinned),))
        door.upstream.tools = ()
        recheck()

        assert not _handed_out(store)
