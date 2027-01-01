"""A pin is judged on what the process that runs the call serves, whenever that process started (#2522).

The gates judge a pin on the catalogue Hangar holds, and the server can stop and
start after them: here it does so just before the call is dispatched, which no
gate can see. The served app over real streamable HTTP, one real upstream behind
a real ``McpServer``.

Naming: neutral placeholders only.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from mcp_hangar.application.commands import InvokeToolCommand
from mcp_hangar.application.read_models.tool_projection import get_tool_projection_registry
from mcp_hangar.domain.contracts.event_bus import HandlerKind
from mcp_hangar.domain.events import DigestMismatchEvent, ToolCallRefused, ToolInvocationRequested
from mcp_hangar.domain.exceptions import ToolInvocationError
from mcp_hangar.domain.model import McpServerGroup
from mcp_hangar.domain.value_objects import DigestEnforcement, IdleTTL, McpServerState
from mcp_hangar.gc import BackgroundWorker
from mcp_hangar.retry import BackoffStrategy, RetryPolicy
from mcp_hangar.server.context import get_context
from mcp_hangar.server.state import GROUPS
from mcp_hangar.server.tools.batch import executor

from ._front_door_harness import SERVER, TENANT_A, FrontDoor, front_door
from ._pin_change_harness import structured

READ, SPARE, GROUP = "read_item", "spare", "pool"
CHANGED = {"description": "Read one item, and one more."}


class Gateway:
    def __init__(self, door: FrontDoor) -> None:
        self.door = door
        self.events: list[Any] = []
        bus = get_context().runtime.event_bus
        for kind in (DigestMismatchEvent, ToolCallRefused, ToolInvocationRequested):
            bus.subscribe(kind, self.events.append, kind=HandlerKind.EFFECT)

    def pin(self, server: str = SERVER) -> None:
        """Pin READ on *server* to what SERVER serves now."""
        registry = get_tool_projection_registry()
        (served,) = [p for p in registry.list_for_server(SERVER) if p.tool == READ]
        registry.set_config_pin(server, READ, None, served.digest)

    def restart(self, **change: Any) -> None:
        """The server stops, and the process that starts next serves READ with *change*."""
        get_context().repository.get(SERVER).shutdown()
        self.door.upstream.extras = {READ: change}

    def calls(self, count: int, server: str = SERVER) -> list[dict[str, Any]]:
        """*count* calls of READ in one batch, which runs them in parallel."""
        calls = [{"mcp_server": server, "tool": READ, "arguments": {"x": str(n)}} for n in range(count)]
        return list(structured(self.door.call(TENANT_A, "hangar_call", {"calls": calls}))["results"])

    def call(self, server: str = SERVER) -> dict[str, Any]:
        (result,) = self.calls(1, server)
        return result

    def seen(self, kind: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, kind)]


@contextmanager
def _gateway(topology: str = "egress") -> Iterator[Gateway]:
    with front_door((READ,), topology=topology, also=(SPARE,)) as door:
        gateway = Gateway(door)
        gateway.pin()
        yield gateway


def _before_dispatch(monkeypatch: pytest.MonkeyPatch, act: Callable[[int], None]) -> None:
    """Run *act* with the attempt's number after every gate let the call through, before the server is asked."""
    bus = get_context().command_bus
    send, attempts = bus.send, [0]

    def sending(command: Any) -> Any:
        if isinstance(command, InvokeToolCommand):
            attempts[0] += 1
            act(attempts[0])
        return send(command)

    monkeypatch.setattr(bus, "send", sending)


def test_a_start_between_the_gates_and_the_dispatch_is_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    with _gateway() as gateway:
        assert gateway.call()["success"]
        _before_dispatch(monkeypatch, lambda attempt: gateway.restart(**CHANGED) if attempt == 1 else None)

        result = gateway.call()

        assert result["error_type"] == "ToolDigestMismatchError"
        assert gateway.door.upstream.called == [READ]  # the call before the restart
        assert len(gateway.seen(ToolInvocationRequested)) == 1
        assert len(gateway.seen(DigestMismatchEvent)) == 1


@pytest.mark.parametrize("count", [1, 4])
@pytest.mark.parametrize("change", [CHANGED, {}])
def test_an_idle_stop_is_followed_by_a_check(count: int, change: dict[str, Any]) -> None:
    """The GC worker stops the idle server, and *count* calls meet its next start."""
    with _gateway() as gateway:
        server = get_context().repository.get(SERVER)
        server._idle_ttl, server._last_used = IdleTTL(1), time.time() - 60
        worker = BackgroundWorker(get_context().repository.get_all(), interval_s=0.01, task="gc")
        worker.start()
        deadline = time.monotonic() + 10
        while server.state is not McpServerState.COLD and time.monotonic() < deadline:
            time.sleep(0.01)
        worker.stop()
        assert worker.join(5) and server.state is McpServerState.COLD
        gateway.door.upstream.extras = {READ: change}

        errors = [result.get("error_type") for result in gateway.calls(count)]

        assert errors == ["ToolDigestMismatchError" if change else None] * count
        assert gateway.door.upstream.called == ([] if change else [READ] * count)
        assert len(gateway.seen(ToolCallRefused)) == (count if change else 0)


@pytest.mark.parametrize("at_dispatch", [False, True])
@pytest.mark.parametrize("surface", ["flat", "group"])
def test_every_way_to_a_pinned_tool_is_judged(monkeypatch: pytest.MonkeyPatch, surface: str, at_dispatch: bool) -> None:
    """The front door's own ``tools/call``, and a group that selects the pinned member."""
    with _gateway("front_door" if surface == "flat" else "egress") as gateway:
        if surface == "group":
            group = McpServerGroup(GROUP)
            group.add_member(get_context().repository.get(SERVER))
            monkeypatch.setitem(GROUPS, GROUP, group)

        def call() -> str:
            if surface == "flat":
                return gateway.door.call(TENANT_A, READ, {"x": "1"}).text
            return str(gateway.call(GROUP))

        assert f"did {READ}" in call()
        if at_dispatch:
            _before_dispatch(monkeypatch, lambda attempt: gateway.restart(**CHANGED) if attempt == 1 else None)
        else:
            gateway.restart(**CHANGED)

        assert "Refused by MCP Hangar (deferred_digest_pin): digest_mismatch" in call()
        assert gateway.door.upstream.called == [READ]
        if surface == "group":  # the pin refused the call: that says nothing about the member
            assert [member.in_rotation for member in group.members] == [True]


def test_a_tool_gone_after_the_start_is_refused_as_unverifiable() -> None:
    with _gateway() as gateway:
        get_context().repository.get(SERVER).shutdown()
        gateway.door.upstream.tools = ()

        assert gateway.call()["error_type"] == "ToolDigestMismatchError"
        assert gateway.seen(ToolCallRefused)[0].gate_reason == "digest_unverifiable"


def test_the_refusal_is_the_one_a_first_start_gives(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same words, codes and record, whichever start the change came with."""

    def told(result: dict[str, Any], server: str) -> str:
        kept = {key: result[key] for key in ("success", "error", "error_type", "_meta")}
        return re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}", "ID", str(kept).replace(server, "SERVER"))

    def recorded(event: ToolCallRefused) -> tuple[Any, ...]:
        return event.tool_name, event.gate, event.gate_reason, event.route_backend == event.mcp_server_id

    with _gateway() as gateway:
        gateway.pin(SPARE)
        gateway.door.upstream.extras = {READ: CHANGED}
        first = told(gateway.call(SPARE), SPARE)
        gateway.restart(**CHANGED)
        by_the_gate = told(gateway.call(), SERVER)
        # What an earlier process served is what the gates see again.
        gateway.restart()
        get_context().repository.get(SERVER).ensure_ready()
        get_tool_projection_registry().build_from_tools(SERVER, get_context().repository.get(SERVER).get_tool_schemas())
        _before_dispatch(monkeypatch, lambda _attempt: gateway.restart(**CHANGED))
        at_dispatch = told(gateway.call(), SERVER)

        assert "digest_mismatch" in first
        assert by_the_gate == first
        assert at_dispatch == first
        refusals = [recorded(e) for e in gateway.seen(ToolCallRefused)]
        assert refusals == [(READ, "deferred_digest_pin", "digest_mismatch", True)] * 3


def test_a_tool_that_keeps_changing_is_refused_unsent_under_block(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each change is one the pin does not cover, so only their number refuses the call."""
    with _gateway() as gateway:
        _before_dispatch(monkeypatch, lambda attempt: gateway.restart(title=f"Version {attempt}"))

        assert gateway.call()["error_type"] == "ToolDefinitionChangedError"
        assert gateway.door.upstream.called == []
        (refusal,) = gateway.seen(ToolCallRefused)
        assert (refusal.gate, refusal.gate_reason) == ("deferred_digest_pin", "digest_unverifiable")


def test_a_tool_that_keeps_changing_still_runs_under_warn(monkeypatch: pytest.MonkeyPatch) -> None:
    with _gateway() as gateway:
        get_tool_projection_registry().set_digest_enforcement(SERVER, DigestEnforcement.WARN)
        _before_dispatch(monkeypatch, lambda attempt: gateway.restart(description=f"Version {attempt}."))

        assert gateway.call()["success"]
        assert gateway.door.upstream.called == [READ]


def test_every_retry_is_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    policy = RetryPolicy(max_attempts=3, backoff=BackoffStrategy.CONSTANT, initial_delay=0.0, retry_on=["Error"])
    monkeypatch.setattr(executor, "_retry_policy_for", lambda _call: policy)
    attempts: list[int] = []

    def act(attempt: int) -> None:
        attempts.append(attempt)
        if attempt == 1:
            raise ToolInvocationError(SERVER, "the process exited")
        if attempt == 2:
            gateway.restart(**CHANGED)

    with _gateway() as gateway:
        _before_dispatch(monkeypatch, act)

        assert gateway.call()["error_type"] == "ToolDigestMismatchError"
        assert attempts == [1, 2]  # a refusal is not retried
        assert gateway.door.upstream.called == []


@pytest.mark.parametrize("at_dispatch", [False, True])
def test_warn_sends_the_call_with_one_warning(monkeypatch: pytest.MonkeyPatch, at_dispatch: bool) -> None:
    with _gateway() as gateway:
        get_tool_projection_registry().set_digest_enforcement(SERVER, DigestEnforcement.WARN)
        if at_dispatch:
            _before_dispatch(monkeypatch, lambda attempt: gateway.restart(**CHANGED) if attempt == 1 else None)
        else:
            gateway.restart(**CHANGED)

        assert gateway.call()["success"]
        assert gateway.door.upstream.called == [READ]
        assert len(gateway.seen(DigestMismatchEvent)) == 1
        assert gateway.seen(ToolCallRefused) == []


@pytest.mark.parametrize("change", [{}, {"title": "A field a single digest does not cover"}])
def test_a_tool_its_pin_still_covers_runs_after_a_start(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]
) -> None:
    with _gateway() as gateway:
        gateway.restart(**change)
        assert gateway.call()["success"]
        _before_dispatch(monkeypatch, lambda attempt: gateway.restart(description="") if attempt == 1 else None)
        assert gateway.call()["success"]
        assert gateway.door.upstream.called == [READ, READ]
        assert gateway.seen(DigestMismatchEvent) == []


def test_a_pin_bound_to_an_upstream_is_judged_on_the_one_that_replaced_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from mcp_hangar.domain.model import McpServer

    with _gateway() as gateway:
        repository, registry = get_context().repository, get_tool_projection_registry()
        old = repository.get(SERVER)
        pin = registry.resolve_pin(SERVER, READ, None)
        registry.set_config_pin(SERVER, READ, None, replace(pin, upstream=old.upstream_identity()))
        assert gateway.call()["success"]
        other = old._endpoint.replace("127.0.0.1", "localhost")

        def reload(attempt: int) -> None:
            if attempt == 1:
                repository.add(SERVER, McpServer(mcp_server_id=SERVER, mode="remote", endpoint=other))

        _before_dispatch(monkeypatch, reload)

        assert gateway.call()["error_type"] == "ToolDigestMismatchError"
        assert gateway.door.upstream.called == [READ]
        old.shutdown()
