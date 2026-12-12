"""A tool definition that cannot be hashed or validated is withheld alone (#2398, #2399).

One upstream tool carries a definition the gateway cannot serve: a description
holding a lone surrogate, which has no UTF-8 encoding and so no digest; a
description that is not a string, which is not an MCP ``Tool``; or a lone
surrogate in a field the digest does not cover, such as ``title``, which no
response can encode. Before the fix the first stopped the projection refresh
of the whole server (every other tool kept the definition of the last good
refresh), and the other two failed ``tools/list`` for every caller.

Now that one tool is withheld from every listing and its calls are refused,
pinned or not; every other tool of the server is projected and compared
against the definition served now, so a pinned tool whose description changed
in the same refresh is withheld as drifted.

Served the way ``serve --http`` serves it, over one real upstream behind a real
``McpServer``. The refresh is the aggregate's own re-listing.

Naming: neutral placeholders only (store, read_item, write_item, delete_item).
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from mcp_hangar.application.read_models.tool_projection import ToolProjectionRegistry, get_tool_projection_registry
from mcp_hangar.server.context import get_context

from ._front_door_harness import METHOD_NOT_FOUND, SERVER, TENANT_A, FrontDoor, front_door, jsonrpc

BAD = "read_item"
PINNED = "write_item"
PLAIN = "delete_item"
TOOLS = (BAD, PINNED, PLAIN)

#: Each definition the gateway cannot serve, as the field the upstream sends.
UNSERVABLE = {
    "lone_surrogate": {"description": "Read the item \ud800."},
    "non_string_description": {"description": 42},
    "surrogate_title": {"title": "Read \ud800"},
}


def _digest(tool: str) -> Any:
    (projection,) = [p for p in get_tool_projection_registry().list_for_server(SERVER) if p.tool == tool]
    return projection.digest


def _pin_as_served(tool: str) -> None:
    """Pin *tool* for all tenants to what the upstream serves now, the way a reload adopts a pin."""
    staged = ToolProjectionRegistry()
    staged.set_config_pin(SERVER, tool, None, _digest(tool))
    staged.set_flat(SERVER, frozenset(TOOLS))
    get_tool_projection_registry().adopt_config_overlays(staged, replace=True)


def test_a_lone_surrogate_in_a_name_is_withheld_and_every_listing_stays_up() -> None:
    """The name is hashed too: before the fix it stopped the refresh as a description does."""
    from mcp_hangar.application.queries import GetMcpServerQuery
    from mcp_hangar.application.queries.handlers import GetMcpServerHandler

    odd = "read_\ud800"
    with front_door(TOOLS, topology="egress") as door:
        ctx = get_context()
        ctx.query_bus.unregister(GetMcpServerQuery)
        ctx.query_bus.register(GetMcpServerQuery, GetMcpServerHandler(ctx.repository))
        door.upstream.tools = (odd, PINNED, PLAIN)
        door.upstream.descriptions = {PLAIN: "Delete the item, reworded."}
        assert get_context().repository.get(SERVER).recheck_catalogue()

        assert sorted(p.tool for p in get_tool_projection_registry().list_for_server(SERVER)) == [PLAIN, PINNED]
        listing = _structured(door.call(TENANT_A, "hangar_tools", {"mcp_server": SERVER}))
        assert sorted(tool["name"] for tool in listing["tools"]) == sorted((PINNED, PLAIN))
        details = _structured(door.call(TENANT_A, "hangar_details", {"mcp_server": SERVER}))
        assert details["withheld_tools"] == [{"name": "read_\\ud800", "reason": "invalid_definition"}]


def test_a_pinned_tool_is_withheld_for_a_malformed_field_its_pin_does_not_serve() -> None:
    """The whole definition is checked, as ADR-033 words it, not only the fields a pin serves."""
    with front_door(TOOLS) as door:
        _pin_as_served(PINNED)
        door.upstream.extras = {PINNED: {"icons": "not a list"}}
        assert get_context().repository.get(SERVER).recheck_catalogue()

        assert door.names(TENANT_A) == sorted((BAD, PLAIN))


def _refresh(door: FrontDoor, bad: dict[str, Any]) -> None:
    """One refresh in which BAD turns unservable, PINNED drifts and PLAIN changes harmlessly."""
    door.upstream.descriptions = {PINNED: "Write the item, now differently.", PLAIN: "Delete the item, reworded."}
    door.upstream.extras = {BAD: bad}
    assert get_context().repository.get(SERVER).recheck_catalogue()


def _structured(response: Any) -> dict[str, Any]:
    payload = jsonrpc(response)
    assert "result" in payload, payload
    result = payload["result"]
    if "structuredContent" in result:
        return dict(result["structuredContent"])
    return dict(json.loads(result["content"][0]["text"]))


def _hangar_call(door: FrontDoor, tool: str, server: str = SERVER) -> dict[str, Any]:
    calls = [{"mcp_server": server, "tool": tool, "arguments": {"x": "1"}}]
    (result,) = _structured(door.call(TENANT_A, "hangar_call", {"calls": calls}))["results"]
    return dict(result)


@pytest.mark.parametrize("bad", UNSERVABLE.values(), ids=UNSERVABLE.keys())
def test_the_refresh_completes_for_every_other_tool(bad: dict[str, Any]) -> None:
    with front_door(TOOLS) as door:
        door.upstream.descriptions = {PINNED: "Write the item.", PLAIN: "Delete the item."}
        assert get_context().repository.get(SERVER).recheck_catalogue()
        _pin_as_served(PINNED)
        assert door.names(TENANT_A) == sorted(TOOLS)

        _refresh(door, bad)

        listed = {tool["name"]: tool for tool in door.tools(TENANT_A)}
        assert sorted(listed) == [PLAIN], listed
        assert listed[PLAIN]["description"] == "Delete the item, reworded."


@pytest.mark.parametrize("bad", UNSERVABLE.values(), ids=UNSERVABLE.keys())
def test_both_eras_list_the_others_and_a_call_of_the_bad_tool_is_refused(bad: dict[str, Any]) -> None:
    with front_door(TOOLS) as door:
        _refresh(door, bad)

        for era in ("2026-07-28", "2025-06-18"):
            assert door.names(TENANT_A, era=era) == sorted((PINNED, PLAIN))
        # Answered like a name that exists nowhere, as a drifted tool is (#1776).
        withheld, nowhere = door.error(TENANT_A, BAD), door.error(TENANT_A, "no_such_item")
        assert withheld["code"] == nowhere["code"] == METHOD_NOT_FOUND
        assert withheld["message"] == nowhere["message"].replace("no_such_item", BAD)
        door.result(TENANT_A, PLAIN)
        assert door.upstream.called == [PLAIN]


@pytest.mark.parametrize("bad", UNSERVABLE.values(), ids=UNSERVABLE.keys())
def test_hangar_call_refuses_the_bad_tool_and_serves_the_rest(bad: dict[str, Any]) -> None:
    with front_door(TOOLS, topology="egress") as door:
        _refresh(door, bad)

        refused = _hangar_call(door, BAD)
        assert (refused["success"], refused["error_type"]) == (False, "ToolDefinitionInvalidError"), refused
        assert refused["error"].endswith(
            f"Tool '{BAD}' is withheld: its definition from the upstream could not be validated"
        )
        assert door.upstream.called == []
        assert _hangar_call(door, PLAIN)["success"] is True
        assert door.upstream.called == [PLAIN]


@pytest.mark.parametrize("bad", UNSERVABLE.values(), ids=UNSERVABLE.keys())
def test_a_cold_server_refuses_the_bad_tool_on_its_first_call(bad: dict[str, Any]) -> None:
    """The first call starts the server; the verdict is taken from the catalogue that start lists."""
    with front_door(TOOLS, topology="egress", also=("spare",)) as door:
        door.upstream.extras = {BAD: bad}

        refused = _hangar_call(door, BAD, server="spare")

        assert (refused["success"], refused["error_type"]) == (False, "ToolDefinitionInvalidError"), refused
        assert door.upstream.called == []


@pytest.mark.parametrize("bad", UNSERVABLE.values(), ids=UNSERVABLE.keys())
def test_hangar_tools_and_hangar_details_stay_up_without_it(bad: dict[str, Any]) -> None:
    from mcp_hangar.application.queries import GetMcpServerQuery
    from mcp_hangar.application.queries.handlers import GetMcpServerHandler

    with front_door(TOOLS, topology="egress") as door:
        ctx = get_context()
        # The query bus outlives one gateway: replace a handler bound to an earlier one.
        ctx.query_bus.unregister(GetMcpServerQuery)
        ctx.query_bus.register(GetMcpServerQuery, GetMcpServerHandler(ctx.repository))
        _refresh(door, bad)

        listing = _structured(door.call(TENANT_A, "hangar_tools", {"mcp_server": SERVER}))
        assert "tools" in listing, listing
        assert sorted(tool["name"] for tool in listing["tools"]) == sorted((PINNED, PLAIN))

        details = _structured(door.call(TENANT_A, "hangar_details", {"mcp_server": SERVER}))
        assert sorted(tool["name"] for tool in details["tools"]) == sorted((PINNED, PLAIN)), details
        assert details["withheld_tools"] == [{"name": BAD, "reason": "invalid_definition"}]


@pytest.mark.parametrize("bad", UNSERVABLE.values(), ids=UNSERVABLE.keys())
def test_the_withheld_tool_is_logged_once_with_its_server_and_name(
    bad: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with front_door(TOOLS) as door:
        with caplog.at_level(logging.WARNING, logger="mcp_hangar.application.read_models.tool_projection"):
            _refresh(door, bad)
            get_context().repository.get(SERVER).recheck_catalogue()  # unchanged: not logged again

        withheld = [record for record in caplog.records if record.getMessage().startswith("tool_definition_withheld")]
        assert [(r.mcp_server_id, r.tool, r.levelname) for r in withheld] == [(SERVER, BAD, "WARNING")]  # type: ignore[attr-defined]
        assert "Read the item" not in withheld[0].getMessage()
