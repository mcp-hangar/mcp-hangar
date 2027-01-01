"""A definition that cannot be served refuses the call on the process that would run it (#2529).

ADR-033 refuses such a tool in every mode, pinned or not. The gates read that
from the tool list Hangar holds, and the server can start after them: here it
does so just before the call is dispatched, which no gate can see. The served app
over real streamable HTTP, one real upstream behind a real ``McpServer``.

Naming: neutral placeholders only.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from mcp_hangar.application.commands import InvokeToolCommand
from mcp_hangar.application.read_models.tool_projection import get_tool_projection_registry
from mcp_hangar.domain.contracts.event_bus import HandlerKind
from mcp_hangar.domain.events import ToolCallRefused, ToolInvocationRequested
from mcp_hangar.domain.model import McpServerGroup, tool_catalog
from mcp_hangar.domain.value_objects import DigestEnforcement
from mcp_hangar.retry import BackoffStrategy, RetryPolicy
from mcp_hangar.server.context import get_context
from mcp_hangar.server.state import GROUPS
from mcp_hangar.server.tools.batch import executor

from ._front_door_harness import SERVER, TENANT_A, FrontDoor, front_door
from ._pin_change_harness import structured

READ, SPARE, GROUP = "read_item", "spare", "pool"

#: Each definition the gateway cannot serve, as the field the upstream sends.
INVALID = {
    "lone_surrogate": {"description": "Read the item \ud800."},
    "non_string_description": {"description": 42},
    "surrogate_title": {"title": "Read \ud800"},
}
BROKEN = INVALID["lone_surrogate"]


class Gateway:
    def __init__(self, door: FrontDoor) -> None:
        self.door = door
        self.events: list[Any] = []
        for kind in (ToolCallRefused, ToolInvocationRequested):
            get_context().runtime.event_bus.subscribe(kind, self.events.append, kind=HandlerKind.EFFECT)

    def pin(self, mode: DigestEnforcement) -> None:
        registry = get_tool_projection_registry()
        (served,) = [p for p in registry.list_for_server(SERVER) if p.tool == READ]
        registry.set_config_pin(SERVER, READ, None, served.digest)
        registry.set_digest_enforcement(SERVER, mode)

    def restart(self, **change: Any) -> None:
        """The server stops, and the process that starts next serves READ with *change*."""
        get_context().repository.get(SERVER).shutdown()
        self.door.upstream.extras = {READ: change}

    def call(self, server: str = SERVER) -> dict[str, Any]:
        calls = [{"mcp_server": server, "tool": READ, "arguments": {"x": "1"}}]
        (result,) = structured(self.door.call(TENANT_A, "hangar_call", {"calls": calls}))["results"]
        return dict(result)

    def seen(self, kind: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, kind)]


@contextmanager
def _gateway(topology: str = "egress") -> Iterator[Gateway]:
    with front_door((READ,), topology=topology, also=(SPARE,)) as door:
        yield Gateway(door)


def _before_dispatch(monkeypatch: pytest.MonkeyPatch, act: Callable[[], None]) -> None:
    """Run *act* once, after every gate let the call through and before the server is asked."""
    bus = get_context().command_bus
    send, acted = bus.send, []

    def sending(command: Any) -> Any:
        if isinstance(command, InvokeToolCommand) and not acted:
            acted.append(True)
            act()
        return send(command)

    monkeypatch.setattr(bus, "send", sending)


@pytest.mark.parametrize("change", INVALID.values(), ids=INVALID.keys())
def test_a_tool_without_a_pin_is_not_called(monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]) -> None:
    with _gateway() as gateway:
        assert gateway.call()["success"]
        _before_dispatch(monkeypatch, lambda: gateway.restart(**change))

        assert gateway.call()["error_type"] == "ToolDefinitionInvalidError"
        assert gateway.door.upstream.called == [READ]  # the call before the restart
        assert len(gateway.seen(ToolInvocationRequested)) == 1


@pytest.mark.parametrize("mode", list(DigestEnforcement))
def test_a_pinned_tool_is_refused_for_it_in_every_mode(
    monkeypatch: pytest.MonkeyPatch, mode: DigestEnforcement
) -> None:
    with _gateway() as gateway:
        gateway.pin(mode)
        _before_dispatch(monkeypatch, lambda: gateway.restart(**BROKEN))

        assert gateway.call()["error_type"] == "ToolDefinitionInvalidError"
        assert gateway.door.upstream.called == []


def test_the_refusal_is_the_one_a_gate_gives(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same words, code and record as when the gate starts the server and finds it."""

    def told(server: str) -> tuple[Any, ...]:
        result = gateway.call(server)
        event = gateway.seen(ToolCallRefused)[-1]
        kept = {key: value for key, value in result.items() if key not in ("call_id", "elapsed_ms")}
        return str(kept).replace(server, "SERVER"), event.tool_name, event.gate, event.gate_reason

    with _gateway() as gateway:
        gateway.door.upstream.extras = {READ: BROKEN}
        by_the_gate = told(SPARE)
        gateway.door.upstream.extras = {}
        _before_dispatch(monkeypatch, lambda: gateway.restart(**BROKEN))
        at_dispatch = told(SERVER)

        assert at_dispatch == by_the_gate
        assert at_dispatch[1:] == (READ, "deferred_definition", "definition_invalid")
        assert len(gateway.seen(ToolCallRefused)) == 2


def test_the_front_doors_own_tool_call_gets_the_gates_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(*, at_dispatch: bool) -> str:
        with _gateway("front_door") as gateway:
            if at_dispatch:
                _before_dispatch(monkeypatch, lambda: gateway.restart(**BROKEN))
            else:
                gateway.restart(**BROKEN)
            text = gateway.door.call(TENANT_A, READ).text
            assert gateway.door.upstream.called == []
            return text

    assert answer(at_dispatch=True) == answer(at_dispatch=False)


def test_a_group_member_is_not_blamed_for_it(monkeypatch: pytest.MonkeyPatch) -> None:
    with _gateway() as gateway:
        group = McpServerGroup(GROUP)
        group.add_member(get_context().repository.get(SERVER))
        monkeypatch.setitem(GROUPS, GROUP, group)
        _before_dispatch(monkeypatch, lambda: gateway.restart(**BROKEN))

        assert gateway.call(GROUP)["error_type"] == "ToolDefinitionInvalidError"
        assert gateway.door.upstream.called == []
        assert [member.in_rotation for member in group.members] == [True]


def test_it_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    policy = RetryPolicy(max_attempts=3, backoff=BackoffStrategy.CONSTANT, initial_delay=0.0, retry_on=["Error"])
    monkeypatch.setattr(executor, "_retry_policy_for", lambda _call: policy)
    with _gateway() as gateway:
        _before_dispatch(monkeypatch, lambda: gateway.restart(**BROKEN))

        result = gateway.call()

        assert result["error_type"] == "ToolDefinitionInvalidError"
        assert "retry_metadata" not in result
        assert gateway.door.upstream.called == []


@pytest.mark.parametrize("change", [{}, {"description": "Read one item, and one more."}])
def test_a_valid_tool_without_a_pin_still_runs(monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]) -> None:
    with _gateway() as gateway:
        _before_dispatch(monkeypatch, lambda: gateway.restart(**change))

        assert gateway.call()["success"]
        assert gateway.door.upstream.called == [READ]
        assert len(gateway.seen(ToolInvocationRequested)) == 1


def test_a_definition_is_validated_once_for_each_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not once for each call: an ordinary call reads the verdict the listing already took."""
    validated: list[str] = []
    fault = tool_catalog.definition_fault
    monkeypatch.setattr(tool_catalog, "definition_fault", lambda tool: validated.append(tool["name"]) or fault(tool))
    with _gateway() as gateway:
        for _ in range(3):
            assert gateway.call()["success"]

        assert validated == [READ]
