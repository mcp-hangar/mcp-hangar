"""Two instances on one SQLite log: B's delivery of A's event links to A's trace (#1288).

A tailed event used to start a root trace that said nothing about the operation
on the peer that produced it. The append now keeps that operation's
`traceparent` in the row's `metadata`, and the tailer's delivery span links to
it (ADR-029 s8). These tests drive real buses, stores and tailers over one
database file, and read spans from a real SDK exporter.

The PostgreSQL counterpart is `test_two_replicas_share_one_log.py`.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import mcp_hangar.domain.events.producer as producer
from mcp_hangar.application.services.event_tailer import EventTailer
from mcp_hangar.domain.contracts.event_bus import HandlerKind
from mcp_hangar.domain.events import DomainEvent
from mcp_hangar.infrastructure import event_bus as event_bus_module
from mcp_hangar.infrastructure.event_bus import APPEND_AT_END, EventBus
from mcp_hangar.infrastructure.persistence.sqlite_event_store import SQLiteEventStore
from mcp_hangar.observability.tracing import _TextFreeTracer

STREAM = "mcp_server:math"
DELIVERY = "event.publish._PeerThingHappened"
#: Only in the event's payload; it must not reach `metadata`.
PAYLOAD_MARKER = "payload-marker"


@dataclass
class _PeerThingHappened(DomainEvent):
    thing: str = PAYLOAD_MARKER
    #: A caller's id, which must never be taken for a trace parent.
    correlation_id: str = "0af7651916cd43dd8448eb211c80319c"


class _Traces:
    def __init__(self, tracer: Any, exporter: InMemorySpanExporter) -> None:
        self.tracer = tracer
        self._exporter = exporter

    def named(self, name: str) -> list[Any]:
        return [span for span in self._exporter.get_finished_spans() if span.name == name]

    def clear(self) -> None:
        self._exporter.clear()


@pytest.fixture
def traces(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Traces]:
    """A local provider behind the production tracer wrapper, never registered globally."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = _TextFreeTracer(provider.get_tracer("test-1288"))
    monkeypatch.setattr(event_bus_module, "get_tracer", lambda name: tracer)
    yield _Traces(tracer, exporter)


class _Instance:
    """One gateway: its own bus, connection, tailer and identity over the shared file."""

    def __init__(self, name: str, db: Path) -> None:
        self.name = name
        self.view: list[DomainEvent] = []
        self.effects: list[DomainEvent] = []
        self.store = SQLiteEventStore(db)
        self.bus = EventBus(event_store=self.store)
        self.bus.subscribe(_PeerThingHappened, self.view.append, kind=HandlerKind.PROJECTION)
        self.bus.subscribe(_PeerThingHappened, self.effects.append, kind=HandlerKind.EFFECT)
        self.tailer = EventTailer(self.store, self.bus, name)

    def publish(self, monkeypatch: pytest.MonkeyPatch, count: int = 1) -> list[DomainEvent]:
        with monkeypatch.context() as patch:
            patch.setattr(producer, "_instance_id", self.name)
            events: list[DomainEvent] = [_PeerThingHappened() for _ in range(count)]
        self.bus.publish_to_stream(STREAM, events, APPEND_AT_END)
        return events


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "events.db"


@pytest.fixture
def instances(db: Path) -> Iterator[tuple[_Instance, _Instance]]:
    a, b = _Instance("gateway-a", db), _Instance("gateway-b", db)
    yield a, b
    a.store.close()
    b.store.close()


def _rows(db: Path) -> list[tuple[str, str | None]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT data, metadata FROM events ORDER BY global_position").fetchall()
    finally:
        conn.close()


def _set_metadata(db: Path, metadata: str | None) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE events SET metadata = ?", (metadata,))
        conn.commit()
    finally:
        conn.close()


def test_the_peers_delivery_links_to_the_operation_and_is_not_its_child(traces, instances, db, monkeypatch) -> None:
    a, b = instances
    start = b.tailer.cursor

    with traces.tracer.start_as_current_span("operation") as operation:
        [event] = a.publish(monkeypatch)
    [append] = traces.named("event_store.append")
    assert append.parent.span_id == operation.get_span_context().span_id
    traces.clear()

    # A span open on the tailing side is not a parent either.
    with traces.tracer.start_as_current_span("something-else"):
        assert b.tailer.tick() == 1

    [delivery] = traces.named(DELIVERY)
    [link] = delivery.links
    assert link.context.trace_id == operation.get_span_context().trace_id
    assert link.context.span_id == append.context.span_id
    assert delivery.parent is None
    assert delivery.context.trace_id != operation.get_span_context().trace_id
    assert f"{delivery.context.trace_id:032x}" != event.correlation_id
    assert delivery.attributes["hangar.event.id"] == event.event_id
    assert delivery.attributes["hangar.event.producer"] == "gateway-a"
    assert delivery.attributes["hangar.event.delivery_mode"] == "tailed"

    # Delivery itself is what it was: the projection ran, the effect did not,
    # nothing was appended, and the cursor moved past the event.
    assert [seen.event_id for seen in b.view] == [event.event_id]
    assert b.effects == []
    assert traces.named("event_store.append") == []
    assert len(_rows(db)) == 1
    assert b.tailer.cursor != start


def test_a_batch_gives_one_span_with_one_link_per_event_and_an_empty_tick_none(traces, instances, monkeypatch) -> None:
    a, b = instances
    with traces.tracer.start_as_current_span("operation"):
        events = a.publish(monkeypatch, count=3)
    traces.clear()

    b.tailer.tick()

    deliveries = traces.named(DELIVERY)
    assert [span.attributes["hangar.event.id"] for span in deliveries] == [event.event_id for event in events]
    assert [len(span.links) for span in deliveries] == [1, 1, 1]
    assert len({span.context.trace_id for span in deliveries}) == 3

    traces.clear()
    assert b.tailer.tick() == 0
    # The producer reads the rows as well and skips them as its own.
    assert a.tailer.tick() == 0
    assert traces._exporter.get_finished_spans() == ()


def test_metadata_holds_the_origin_only_and_data_is_unchanged(traces, instances, db, monkeypatch) -> None:
    a, _b = instances
    with traces.tracer.start_as_current_span("operation"):
        [event] = a.publish(monkeypatch)
    [append] = traces.named("event_store.append")

    [(data, metadata)] = _rows(db)
    traceparent = (
        f"00-{append.context.trace_id:032x}-{append.context.span_id:016x}-{int(append.context.trace_flags):02x}"
    )
    assert json.loads(metadata) == {"origin": {"traceparent": traceparent, "producer": "gateway-a"}}
    assert data == a.store._serializer.serialize(event)[1]


def test_an_append_with_no_span_stores_no_origin(db) -> None:
    store = SQLiteEventStore(db)
    store.append(STREAM, [_PeerThingHappened()], expected_version=-1)
    store.close()

    [(_data, metadata)] = _rows(db)
    assert metadata is None


@pytest.mark.parametrize(
    "metadata",
    [
        pytest.param(None, id="legacy-null"),
        pytest.param("", id="empty"),
        pytest.param("not json", id="not-json"),
        pytest.param("[" * 900, id="deeply-nested"),
        pytest.param('["origin"]', id="not-an-object"),
        pytest.param('{"origin": "00"}', id="origin-not-an-object"),
        pytest.param('{"origin": {"producer": "gateway-a"}}', id="no-traceparent"),
        pytest.param('{"origin": {"traceparent": 7}}', id="traceparent-not-text"),
        pytest.param('{"origin": {"traceparent": "0af7651916cd43dd8448eb211c80319c"}}', id="bare-trace-id"),
        pytest.param(json.dumps({"origin": {"traceparent": f"00-{'0' * 32}-{'0' * 16}-01"}}), id="all-zero-ids"),
        pytest.param(
            json.dumps({"origin": {"traceparent": f"00-{'a' * 32}-{'b' * 16}-01", "pad": "x" * 2000}}), id="oversized"
        ),
    ],
)
def test_a_legacy_or_malformed_origin_loads_and_gives_no_link(traces, instances, db, monkeypatch, metadata) -> None:
    a, b = instances
    with traces.tracer.start_as_current_span("operation"):
        [event] = a.publish(monkeypatch)
    _set_metadata(db, metadata)
    traces.clear()

    assert b.tailer.tick() == 1

    [delivery] = traces.named(DELIVERY)
    assert delivery.links == ()
    assert delivery.parent is None
    assert b.view[0].to_dict() == event.to_dict()
    assert b.store.read_stream(STREAM)[0].to_dict() == event.to_dict()


def test_read_since_and_read_tail_return_the_same_events_and_cursor(traces, instances, monkeypatch) -> None:
    a, b = instances
    start = b.tailer.cursor
    with traces.tracer.start_as_current_span("operation"):
        a.publish(monkeypatch, count=3)

    plain, after_plain = b.store.read_since(start, limit=2)
    tailed, after_tailed = b.store.read_tail(start, limit=2)

    assert [(stream, event.event_id) for stream, event in plain] == [(t.stream_id, t.event.event_id) for t in tailed]
    assert after_plain == after_tailed
    assert len(b.store.read_tail(after_plain)[0]) == 1
    assert b.store.read_tail(b.store.tail_head()) == b.store.read_since(b.store.tail_head())
