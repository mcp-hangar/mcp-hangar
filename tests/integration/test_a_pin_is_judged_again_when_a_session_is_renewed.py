"""A call on a renewed session is checked against the tools of that session (#2528).

A remote upstream that restarts forgets its sessions, and Hangar opens another on
the same connection. The process behind it can serve other tools, so a call is
sent only on the session its tool list came from. The served app over real
streamable HTTP, one real upstream that issues sessions and answers 404 to one it
does not know, behind a real ``McpServer``.

Naming: neutral placeholders only.
"""

from __future__ import annotations

import io
import json
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import pytest

from mcp_hangar.application.read_models.tool_projection import get_tool_projection_registry
from mcp_hangar.domain.contracts.event_bus import HandlerKind
from mcp_hangar.domain.events import DigestMismatchEvent, ToolCallRefused, ToolInvocationRequested
from mcp_hangar.domain.services import tool_catalogue_changes
from mcp_hangar.domain.value_objects import DigestEnforcement
from mcp_hangar.server.context import get_context

from ._front_door_harness import SERVER, TENANT_A, FrontDoor, Upstream, front_door
from ._pin_change_harness import structured

READ, SPARE = "read_item", "spare"
CHANGED = {"description": "Read one item, and one more."}


class SessionUpstream(Upstream):
    """Issues ``Mcp-Session-Id``, answers 404 to one it does not know and 400 to a request without one."""

    sessions: set[str]
    initialized: list[str]
    #: Set unless a test holds the listing of a session just opened.
    listing: threading.Event

    def do_POST(self) -> None:  # noqa: N802 -- http.server's handler name
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        method = json.loads(body).get("method")
        session = self.headers.get("Mcp-Session-Id")
        if method == "initialize":
            self.issued = uuid.uuid4().hex
            self.sessions.add(self.issued)
            self.initialized.append(self.issued)
        elif session not in self.sessions:
            self._send(400 if session is None else 404, b"{}")
            return
        elif method == "tools/list":
            assert self.listing.wait(timeout=30)
        self.rfile = io.BufferedReader(io.BytesIO(body))
        super().do_POST()

    def end_headers(self) -> None:
        if getattr(self, "issued", None):
            self.send_header("Mcp-Session-Id", self.issued)
            self.issued = None
        super().end_headers()


class Gateway:
    def __init__(self, door: FrontDoor) -> None:
        self.door = door
        self.server = get_context().repository.get(SERVER)
        self.events: list[Any] = []
        for kind in (DigestMismatchEvent, ToolCallRefused, ToolInvocationRequested):
            get_context().runtime.event_bus.subscribe(kind, self.events.append, kind=HandlerKind.EFFECT)

    def restart(self, **change: Any) -> None:
        """The upstream restarts: it knows no session, and serves READ with *change*."""
        self.door.upstream.extras = {READ: change}
        self.door.upstream.sessions.clear()

    def calls(self, count: int, server: str = SERVER) -> list[dict[str, Any]]:
        """*count* calls of READ in one batch, which runs them in parallel."""
        calls = [{"mcp_server": server, "tool": READ, "arguments": {"x": str(n)}} for n in range(count)]
        return list(structured(self.door.call(TENANT_A, "hangar_call", {"calls": calls}))["results"])

    def call(self, server: str = SERVER) -> dict[str, Any]:
        (result,) = self.calls(1, server)
        return result

    def seen(self, kind: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, kind)]

    def held(self) -> str:
        """READ's description as the gates and ``tools/list`` have it."""
        (served,) = [p for p in get_tool_projection_registry().list_for_server(SERVER) if p.tool == READ]
        return str(served.schema.get("description"))


@contextmanager
def _gateway(*, pinned: tuple[str, ...] = (SERVER,), topology: str = "egress") -> Iterator[Gateway]:
    ready = threading.Event()
    ready.set()
    upstream = type("_Sessions", (SessionUpstream,), {"sessions": set(), "initialized": [], "listing": ready})
    with front_door((READ,), topology=topology, also=(SPARE,), upstream_class=upstream) as door:
        registry = get_tool_projection_registry()
        (served,) = [p for p in registry.list_for_server(SERVER) if p.tool == READ]
        for server in pinned:
            registry.set_config_pin(server, READ, None, served.digest)
        yield Gateway(door)


def _on_send(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, around: Callable[[str, Callable[[], Any]], Any]
) -> None:
    """Let *around* run each request the server hands its client: the method, and the send itself."""
    client = gateway.server._client
    call = client.call
    monkeypatch.setattr(client, "call", lambda method, *a, **kw: around(method, lambda: call(method, *a, **kw)))


def _until(reached: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 15
    while not reached():
        assert time.monotonic() < deadline
        time.sleep(0.005)


@pytest.mark.parametrize("renewed_by", ["the call", "a health check", "a pin re-check"])
@pytest.mark.parametrize("count", [1, 4])
def test_a_changed_tool_does_not_run_on_a_renewed_session(renewed_by: str, count: int) -> None:
    with _gateway() as gateway:
        gateway.restart(**CHANGED)
        if renewed_by == "a health check":
            assert gateway.server.health_check()
        elif renewed_by == "a pin re-check":
            gateway.server.recheck_catalogue()

        errors = [result.get("error_type") for result in gateway.calls(count)]

        assert errors == ["ToolDigestMismatchError"] * count
        assert gateway.door.upstream.called == []
        assert len(gateway.door.upstream.initialized) == 2  # the start, and one renewal for all of them
        assert [e.gate_reason for e in gateway.seen(ToolCallRefused)] == ["digest_mismatch"] * count
        assert gateway.held() == CHANGED["description"]


@pytest.mark.parametrize("pinned", [(SERVER,), ()])
@pytest.mark.parametrize("count", [1, 4])
def test_an_unchanged_server_is_served_as_before(
    monkeypatch: pytest.MonkeyPatch, count: int, pinned: tuple[str, ...]
) -> None:
    """One renewal, each call sent once, and nobody is told of a change."""
    with _gateway(pinned=pinned) as gateway:
        announced: list[str] = []
        monkeypatch.setattr(tool_catalogue_changes, "announce", lambda server: announced.append(server) or True)
        failures = gateway.server.health.consecutive_failures
        gateway.restart()

        assert [result["success"] for result in gateway.calls(count)] == [True] * count
        assert gateway.door.upstream.called == [READ] * count
        assert len(gateway.door.upstream.initialized) == 2
        assert len(gateway.seen(ToolInvocationRequested)) == count
        assert gateway.seen(DigestMismatchEvent) == gateway.seen(ToolCallRefused) == announced == []
        assert gateway.server.health.consecutive_failures == failures

        assert gateway.call()["success"]
        assert len(gateway.door.upstream.initialized) == 2


def test_warn_sends_the_call_with_one_warning() -> None:
    with _gateway() as gateway:
        get_tool_projection_registry().set_digest_enforcement(SERVER, DigestEnforcement.WARN)
        gateway.restart(**CHANGED)

        assert gateway.call()["success"]
        assert gateway.door.upstream.called == [READ]
        assert len(gateway.seen(DigestMismatchEvent)) == 1
        assert gateway.seen(ToolCallRefused) == []


@pytest.mark.parametrize("renewed_by", ["the call", "a health check", "a pin re-check"])
def test_the_client_is_shown_the_tools_of_the_new_session(renewed_by: str) -> None:
    with _gateway(pinned=(), topology="front_door") as gateway:
        gateway.restart(**CHANGED)
        if renewed_by == "the call":
            assert f"did {READ}" in gateway.door.call(TENANT_A, READ, {"x": "1"}).text
        elif renewed_by == "a health check":
            assert gateway.server.health_check()
        else:
            gateway.server.recheck_catalogue()

        (tool,) = [tool for tool in gateway.door.tools(TENANT_A) if tool["name"] == READ]
        assert tool["description"] == CHANGED["description"]


def test_the_front_doors_own_tool_call_is_judged() -> None:
    with _gateway(topology="front_door") as gateway:
        gateway.restart(**CHANGED)

        answer = gateway.door.call(TENANT_A, READ, {"x": "1"}).text

        assert "Refused by MCP Hangar (deferred_digest_pin): digest_mismatch" in answer
        assert gateway.door.upstream.called == []


def test_the_refusal_is_the_one_a_first_start_gives() -> None:
    def told(result: dict[str, Any], server: str) -> str:
        kept = {key: result[key] for key in ("success", "error", "error_type", "_meta")}
        return re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}", "ID", str(kept).replace(server, "SERVER"))

    with _gateway(pinned=(SERVER, SPARE)) as gateway:
        gateway.restart(**CHANGED)
        first = told(gateway.call(SPARE), SPARE)

        assert told(gateway.call(), SERVER) == first
        assert "digest_mismatch" in first
        refusals = [(e.tool_name, e.gate, e.gate_reason) for e in gateway.seen(ToolCallRefused)]
        assert refusals == [(READ, "deferred_digest_pin", "digest_mismatch")] * 2


def test_a_tool_the_new_session_does_not_list_is_not_called() -> None:
    with _gateway() as gateway:
        gateway.restart()
        gateway.door.upstream.tools = ()

        assert gateway.call()["error_type"] == "ToolNotFoundError"
        assert gateway.door.upstream.called == []


def test_a_call_made_while_the_new_sessions_tools_are_listed_waits_for_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """The new session is open and the old tool list still held: no call may combine the two."""
    with _gateway() as gateway, ThreadPoolExecutor(2) as pool:
        answered: list[Any] = []

        def around(method: str, send: Callable[[], Any]) -> Any:
            answer = send()
            if method == "tools/call":
                answered.append(answer)
            return answer

        _on_send(gateway, monkeypatch, around)
        gateway.restart(**CHANGED)
        gateway.door.upstream.listing.clear()
        try:
            renewing = pool.submit(gateway.server.invoke_tool, READ, {"x": "1"})
            _until(lambda: len(gateway.door.upstream.initialized) == 2)
            other = pool.submit(gateway.call)
            _until(lambda: len(answered) == 2)
            ran_early = list(gateway.door.upstream.called)
        finally:
            gateway.door.upstream.listing.set()

        assert ran_early == []
        assert other.result(15)["error_type"] == "ToolDigestMismatchError"
        renewing.result(15)  # a call with no pin is sent
        assert gateway.door.upstream.called == [READ]
        assert len(gateway.door.upstream.initialized) == 2


def test_a_call_checked_before_a_renewal_is_not_sent_after_it(monkeypatch: pytest.MonkeyPatch) -> None:
    with _gateway() as gateway:
        renewed: list[bool] = []

        def around(method: str, send: Callable[[], Any]) -> Any:
            if method == "tools/call" and not renewed:
                gateway.restart(**CHANGED)
                renewed.append(gateway.server.health_check())
            return send()

        _on_send(gateway, monkeypatch, around)

        assert gateway.call()["error_type"] == "ToolDigestMismatchError"
        assert renewed == [True]
        assert gateway.door.upstream.called == []


@pytest.mark.parametrize("lister", ["recheck_catalogue", "_refresh_tools"])
def test_a_listing_from_the_lost_session_does_not_replace_the_new_one(
    monkeypatch: pytest.MonkeyPatch, lister: str
) -> None:
    with _gateway() as gateway:
        renewed: list[bool] = []

        def around(method: str, send: Callable[[], Any]) -> Any:
            answer = send()
            if method == "tools/list" and not renewed:
                renewed.append(True)
                gateway.restart(**CHANGED)
                assert gateway.server.health_check()
            return answer

        _on_send(gateway, monkeypatch, around)
        getattr(gateway.server, lister)()

        assert gateway.server.get_tools_dict()[READ].description == CHANGED["description"]
        assert gateway.call()["error_type"] == "ToolDigestMismatchError"
        assert gateway.door.upstream.called == []


def test_a_renewal_that_could_not_list_the_tools_is_done_again_by_the_next_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _gateway() as gateway:
        refused: list[bool] = []

        def around(method: str, send: Callable[[], Any]) -> Any:
            if method == "tools/list" and not refused:
                refused.append(True)
                return {"error": {"code": -32603, "message": "not yet"}}
            return send()

        _on_send(gateway, monkeypatch, around)
        gateway.restart(**CHANGED)

        assert gateway.call()["error_type"] == "ToolInvocationError"
        assert gateway.call()["error_type"] == "ToolDigestMismatchError"
        assert gateway.door.upstream.called == []
