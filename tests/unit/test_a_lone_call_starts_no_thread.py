"""A batch of one call runs on a kept thread, and loses none of its bounds (#2347).

Every front-door `tools/call` is a batch of one call. `BatchExecutor.execute`
built a `ThreadPoolExecutor` for each and started its thread, so a warm call
paid for a thread start and ran with empty thread-local state. These drive the
real `execute` with the call itself replaced, and count thread starts.

What must not change is pinned here too: the batch still watches its call from
another thread, so the global timeout is noticed while the call runs; a call
that keeps its thread (held, or left behind by an abandoned batch) delays no
other call; and each call still runs in a copy of the caller's context.
"""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import patch

import pytest

from mcp_hangar._sdk_compat import McpError
from mcp_hangar.server.tools.batch import executor as executor_mod
from mcp_hangar.server.tools.batch.executor import BatchExecutor
from mcp_hangar.server.tools.batch.models import BatchResult, CallResult, CallSpec
from mcp_hangar.server.tools.batch.shutdown import abandon_in_flight_batches, reset_batch_abandonment

_Call = Callable[[CallSpec], CallResult]


@pytest.fixture(autouse=True)
def _accepting() -> Iterator[None]:
    reset_batch_abandonment()
    yield
    reset_batch_abandonment()


@pytest.fixture
def kept_threads(request: pytest.FixtureRequest) -> Iterator[None]:
    """A kept-thread set of this test's own, so no other test's call holds one."""
    limit = getattr(request, "param", 4)
    kept = executor_mod._LoneCallThreads(limit)
    with patch.object(executor_mod, "_lone_call_threads", kept):
        yield
    kept.release_idle()


@pytest.fixture
def thread_starts() -> Iterator[list[str]]:
    """The name of every thread started while the test runs."""
    started: list[str] = []
    start = threading.Thread.start

    def counted(self: threading.Thread) -> None:
        started.append(self.name)
        start(self)

    with patch.object(threading.Thread, "start", counted):
        yield started


def _ok(call: CallSpec) -> CallResult:
    return CallResult(index=call.index, call_id=call.call_id, success=True, elapsed_ms=0.0)


def _execute(run: _Call, *, calls: int = 1, global_timeout: float = 30) -> BatchResult:
    def execute_call(self: Any, call: CallSpec, *args: Any) -> CallResult:
        return run(call)

    specs = [CallSpec(index=i, call_id=f"c{i}", mcp_server="echo", tool="echo", arguments={}) for i in range(calls)]
    with patch.object(BatchExecutor, "_execute_call", execute_call):
        return BatchExecutor().execute(
            batch_id="b1", calls=specs, max_concurrency=4, global_timeout=global_timeout, fail_fast=False
        )


def _in_background(work: Callable[[], Any]) -> tuple[threading.Thread, dict[str, Any]]:
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["result"] = work()
        except McpError as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    return thread, outcome


@pytest.mark.usefixtures("kept_threads")
def test_sequential_lone_calls_start_no_thread_after_the_first(thread_starts: list[str]) -> None:
    ran_on: list[int] = []

    def call(spec: CallSpec) -> CallResult:
        ran_on.append(threading.get_ident())
        return _ok(spec)

    assert _execute(call).success is True  # warm-up: the one thread start
    del thread_starts[:]

    for _ in range(25):
        assert _execute(call).success is True

    assert thread_starts == []
    assert len(set(ran_on)) == 1
    # Still not the batch's own thread: the batch waits on the call from outside it.
    assert ran_on[0] != threading.get_ident()


@pytest.mark.usefixtures("kept_threads")
def test_a_lone_call_past_the_global_timeout_is_noticed_while_it_still_runs() -> None:
    timed_out = threading.Event()
    noticed_after: list[float] = []
    started = time.monotonic()

    def note_timeout(*, reason: str) -> None:
        if reason == "timeout":
            noticed_after.append(time.monotonic() - started)
            timed_out.set()

    def slow_call(spec: CallSpec) -> CallResult:
        # Ends only once the batch has given up on its deadline, as a call
        # whose upstream times out after the batch's budget does.
        assert timed_out.wait(10), "the batch never noticed its deadline while the call ran"
        return CallResult(
            index=spec.index, call_id=spec.call_id, success=False, error="Timeout", error_type="TimeoutError"
        )

    with patch.object(executor_mod.BATCH_CANCELLATIONS_TOTAL, "inc", note_timeout):
        result = _execute(slow_call, global_timeout=0.2)

    assert 0.2 <= noticed_after[0] < 2
    assert result.success is False
    assert [r.error_type for r in result.results] == ["TimeoutError"]
    assert time.monotonic() - started < 5


@pytest.mark.usefixtures("kept_threads")
@pytest.mark.parametrize("kept_threads", [1], indirect=True)
def test_a_call_that_keeps_its_thread_delays_no_other_call() -> None:
    release = threading.Event()
    held = threading.Event()

    def held_call(spec: CallSpec) -> CallResult:
        held.set()
        assert release.wait(10)
        return _ok(spec)

    waiting, outcome = _in_background(lambda: _execute(held_call))
    try:
        assert held.wait(5)
        # The only kept thread is lent: the next call must not queue behind it.
        started = time.monotonic()
        assert _execute(_ok).success is True
        assert time.monotonic() - started < 2
    finally:
        release.set()
        waiting.join(5)

    assert outcome["result"].success is True


@pytest.mark.usefixtures("kept_threads")
@pytest.mark.parametrize("kept_threads", [1], indirect=True)
def test_a_thread_an_abandoned_batch_left_running_is_not_lent_until_its_call_ends() -> None:
    release = threading.Event()
    running = threading.Event()
    ran_on: dict[str, int] = {}

    def record(name: str) -> _Call:
        def call(spec: CallSpec) -> CallResult:
            ran_on[name] = threading.get_ident()
            return _ok(spec)

        return call

    def left_running(spec: CallSpec) -> CallResult:
        ran_on["abandoned"] = threading.get_ident()
        running.set()
        assert release.wait(10)
        return _ok(spec)

    waiting, outcome = _in_background(lambda: _execute(left_running))
    assert running.wait(5)
    assert abandon_in_flight_batches() == 1
    waiting.join(5)
    assert "error" in outcome  # the batch returned; its call still runs
    reset_batch_abandonment()

    try:
        _execute(record("meanwhile"))
        assert ran_on["meanwhile"] != ran_on["abandoned"]
    finally:
        release.set()

    deadline = time.monotonic() + 5
    while not executor_mod._lone_call_threads._idle:
        assert time.monotonic() < deadline, "the thread was never given back"
        time.sleep(0.01)
    _execute(record("afterwards"))
    assert ran_on["afterwards"] == ran_on["abandoned"]


@pytest.mark.usefixtures("kept_threads")
def test_each_call_on_a_kept_thread_runs_in_its_own_copy_of_the_callers_context() -> None:
    caller: contextvars.ContextVar[str] = contextvars.ContextVar("caller", default="nobody")
    seen: list[tuple[int, str]] = []

    def call(spec: CallSpec) -> CallResult:
        seen.append((threading.get_ident(), caller.get()))
        caller.set("left behind by the call")
        return _ok(spec)

    for name in ("first", "second", "third"):
        caller.set(name)
        _execute(call)
        assert caller.get() == name  # the call's own set stayed in its copy

    assert [name for _, name in seen] == ["first", "second", "third"]
    assert len({ident for ident, _ in seen}) == 1


@pytest.mark.usefixtures("kept_threads")
def test_a_batch_of_several_calls_still_runs_them_side_by_side(thread_starts: list[str]) -> None:
    together = threading.Barrier(3, timeout=5)

    def call(spec: CallSpec) -> CallResult:
        together.wait()
        return _ok(spec)

    result = _execute(call, calls=3)

    assert result.succeeded == 3
    assert not any(name.startswith("hangar-lone-call") for name in thread_starts)


@pytest.mark.usefixtures("kept_threads")
def test_a_stop_ends_the_idle_kept_threads_and_the_next_call_starts_one() -> None:
    def kept() -> set[threading.Thread]:
        return {t for t in threading.enumerate() if t.name.startswith("hangar-lone-call")}

    before = kept()
    assert _execute(_ok).success is True
    assert len(kept() - before) == 1

    executor_mod.release_idle_lone_call_threads()

    assert kept() - before == set()
    assert _execute(_ok).success is True
