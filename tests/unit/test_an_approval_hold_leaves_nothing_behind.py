"""An approval-held call leaves no event loop, thread or file descriptor behind (#1452).

The approval wait is synchronous on a batch worker thread, so the gate's async
service runs on an event loop of its own. That loop used to be kept per thread
and closed only at interpreter exit. `execute()` builds a new ThreadPoolExecutor
for every batch, so nearly every held call ran on a fresh thread and left a loop
behind: its selector's file descriptors, and the idle `asyncio_0` thread the
hold registry's `asyncio.to_thread` wait had started in the loop's default
executor. Threads and descriptors grew with every held call until exit.

Driven through `BatchExecutor.execute` with the real `ApprovalGateService` and
hold registry, and a human answering from another loop on another thread -- the
shape of the REST handler resolving on FastMCP's loop.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import as_completed
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from unittest.mock import Mock, patch

import pytest

from mcp_hangar.application.read_models.tool_projection import reset_tool_projection_registry
from mcp_hangar.approvals import service as service_mod
from mcp_hangar.approvals.hold_registry import ApprovalHoldRegistry
from mcp_hangar.approvals.models import ApprovalRequest
from mcp_hangar.approvals.service import ApprovalGateService
from mcp_hangar.domain.services.tool_access_resolver import get_tool_access_resolver, reset_tool_access_resolver
from mcp_hangar.domain.value_objects.tool_access_policy import ToolAccessPolicy
from mcp_hangar.server.tools.batch import BatchExecutor, CallResult, CallSpec
from mcp_hangar.server.tools.batch import executor as executor_mod
from mcp_hangar.server.tools.batch.executor import _run_approval_coroutine
from mcp_hangar.server.tools.batch.shutdown import track_batch

SERVER = "ledger"
TOOL = "transfer"

#: Batches per outcome. Twenty is enough to tell "returns to baseline" from
#: "grows by one loop per held call" at a glance.
N = 20


# --- counting ------------------------------------------------------------------


def _open_fds() -> int:
    """This process's open file descriptors. `/dev/fd` is the per-process view on macOS."""
    for fd_dir in ("/proc/self/fd", "/dev/fd"):
        if os.path.isdir(fd_dir):
            return len(os.listdir(fd_dir))
    pytest.skip("no way to count this process's file descriptors on this platform")


@dataclass(frozen=True)
class Counts:
    threads: int
    fds: int
    names: tuple[str, ...]

    @classmethod
    def now(cls) -> Counts:
        return cls(threading.active_count(), _open_fds(), tuple(sorted(t.name for t in threading.enumerate())))


# --- collaborators -------------------------------------------------------------


class _Store:
    """In-memory approval repository, as the other approval tests use."""

    def __init__(self) -> None:
        self._rows: dict[str, ApprovalRequest] = {}

    async def save(self, request: ApprovalRequest) -> None:
        self._rows[request.approval_id] = request

    async def get(self, approval_id: str) -> ApprovalRequest | None:
        return self._rows.get(approval_id)

    async def transition(self, approval_id, from_states, state, decided_by, decided_at, reason):
        current = await self.get(approval_id)
        if current is None or current.state not in from_states:
            return False
        await self.update_state(approval_id, state, decided_by, decided_at, reason)
        return True

    async def update_state(self, approval_id, state, decided_by, decided_at, reason) -> None:
        row = self._rows[approval_id]
        row.state, row.decided_by, row.decided_at, row.reason = state, decided_by, decided_at, reason


class _Approver:
    """The delivery channel, with a human who answers from another thread's loop.

    ``answer=None`` never answers, so the hold runs to its timeout.

    ``send`` runs inside the approval gate, after the call's request is saved
    and just before the gate waits for the decision, so ``held`` counts the
    calls that really are held.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.answer: bool | None = True
        self.service: ApprovalGateService | None = None
        self._held = 0
        self._held_changed = threading.Condition()
        #: The approval id of every call held so far, for a test that answers later.
        self.approval_ids: list[str] = []

    @property
    def held(self) -> int:
        with self._held_changed:
            return self._held

    def reset_held(self) -> None:
        with self._held_changed:
            self._held = 0

    def wait_until_held(self, n: int, timeout: float) -> bool:
        """Block until `n` calls are held in the gate; False if `timeout` passes first."""
        with self._held_changed:
            return self._held_changed.wait_for(lambda: self._held >= n, timeout=timeout)

    async def send(self, request: ApprovalRequest) -> None:
        with self._held_changed:
            self._held += 1
            self.approval_ids.append(request.approval_id)
            self._held_changed.notify_all()
        if self.answer is None or self.service is None:
            return
        reason = None if self.answer else "no"
        asyncio.run_coroutine_threadsafe(
            self.service.resolve(request.approval_id, self.answer, "approver-1", reason), self._loop
        )


@dataclass
class World:
    approver: _Approver


@contextmanager
def served_world() -> Iterator[World]:
    """A gateway whose one tool is held for a human, and the human's own loop."""
    reset_tool_access_resolver()
    reset_tool_projection_registry()

    human_loop = asyncio.new_event_loop()
    human = threading.Thread(target=human_loop.run_forever, name="approver-loop", daemon=True)
    human.start()

    approver = _Approver(human_loop)
    approver.service = ApprovalGateService(
        repository=_Store(), hold_registry=ApprovalHoldRegistry(), event_bus=Mock(), delivery=approver
    )

    server = Mock(state=Mock(value="ready"), has_tools=False, health=Mock(should_degrade=Mock(return_value=False)))
    server.id.value = SERVER
    context = Mock()
    context.command_bus.send.return_value = {"ok": True}
    context.governed_task_store = None
    context.approval_gate = approver.service
    context.repository.get.return_value = None  # no L7 policy: the tool access policy asks
    context.get_mcp_server.return_value = server
    context.mcp_server_exists.return_value = True
    try:
        with (
            patch("mcp_hangar.server.tools.batch.executor.get_context", return_value=context),
            patch("mcp_hangar.server.tools.batch.validator.get_context", return_value=context),
        ):
            yield World(approver)
    finally:
        human_loop.call_soon_threadsafe(human_loop.stop)
        human.join(timeout=5)
        human_loop.close()
        reset_tool_access_resolver()
        reset_tool_projection_registry()


def _hold_for(seconds: int) -> None:
    get_tool_access_resolver().set_mcp_server_policy(
        SERVER, ToolAccessPolicy(approval_list=(TOOL,), approval_timeout_seconds=seconds)
    )


def _one_batch(global_timeout: float = 30.0) -> CallResult:
    batch = BatchExecutor().execute(
        batch_id="b",
        calls=[CallSpec(index=0, call_id="c-1", mcp_server=SERVER, tool=TOOL, arguments={"amount": 10})],
        max_concurrency=1,
        global_timeout=global_timeout,
        fail_fast=False,
    )
    return batch.results[0]


def _concurrently(n: int, batch: Callable[[], CallResult]) -> list[CallResult]:
    """`n` separate batches from `n` callers at once, so `n` one-second holds take one second."""
    results: list[CallResult] = []
    lock = threading.Lock()

    def caller() -> None:
        result = batch()
        with lock:
            results.append(result)

    callers = [threading.Thread(target=caller, name=f"caller-{i}") for i in range(n)]
    for t in callers:
        t.start()
    for t in callers:
        t.join(timeout=30)
    assert len(results) == n, "a batch did not finish"
    return results


# --- the outcomes ----------------------------------------------------------------


def _approved(world: World, n: int) -> list[CallResult]:
    world.approver.answer = True
    _hold_for(30)  # answered at once; the timeout only bounds a broken test
    return [_one_batch() for _ in range(n)]


def _denied(world: World, n: int) -> list[CallResult]:
    world.approver.answer = False
    _hold_for(30)
    return [_one_batch() for _ in range(n)]


def _timed_out(world: World, n: int) -> list[CallResult]:
    world.approver.answer = None
    _hold_for(1)
    return _concurrently(n, _one_batch)


def _cancelled(world: World, n: int) -> list[CallResult]:
    """The batch's own deadline passes while the call is held; the held call still runs to its approval timeout.

    The deadline must fall after the hold begins, and a fixed short
    `global_timeout` cannot promise that: the budget gate runs before the
    approval gate and reads the same budget, so a worker that starts late on a
    loaded runner is refused `batch_timeout` and never held (#1633). Instead
    the budget is generous, so the budget gate always lets the call through,
    and each batch's collector -- the `as_completed` wait that enforces the
    deadline -- first waits until all `n` calls are held, then times out at
    once. That is the collector's own `TimeoutError` branch, as a spent deadline
    takes it: the hold is outside the budget, so the branch leaves it alone and
    waits for the held worker (#2271).

    Every batch waits for all `n` rather than its own call: all calls look
    alike to the approver, and a collector that fired early could cancel a
    call still on its way to the gate.
    """
    world.approver.answer = None
    _hold_for(1)
    world.approver.reset_held()
    held_at_deadline: list[int] = []

    def deadline_after_every_hold(fs: Any, timeout: float | None = None) -> Iterator[Any]:
        # A failed wait is recorded, never raised: a TimeoutError from here would
        # read as the deadline and pass silently.
        world.approver.wait_until_held(n, timeout=10)
        held_at_deadline.append(world.approver.held)
        return as_completed(fs, timeout=0)

    with patch("mcp_hangar.server.tools.batch.executor.as_completed", deadline_after_every_hold):
        results = _concurrently(n, lambda: _one_batch(global_timeout=30.0))

    # Each deadline passed with every call held, and nothing else was held.
    assert held_at_deadline == [n] * n, f"calls held when each batch's deadline passed: {held_at_deadline}"
    assert world.approver.held == n
    return results


def _abandoned(world: World, n: int) -> list[CallResult]:
    """The batch is cancelled while the call is held, as fail_fast cancels it; the hold ends there (#2272).

    Each batch's collector waits until all `n` calls are held, then sets its
    own batch's cancel event and waits as usual. The hold sees the cancel,
    records the approval cancelled and returns at once -- its watch on the
    cancel event must not outlive it.
    """
    world.approver.answer = None
    _hold_for(30)  # the cancel ends the hold; the window only bounds a broken test
    world.approver.reset_held()
    held_at_cancel: list[int] = []
    own = threading.local()

    def tracked(cancel_event: threading.Event) -> Any:
        own.cancel_event = cancel_event
        return track_batch(cancel_event)

    def cancel_after_every_hold(fs: Any, timeout: float | None = None) -> Iterator[Any]:
        world.approver.wait_until_held(n, timeout=10)
        held_at_cancel.append(world.approver.held)
        own.cancel_event.set()  # as fail_fast sets it
        return as_completed(fs, timeout=timeout)

    with (
        patch("mcp_hangar.server.tools.batch.executor.as_completed", cancel_after_every_hold),
        patch("mcp_hangar.server.tools.batch.executor.track_batch", tracked),
    ):
        results = _concurrently(n, lambda: _one_batch(global_timeout=30.0))

    assert held_at_cancel == [n] * n, f"calls held when each batch was cancelled: {held_at_cancel}"
    assert world.approver.held == n
    return results


@dataclass(frozen=True)
class Outcome:
    run: Callable[[World, int], list[CallResult]]
    succeeded: bool
    error_type: str | None


OUTCOMES = {
    "approved": Outcome(_approved, True, None),
    "denied": Outcome(_denied, False, "approval_denied"),
    "timed_out": Outcome(_timed_out, False, "approval_timeout"),
    "cancelled_batch": Outcome(_cancelled, False, "approval_timeout"),
    "abandoned": Outcome(_abandoned, False, "CancellationError"),
}


def _fill_the_publish_pool() -> None:
    """Start every thread of the approval service's bounded publish pool now.

    It grows on demand up to its cap and then stays, which is correct -- but a
    thread it starts during the measured run would read as a leak.
    """
    pool = service_mod._publish_executor
    workers = pool._max_workers
    barrier = threading.Barrier(workers)
    for future in [pool.submit(barrier.wait, 5) for _ in range(workers)]:
        future.result(timeout=10)


def _fill_the_lone_call_threads() -> None:
    """Start, now, a kept thread for each of the N calls the measured run holds at once (#2347).

    A batch of one call runs on a kept thread. Like the publish pool, those
    grow on demand up to their cap and then stay, so one started during the
    measured run would read as a leak.
    """
    barrier = threading.Barrier(N)
    for future in [executor_mod._lone_call_threads.submit(barrier.wait, 5) for _ in range(N)]:
        assert future is not None
        future.result(timeout=10)


# --- the regression ----------------------------------------------------------------


@pytest.mark.parametrize("name", OUTCOMES)
def test_held_calls_leave_threads_and_descriptors_at_baseline(name: str) -> None:
    """N held calls in N batches: nothing they started outlives them."""
    outcome = OUTCOMES[name]
    with served_world() as world:
        _fill_the_publish_pool()
        _fill_the_lone_call_threads()
        outcome.run(world, 2)  # warm-up: whatever is lazily built once, and kept, is built now
        baseline = Counts.now()

        results = outcome.run(world, N)

        after = Counts.now()

    for result in results:
        assert result.success is outcome.succeeded, result
        assert result.error_type == outcome.error_type, result
    grew = dict(Counter(after.names) - Counter(baseline.names))  # e.g. {'asyncio_0': 20} before #1452
    assert after.threads <= baseline.threads, (
        f"{after.threads - baseline.threads} threads outlived {N} held calls: {grew}"
    )
    assert after.fds <= baseline.fds, f"{after.fds - baseline.fds} file descriptors outlived {N} held calls"


# --- the runner ----------------------------------------------------------------------


def test_each_run_gets_its_own_loop_and_closes_it() -> None:
    async def which_loop() -> asyncio.AbstractEventLoop:
        return asyncio.get_running_loop()

    first = _run_approval_coroutine(which_loop())
    second = _run_approval_coroutine(which_loop())

    assert first is not second
    assert first.is_closed() and second.is_closed()


def test_the_default_executor_thread_is_joined_before_it_returns() -> None:
    """The thread `ApprovalHoldRegistry.wait_slice` waits in is gone when the wait is."""

    async def wait_in_the_default_executor() -> threading.Thread:
        return await asyncio.to_thread(threading.current_thread)

    worker = _run_approval_coroutine(wait_in_the_default_executor())

    assert worker is not threading.current_thread()
    assert not worker.is_alive()


def test_a_failing_run_still_closes_its_loop() -> None:
    """The gate-error path: the store raises inside the loop, and the loop is closed anyway."""
    seen: list[asyncio.AbstractEventLoop] = []

    async def fail() -> Any:
        seen.append(asyncio.get_running_loop())
        await asyncio.to_thread(lambda: None)
        raise OSError("approval store unavailable")

    with pytest.raises(OSError, match="approval store unavailable"):
        _run_approval_coroutine(fail())

    assert seen and seen[0].is_closed()
