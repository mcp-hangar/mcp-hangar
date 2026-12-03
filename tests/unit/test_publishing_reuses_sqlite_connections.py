"""Publishing a batch opens no SQLite connection once the store is warm (#2346).

`EventBus.publish_to_stream` appends to the event store and then moves the
dispatch checkpoint: an append, a checkpoint read, a read of the positions just
appended and a checkpoint advance. A file-backed `SQLiteEventStore` and
`SqliteDispatchCheckpoint` opened a new connection for each of the four, so a
front-door `tools/call`, which publishes two batches, opened eight (#2311).

Each now keeps one connection for its whole life, used under its lock from
whichever thread publishes. A call's batch runs on a thread started for that
call, so a connection per thread would still open one per call; the tests
publish from fresh threads on purpose.

What must not change, and is pinned here:

* every event is stored once, in the order it was published, under concurrent
  publishers on threads and on asyncio's executor;
* every event is delivered once and the checkpoint only moves forward;
* the rows and the checkpoint survive a close and a reopen, and the startup
  sweep then has nothing to deliver;
* a write that fails, with any exception, leaves no transaction open, so the
  database is not left locked for the next writer;
* a reused connection sees what another connection committed in the meantime;
* `close()` releases the connections and their file descriptors.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mcp_hangar.domain.contracts.event_bus import HandlerKind
from mcp_hangar.domain.events import DomainEvent, ToolInvocationCompleted
from mcp_hangar.infrastructure import event_bus as event_bus_module
from mcp_hangar.infrastructure.event_bus import APPEND_AT_END, EventBus
from mcp_hangar.infrastructure.persistence import SqliteDispatchCheckpoint, SQLiteEventStore
from mcp_hangar.infrastructure.persistence.event_serializer import EventSerializer

THREADS = 6
ASYNC_TASKS = 6
BATCHES_EACH = 15
STREAMS = ("tool_invocation:shared", "batch:shared", "tool_invocation:other")


def _event(writer: str, n: int) -> ToolInvocationCompleted:
    """The `n`th event one writer publishes; the writer and `n` travel in the event itself."""
    return ToolInvocationCompleted(mcp_server_id=writer, tool_name=f"t{n}", duration_ms=float(n))


class _Wired:
    """A bus over a file store and a file checkpoint, as bootstrap wires them, with a recording handler."""

    def __init__(self, db: Path) -> None:
        self.store = SQLiteEventStore(db)
        self.checkpoint = SqliteDispatchCheckpoint(db)
        self.bus = EventBus(event_store=self.store, dispatch_checkpoint=self.checkpoint)
        self.delivered: list[DomainEvent] = []
        self._lock = threading.Lock()
        self.bus.subscribe_to_all(self._record, kind=HandlerKind.EFFECT)

    def _record(self, event: DomainEvent) -> None:
        with self._lock:
            self.delivered.append(event)

    def close(self) -> None:
        self.checkpoint.close()
        self.store.close()


@pytest.fixture
def wired(tmp_path: Path) -> Iterator[_Wired]:
    w = _Wired(tmp_path / "events.db")
    try:
        yield w
    finally:
        w.close()


@pytest.fixture
def connects(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every `sqlite3.connect` made from now on, by the thread that made it."""
    made: list[str] = []
    real = sqlite3.connect

    def counting(*args, **kwargs):  # type: ignore[no-untyped-def]
        made.append(threading.current_thread().name)
        return real(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", counting)
    return made


@pytest.fixture
def warnings_logged(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    """What the bus logs at warning or error: an append or checkpoint failure it swallowed."""
    logged: list[tuple[str, dict]] = []
    real = event_bus_module.logger

    class _Recording:
        def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
            method = getattr(real, name)
            if name not in ("warning", "error", "exception"):
                return method

            def record(event: str, *args, **kwargs):  # type: ignore[no-untyped-def]
                logged.append((event, kwargs))
                return method(event, *args, **kwargs)

            return record

    monkeypatch.setattr(event_bus_module, "logger", _Recording())
    return logged


def _on_fresh_thread(target: Callable[[], None]) -> None:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            target()
        except BaseException as e:  # noqa: BLE001 -- surfaced to the test below
            errors.append(e)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(timeout=60)
    assert not thread.is_alive(), "the publish hung"
    assert not errors, errors


def _fd_count(under: Path) -> int:
    """Open file descriptors: on Linux exactly those on files under *under*, elsewhere all of them."""
    proc = Path(f"/proc/{os.getpid()}/fd")
    if proc.is_dir():
        held = 0
        for fd in os.listdir(proc):
            try:
                held += os.readlink(proc / fd).startswith(str(under))
            except OSError:
                continue
        return held
    if os.path.isdir("/dev/fd"):
        return len(os.listdir("/dev/fd"))
    pytest.skip("no fd listing on this platform")


def _rows(db: Path) -> list[tuple[int, str, int, str]]:
    """Every stored row, read through a connection of the test's own."""
    conn = sqlite3.connect(db)
    try:
        return conn.execute(
            "SELECT global_position, stream_id, stream_version, data FROM events ORDER BY global_position"
        ).fetchall()
    finally:
        conn.close()


def _as_events(rows: list[tuple[int, str, int, str]]) -> list[tuple[int, str, DomainEvent]]:
    """Rows from `_rows` as `read_all` yields them."""
    serializer = EventSerializer()
    return [(p, s, serializer.deserialize("ToolInvocationCompleted", data)) for p, s, _v, data in rows]


class TestAWarmStoreOpensNoConnection:
    def test_publishing_from_new_threads_and_the_event_loop_opens_none(
        self, wired: _Wired, connects: list[str]
    ) -> None:
        wired.bus.publish_to_stream(STREAMS[0], [_event("warm", 0)], APPEND_AT_END)
        connects.clear()

        wired.bus.publish_to_stream(STREAMS[0], [_event("main", 1)], APPEND_AT_END)
        for n in range(3):
            # A thread of its own per publish, as a front-door call's batch runs today.
            _on_fresh_thread(lambda n=n: wired.bus.publish_to_stream(STREAMS[1], [_event("t", n)], APPEND_AT_END))

        async def from_the_loop() -> None:
            for n in range(3):
                await asyncio.to_thread(wired.bus.publish_to_stream, STREAMS[2], [_event("a", n)], APPEND_AT_END)

        asyncio.run(from_the_loop())

        assert connects == [], f"{len(connects)} connections opened by 7 warm publishes: {Counter(connects)}"
        assert len(wired.delivered) == 8
        assert wired.checkpoint.read() == wired.store.get_event_count() == 8

    def test_the_reads_around_a_publish_open_none(self, wired: _Wired, connects: list[str]) -> None:
        wired.bus.publish_to_stream(STREAMS[0], [_event("warm", 0)], APPEND_AT_END)
        connects.clear()

        def reads() -> None:
            wired.store.read_stream(STREAMS[0])
            list(wired.store.read_all())
            wired.store.get_stream_version(STREAMS[0])
            wired.checkpoint.read()

        _on_fresh_thread(reads)
        assert connects == []


class TestNothingChangesUnderConcurrency:
    def test_every_event_is_stored_and_delivered_once_in_order(
        self, wired: _Wired, warnings_logged: list[tuple[str, dict]], tmp_path: Path
    ) -> None:
        previous = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        sent: list[ToolInvocationCompleted] = []
        sent_lock = threading.Lock()
        marks: list[int] = []
        stop = threading.Event()

        def publisher(writer: str, stream: str) -> None:
            for n in range(BATCHES_EACH):
                batch = [_event(writer, 2 * n), _event(writer, 2 * n + 1)]
                with sent_lock:
                    sent.extend(batch)
                wired.bus.publish_to_stream(stream, batch, APPEND_AT_END)

        def watch_the_mark() -> None:
            while not stop.is_set():
                marks.append(wired.checkpoint.read())

        async def on_the_loop() -> None:
            await asyncio.gather(
                *(asyncio.to_thread(publisher, f"async-{i}", STREAMS[i % len(STREAMS)]) for i in range(ASYNC_TASKS))
            )

        watcher = threading.Thread(target=watch_the_mark)
        threads = [
            threading.Thread(target=publisher, args=(f"thread-{i}", STREAMS[i % len(STREAMS)])) for i in range(THREADS)
        ]
        loop_thread = threading.Thread(target=lambda: asyncio.run(on_the_loop()))
        try:
            watcher.start()
            for thread in (*threads, loop_thread):
                thread.start()
            for thread in (*threads, loop_thread):
                thread.join(timeout=120)
            assert not any(t.is_alive() for t in (*threads, loop_thread)), "a publisher hung"
        finally:
            stop.set()
            watcher.join(timeout=30)
            sys.setswitchinterval(previous)

        assert warnings_logged == [], "an append or a checkpoint advance failed and was swallowed"
        total = (THREADS + ASYNC_TASKS) * BATCHES_EACH * 2
        assert len(sent) == total

        rows = _rows(tmp_path / "events.db")
        assert len(rows) == total
        assert [r[0] for r in rows] == sorted(r[0] for r in rows)
        serializer = EventSerializer()
        stored = [serializer.deserialize("ToolInvocationCompleted", r[3]) for r in rows]
        assert sorted(e.event_id for e in stored) == sorted(e.event_id for e in sent), "each event stored once"

        for stream in STREAMS:
            versions = [r[2] for r in rows if r[1] == stream]
            assert versions == list(range(len(versions))), f"{stream}: versions not contiguous in global order"
        # Each writer's events sit in the store in the order it published them,
        # and a batch's two events are adjacent in its stream.
        per_writer: dict[str, list[int]] = {}
        for event in stored:
            per_writer.setdefault(event.mcp_server_id, []).append(int(event.duration_ms))
        for writer, ns in per_writer.items():
            assert ns == list(range(2 * BATCHES_EACH)), f"{writer} out of order: {ns}"
        for stream in STREAMS:
            in_stream = [
                (e.mcp_server_id, int(e.duration_ms)) for e, r in zip(stored, rows, strict=True) if r[1] == stream
            ]
            for i in range(0, len(in_stream), 2):
                (w0, n0), (w1, n1) = in_stream[i], in_stream[i + 1]
                assert w0 == w1 and n1 == n0 + 1 and n0 % 2 == 0, f"{stream}: a batch was split at {i}"

        assert Counter(e.event_id for e in wired.delivered) == Counter(e.event_id for e in sent), "delivered once"
        # The mark only moves forward and never past what is stored. It may end
        # behind the last row: each publish advances it over the `appended`
        # rows after the mark it read, and two publishers that read the same
        # mark move it once. That is `_advance_dispatch_checkpoint`'s stated
        # behaviour, unchanged here; the next sweep re-delivers the rest.
        assert marks == sorted(marks), "the checkpoint moved backwards"
        assert 0 < wired.checkpoint.read() <= rows[-1][0]


class TestARestart:
    def test_rows_and_checkpoint_survive_and_the_sweep_has_nothing_to_deliver(self, tmp_path: Path) -> None:
        db = tmp_path / "events.db"
        first = _Wired(db)
        for n in range(4):
            first.bus.publish_to_stream(
                STREAMS[n % 2], [_event("before", 2 * n), _event("before", 2 * n + 1)], APPEND_AT_END
            )
        rows_before = _rows(db)
        mark_before = first.checkpoint.read()
        first.close()

        second = _Wired(db)
        try:
            assert [(p, s, type(e).__name__, e.event_id) for p, s, e in second.store.read_all()] == [
                (p, s, "ToolInvocationCompleted", e.event_id) for p, s, e in _as_events(rows_before)
            ]
            assert second.checkpoint.read() == mark_before == rows_before[-1][0]
            assert second.bus.dispatch_pending() == 0
            assert second.delivered == []

            second.bus.publish_to_stream(STREAMS[0], [_event("after", 0)], APPEND_AT_END)
            rows_after = _rows(db)
            assert rows_after[:-1] == rows_before
            assert rows_after[-1][0] > rows_before[-1][0]
            assert rows_after[-1][2] == 4, "the stream's version carries on from where the first process left it"
            assert second.checkpoint.read() == rows_after[-1][0]
        finally:
            second.close()


class _Abort(BaseException):
    """Not an `Exception`: the store's `except` clauses do not see it."""


class TestAFailedWriteLeavesTheDatabaseUnlocked:
    @pytest.mark.parametrize("error", [RuntimeError("serializer broke"), _Abort()], ids=["exception", "base-exception"])
    def test_another_writer_gets_in_straight_away(
        self, wired: _Wired, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException
    ) -> None:
        wired.store.append_at_end(STREAMS[0], [_event("ok", 0)])
        calls = {"n": 0}
        real = wired.store._serializer.serialize

        def fail_on_the_second(event: DomainEvent) -> tuple[str, str]:
            calls["n"] += 1
            if calls["n"] == 2:
                raise error
            return real(event)

        monkeypatch.setattr(wired.store._serializer, "serialize", fail_on_the_second)
        with pytest.raises(type(error)):
            wired.store.append_at_end(STREAMS[0], [_event("lost", 0), _event("lost", 1)])
        monkeypatch.setattr(wired.store._serializer, "serialize", real)

        # Another connection, as another process would have, with no patience.
        other = sqlite3.connect(tmp_path / "events.db", timeout=0.1)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
        finally:
            other.close()
        assert [e.mcp_server_id for e in wired.store.read_stream(STREAMS[0])] == ["ok"], "half a batch was kept"
        assert wired.store.append_at_end(STREAMS[0], [_event("next", 0)]) == 1


class TestAReusedConnectionIsNotStale:
    def test_it_sees_what_another_connection_committed(self, wired: _Wired, tmp_path: Path) -> None:
        db = tmp_path / "events.db"
        wired.bus.publish_to_stream(STREAMS[0], [_event("warm", 0)], APPEND_AT_END)
        assert wired.store.get_event_count() == 1

        peer = _Wired(db)
        try:
            peer.bus.publish_to_stream(STREAMS[0], [_event("peer", 0)], APPEND_AT_END)
            assert wired.store.get_event_count() == 2
            assert [e.mcp_server_id for e in wired.store.read_stream(STREAMS[0])] == ["warm", "peer"]
            assert wired.checkpoint.read() == 2
            assert wired.store.append_at_end(STREAMS[0], [_event("warm", 1)]) == 2
            assert peer.store.get_stream_version(STREAMS[0]) == 2
        finally:
            peer.close()


class TestClose:
    def test_close_releases_the_connections_and_their_files(self, tmp_path: Path) -> None:
        before = _fd_count(tmp_path)
        w = _Wired(tmp_path / "events.db")
        w.bus.publish_to_stream(STREAMS[0], [_event("x", 0)], APPEND_AT_END)
        assert _fd_count(tmp_path) > before, "precondition: the open store holds files"

        w.close()
        assert _fd_count(tmp_path) == before

        with pytest.raises(sqlite3.ProgrammingError):
            w.store.read_stream(STREAMS[0])
        with pytest.raises(sqlite3.ProgrammingError):
            w.store.append_at_end(STREAMS[0], [_event("x", 1)])
        with pytest.raises(sqlite3.ProgrammingError):
            w.checkpoint.read()
        with pytest.raises(sqlite3.ProgrammingError):
            w.checkpoint.advance(5)
        w.close()  # idempotent

    def test_an_in_memory_store_closes_too(self) -> None:
        store = SQLiteEventStore(":memory:")
        store.append_at_end(STREAMS[0], [_event("x", 0)])
        store.close()
        with pytest.raises(sqlite3.ProgrammingError):
            store.get_event_count()


class TestBootstrapClosesThem:
    """Shutdown closes the store and the checkpoint bootstrap built, on both configuration paths."""

    @pytest.mark.parametrize("path", ["event_store", "persistence_backend"])
    def test_shutdown_closes_the_store_and_the_checkpoint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
    ) -> None:
        from unittest.mock import MagicMock

        from mcp_hangar.infrastructure.persistence.backends.sqlite import SqliteBackend
        from mcp_hangar.server.bootstrap import composition
        from mcp_hangar.server.bootstrap.event_store import init_event_store

        # This test's closers only: the list is process-wide, and running
        # another test's would close what that test may still use.
        monkeypatch.setattr(composition, "_closers", [])
        backend = SqliteBackend({"data_dir": str(tmp_path)}) if path == "persistence_backend" else None
        monkeypatch.setattr(composition, "_persistence_backend", backend)

        runtime = MagicMock()
        init_event_store(runtime, {"event_store": {"driver": "sqlite", "path": str(tmp_path / "events.db")}})
        store = runtime.event_bus.set_event_store.call_args[0][0]
        checkpoint = runtime.event_bus.set_dispatch_checkpoint.call_args[0][0]
        assert isinstance(store, SQLiteEventStore)
        assert isinstance(checkpoint, SqliteDispatchCheckpoint)
        store.append_at_end(STREAMS[0], [_event("x", 0)])
        assert checkpoint.read() == 0

        composition.close_what_bootstrap_started()

        with pytest.raises(sqlite3.ProgrammingError):
            store.get_event_count()
        with pytest.raises(sqlite3.ProgrammingError):
            checkpoint.read()
