"""The projection registry judges each tool definition on its own (#2398, #2399).

A definition is served when it encodes as UTF-8 JSON, validates as an MCP
``Tool`` and has a digest. One that does not is kept out of the projection and
recorded with the error type that said so; every other tool of the server is
projected as discovered. The REST view names such a tool as withheld, with no
definition text and no digest.

Naming: neutral placeholders only.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from mcp_hangar.application.read_models import tool_projection as tp
from mcp_hangar.domain.model.tool_catalog import ToolSchema
from mcp_hangar.server.api.mcp_servers import tool_with_digest

SERVER = "store"
SCHEMA = {"type": "object"}


def _tool(name: str, **fields: Any) -> ToolSchema:
    description = fields.pop("description", "An item.")
    return ToolSchema(name=name, description=description, input_schema=fields.pop("input_schema", SCHEMA), **fields)


@pytest.fixture
def registry() -> Iterator[tp.ToolProjectionRegistry]:
    tp.reset_tool_projection_registry()
    yield tp.get_tool_projection_registry()
    tp.reset_tool_projection_registry()


@pytest.mark.parametrize(
    ("fields", "error_type"),
    [
        ({"description": "An item \ud800."}, "UnicodeEncodeError"),
        ({"title": "Item \ud800"}, "UnicodeEncodeError"),
        ({"description": 42}, "ValidationError"),
        ({"icons": "not a list"}, "ValidationError"),
        ({"input_schema": {"type": "object", "maximum": float("nan")}}, "ValueError"),
    ],
    ids=["surrogate-description", "surrogate-title", "number-description", "malformed-icons", "unhashable-nan"],
)
def test_a_definition_that_cannot_be_served_is_not_projected(registry, fields, error_type) -> None:
    registry.build_from_tools(SERVER, [_tool("read_item", **fields), _tool("write_item")])

    assert [p.tool for p in registry.list_for_server(SERVER)] == ["write_item"]
    assert registry.invalid_definition(SERVER, "read_item") == error_type
    assert registry.invalid_definition(SERVER, "write_item") is None


def test_a_valid_definition_has_no_fault() -> None:
    assert tp.definition_fault(_tool("read_item", title="Item", annotations={"readOnlyHint": True}).to_dict()) is None


def test_nan_outside_the_digest_is_served_as_the_sdk_serves_it() -> None:
    """The SDK writes NaN in ``_meta`` as null: nothing fails, so nothing is withheld."""
    assert tp.definition_fault(_tool("read_item", meta={"weight": float("nan")}).to_dict()) is None


def test_a_listing_judges_a_tool_the_registry_does_not_hold(registry) -> None:
    """A catalogue the projection has not caught up with, or one listed under another id, does not raise."""
    fields = registry.digest_fields(_tool("read_\ud800", description=42).to_dict(), named=SERVER)

    assert fields == {"name": "read_\\ud800", "withheld": tp.WITHHELD_INVALID_DEFINITION}


def test_a_later_refresh_with_a_valid_definition_projects_it_again(registry) -> None:
    registry.build_from_tools(SERVER, [_tool("read_item", description=42)])
    registry.build_from_tools(SERVER, [_tool("read_item")])

    assert [p.tool for p in registry.list_for_server(SERVER)] == ["read_item"]
    assert registry.invalid_definition(SERVER, "read_item") is None


def test_a_removed_server_forgets_its_verdicts(registry) -> None:
    registry.build_from_tools(SERVER, [_tool("read_item", description=42), _tool("write_item")])
    registry.forget_server(SERVER)

    assert registry.invalid_definition(SERVER, "read_item") is None


def test_rest_names_it_withheld_without_its_text_or_a_digest(registry) -> None:
    bad = _tool("read_item", description="An item \ud800.")
    registry.build_from_tools(SERVER, [bad])

    with patch("mcp_hangar.server.tools.batch.executor.owners_by_member", return_value={}):
        entry = tool_with_digest(bad.to_dict(), SERVER)

    assert entry == {"name": "read_item", "withheld": tp.WITHHELD_INVALID_DEFINITION}


def test_a_lone_surrogate_in_the_name_is_withheld_and_shown_escaped(registry, caplog) -> None:
    bad = _tool("read_\ud800")
    with caplog.at_level("WARNING", logger=tp.__name__):
        registry.build_from_tools(SERVER, [bad, _tool("write_item")])

    assert [p.tool for p in registry.list_for_server(SERVER)] == ["write_item"]
    with patch("mcp_hangar.server.tools.batch.executor.owners_by_member", return_value={}):
        entry = tool_with_digest(bad.to_dict(), SERVER)
    assert entry == {"name": "read_\\ud800", "withheld": tp.WITHHELD_INVALID_DEFINITION}
    [record] = caplog.records
    assert record.tool == "read_\\ud800"  # type: ignore[attr-defined]
    record.getMessage().encode("utf-8")
