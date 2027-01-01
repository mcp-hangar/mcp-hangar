"""A flat ``tools/call`` hands back its result after the progress Hangar already took for it (#2537).

Progress is read on a worker thread and sent on the event loop, and the SDK
drops what is still unsent once the handler returns. On a busy machine the
handler returned first. Here every send is held until the executor is done and
the handler is running again, the order a busy machine gives by chance: a
handler that does not wait returns before any of them.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

import mcp_hangar.server.tools.batch as batch
from mcp_hangar.domain.services import progress_relay
from mcp_hangar.fastmcp_server import flat_tool_projection
from mcp_hangar.server.tools.batch.models import BatchResult, CallResult, CallSpec

_TOOL = "count"


class _Call:
    """One flat call whose upstream reports *steps* of progress right before its answer."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, steps: int = 3) -> None:
        self.steps = steps
        self.log: list[Any] = []
        self.executor_done = asyncio.Event()
        self.release = self.executor_done
        self.fail_at: int | None = None

        monkeypatch.setattr(
            batch, "get_context", lambda: SimpleNamespace(auth_components=SimpleNamespace(enabled=False))
        )
        monkeypatch.setattr(batch, "_executor", self)
        monkeypatch.setattr(flat_tool_projection, "_build_flat_map", lambda _tenant: {_TOOL: ("counter", _TOOL)})
        monkeypatch.setattr(flat_tool_projection, "_member_to_group", lambda: {})
        monkeypatch.setattr("mcp_hangar.server.tools.tool_permissions.management_tools_for", lambda _ctx: frozenset())

        # The handler unregisters on the loop once the executor is done, and an
        # unfixed one runs from there to its return without giving up the loop.
        unregister = progress_relay.unregister

        def _unregister(token: str | None) -> None:
            unregister(token)
            self.executor_done.set()

        monkeypatch.setattr(progress_relay, "unregister", _unregister)

        handlers: dict[str, Any] = {}
        low = SimpleNamespace(add_request_handler=lambda method, _params, handler: handlers.update({method: handler}))
        flat_tool_projection.register_flat_tool_handlers(SimpleNamespace(_mcp_server=low))
        self._handler = handlers["tools/call"]

    def execute(self, *, batch_id: str, calls: list[CallSpec], **_kw: Any) -> BatchResult:
        """The executor's stand-in, on the worker thread: takes the progress, then the answer."""
        [call] = calls
        for step in range(1, self.steps + 1):
            assert progress_relay.forward({"progressToken": call.progress_token, "progress": step})
        answer = CallResult(index=0, call_id=call.call_id, success=True, result={"content": []})
        return BatchResult(
            batch_id=batch_id, success=True, total=1, succeeded=1, failed=0, elapsed_ms=0.0, results=[answer]
        )

    async def send_progress_notification(self, token: str, progress: float, **_kw: Any) -> None:
        """The caller's session: a send ends when the client's stream takes it."""
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.log.append("cancelled")
            raise
        if progress == self.fail_at:
            raise RuntimeError("the caller's session refused it")
        self.log.append(progress)

    async def run(self) -> None:
        ctx = SimpleNamespace(request=None, meta={"progress_token": "caller-1"}, session=self, request_id=1)
        result = await self._handler(ctx, SimpleNamespace(name=_TOOL, arguments={}))
        assert not result.is_error, result
        self.log.append("result")


async def test_progress_taken_before_the_answer_is_sent_before_the_result(monkeypatch: pytest.MonkeyPatch) -> None:
    call = _Call(monkeypatch)

    await asyncio.wait_for(call.run(), timeout=10)

    assert call.log == [1, 2, 3, "result"]


async def test_a_call_with_no_progress_has_nothing_to_wait_for(monkeypatch: pytest.MonkeyPatch) -> None:
    call = _Call(monkeypatch, steps=0)

    await asyncio.wait_for(call.run(), timeout=10)

    assert call.log == ["result"]


async def test_a_send_that_fails_costs_that_notification_and_not_the_result(monkeypatch: pytest.MonkeyPatch) -> None:
    call = _Call(monkeypatch)
    call.fail_at = 2

    await asyncio.wait_for(call.run(), timeout=10)

    assert call.log == [1, 3, "result"]


async def test_a_cancelled_request_ends_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """A client that stopped reading and went away: its sends are never taken."""
    call = _Call(monkeypatch)
    call.release = asyncio.Event()
    request = asyncio.create_task(call.run())
    await asyncio.wait_for(call.executor_done.wait(), timeout=10)

    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(request, timeout=10)
    async with asyncio.timeout(10):
        while len(call.log) < 3:
            await asyncio.sleep(0.01)

    assert call.log == ["cancelled"] * 3
