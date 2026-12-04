"""Concurrent publishers and the dispatch checkpoint (#2357), as scenarios every backend runs.

`EventBus` used to find the positions it had just written by re-reading the
first `len(events)` rows after the mark. Two publishers that read the same mark
both took the same rows, so the mark ended below the last delivered event and
stayed there for the rest of the run, and the next start's sweep re-delivered
what handlers had already seen. It could also move past an event another
publisher had appended and not yet delivered: if that publisher died, the sweep
skipped the event.

Each scenario takes a store and a way to open the checkpoint again, the way a
new process would, so the unit tests run them on the in-memory and SQLite stores
and `tests/integration/test_dispatch_checkpoint_on_one_postgres.py` runs them on
a real PostgreSQL server.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from mcp_hangar.domain.contracts.dispatch_checkpoint import IDispatchCheckpoint
from mcp_hangar.domain.contracts.event_bus import HandlerKind
from mcp_hangar.domain.contracts.event_store import IEventStore
from mcp_hangar.domain.events import DomainEvent, ToolInvocationCompleted
from mcp_hangar.infrastructure.event_bus import EventBus
from mcp_hangar.stream_ids import MCP_SERVER

CheckpointFactory = Callable[[], IDispatchCheckpoint]


class _ThreadDied(BaseException):
    """What a publisher's thread dying mid-delivery looks like to the bus.

    A `BaseException`, so the bus's handler barrier (which catches `Exception`)
    does not swallow it and the publisher never reaches its own mark.
    """


class _ReadTogether(IDispatchCheckpoint):
    """A checkpoint whose readers wait for one another, so they all read the same mark.

    This makes the old race deterministic: both publishers read the mark before
    either advances it. A bus that does not read the mark while publishing just
    finds the barrier broken after a short wait and carries on.
    """

    def __init__(self, inner: IDispatchCheckpoint, parties: int) -> None:
        self._inner = inner
        self._barrier = threading.Barrier(parties)

    def read(self) -> int:
        value = self._inner.read()
        try:
            self._barrier.wait(timeout=2)
        except threading.BrokenBarrierError:
            pass
        return value

    def advance(self, position: int) -> None:
        self._inner.advance(position)


def _event(tag: str) -> ToolInvocationCompleted:
    return ToolInvocationCompleted(mcp_server_id="math", tool_name=tag, duration_ms=1.0)


def _head(store: IEventStore) -> int:
    return max((position for position, _, _ in store.read_all(from_position=0, limit=1_000_000)), default=0)


def _restart(store: IEventStore, checkpoints: CheckpointFactory) -> list[str]:
    """Start a new bus over the same log and mark, sweep, and return what it re-delivered."""
    redelivered: list[DomainEvent] = []
    bus = EventBus(event_store=store, dispatch_checkpoint=checkpoints())
    bus.subscribe_to_all(redelivered.append, kind=HandlerKind.EFFECT)
    bus.dispatch_pending()
    return [getattr(event, "tool_name", "") for event in redelivered]


def _run(targets: list[Callable[[], None]]) -> list[BaseException]:
    errors: list[BaseException] = []

    def guarded(target: Callable[[], None]) -> None:
        try:
            target()
        except BaseException as e:  # noqa: BLE001 -- collected and asserted on by the caller
            errors.append(e)

    threads = [threading.Thread(target=guarded, args=(target,)) for target in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return errors


def publishers_that_read_the_same_mark_leave_it_at_the_head(store: IEventStore, checkpoints: CheckpointFactory) -> None:
    checkpoint = checkpoints()
    bus = EventBus(event_store=store, dispatch_checkpoint=_ReadTogether(checkpoint, parties=2))

    def publish(i: int) -> None:
        bus.publish_aggregate_events(MCP_SERVER, f"together-{i}", [_event(f"together-{i}")])

    errors = _run([lambda i=i: publish(i) for i in range(2)])

    assert errors == []
    assert checkpoint.read() == _head(store), "the mark must end at the last event delivered"
    assert _restart(store, checkpoints) == [], "a restart must not re-deliver what was already delivered"


def many_concurrent_publishers_leave_the_mark_at_the_head(store: IEventStore, checkpoints: CheckpointFactory) -> None:
    checkpoint = checkpoints()
    bus = EventBus(event_store=store, dispatch_checkpoint=checkpoint)

    def publish(worker: int) -> None:
        for i in range(25):
            batch = [_event(f"w{worker}-{i}-{n}") for n in range(1 + i % 3)]
            bus.publish_aggregate_events(MCP_SERVER, f"worker-{worker}", batch)

    errors = _run([lambda w=w: publish(w) for w in range(8)])

    assert errors == []
    assert checkpoint.read() == _head(store)
    assert _restart(store, checkpoints) == []


def a_publisher_that_dies_mid_delivery_is_redelivered(store: IEventStore, checkpoints: CheckpointFactory) -> None:
    """A later publisher finishing first must not mark an earlier one's undelivered event."""
    checkpoint = checkpoints()
    bus = EventBus(event_store=store, dispatch_checkpoint=checkpoint)
    delivering = threading.Event()
    later_done = threading.Event()

    def handler(event: DomainEvent) -> None:
        if getattr(event, "tool_name", "") == "dies":
            delivering.set()
            later_done.wait(timeout=10)
            raise _ThreadDied

    bus.subscribe_to_all(handler, kind=HandlerKind.EFFECT)
    errors: list[BaseException] = []

    def earlier() -> None:
        try:
            bus.publish_aggregate_events(MCP_SERVER, "earlier", [_event("dies")])
        except _ThreadDied as e:
            errors.append(e)

    thread = threading.Thread(target=earlier)
    thread.start()
    assert delivering.wait(timeout=10), "the earlier publisher never reached its handler"
    bus.publish_aggregate_events(MCP_SERVER, "later", [_event("survives")])
    later_done.set()
    thread.join(timeout=10)

    assert len(errors) == 1, "the earlier publisher should have died in its handler"
    assert "dies" in _restart(store, checkpoints), "an event whose delivery never finished must be swept, not skipped"


def a_failed_append_does_not_hold_the_mark_back(store: IEventStore, checkpoints: CheckpointFactory) -> None:
    """A publisher whose append raises takes no position, so it must not pin the mark."""
    checkpoint = checkpoints()
    bus = EventBus(event_store=store, dispatch_checkpoint=checkpoint)

    def broken(name: str) -> Callable[..., object]:
        original = getattr(store, name)

        def call(stream_id: str, *args: object, **kwargs: object) -> object:
            if stream_id.endswith(":broken"):
                raise RuntimeError("the store is down for this stream")
            return original(stream_id, *args, **kwargs)

        return call

    # Whichever append the bus uses, the broken stream's one fails.
    for name in ("append", "append_at_end", "append_with_positions"):
        if hasattr(store, name):
            setattr(store, name, broken(name))

    seen: list[DomainEvent] = []
    bus.subscribe_to_all(seen.append, kind=HandlerKind.EFFECT)

    def publish(stream: str, count: int) -> None:
        for i in range(count):
            bus.publish_aggregate_events(MCP_SERVER, stream, [_event(f"{stream}-{i}")])

    errors = _run([lambda: publish("broken", 10), lambda: publish("good-a", 10), lambda: publish("good-b", 10)])

    assert errors == []
    assert len(seen) == 30, "a batch the store did not take is still delivered"
    assert checkpoint.read() == _head(store)
    assert _restart(store, checkpoints) == []


def a_publish_before_the_sweep_does_not_carry_the_mark_over_leftovers(
    store: IEventStore, checkpoints: CheckpointFactory
) -> None:
    """A previous run's undelivered rows are still swept when something publishes first."""
    # The crash: appended, never delivered.
    store.append_at_end("mcp_server:crashed", [_event("left-1"), _event("left-2")])
    bus = EventBus(event_store=store, dispatch_checkpoint=checkpoints())
    seen: list[DomainEvent] = []
    bus.subscribe_to_all(seen.append, kind=HandlerKind.EFFECT)

    bus.publish_aggregate_events(MCP_SERVER, "fresh", [_event("fresh")])
    bus.dispatch_pending()

    delivered = [getattr(event, "tool_name", "") for event in seen]
    # The fresh event may come round again in the sweep, which at-least-once allows.
    assert {"left-1", "left-2"} <= set(delivered), "a previous run's leftovers must be swept, not skipped"
    assert checkpoints().read() == _head(store)
    assert _restart(store, checkpoints) == []


SCENARIOS = [
    publishers_that_read_the_same_mark_leave_it_at_the_head,
    many_concurrent_publishers_leave_the_mark_at_the_head,
    a_publisher_that_dies_mid_delivery_is_redelivered,
    a_failed_append_does_not_hold_the_mark_back,
    a_publish_before_the_sweep_does_not_carry_the_mark_over_leftovers,
]
