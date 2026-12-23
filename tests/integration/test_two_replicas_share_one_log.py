"""Two replicas, one PostgreSQL: what A does, B learns; what A did, A keeps once.

The unit tests drive a tailer over an in-memory store, which proves the logic
and not the arrangement. This stands up two independent buses over two
independent stores against **one database** -- which is what three pods are --
and checks the property the whole of phase 2 exists for:

    an event produced on A is delivered once on A and once on B.

Not twice anywhere, and not zero times on B.

Opt-in, like the other `live` tests. See
`tests/integration/test_postgres_tail_does_not_skip.py` for the podman one-liner.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass

import pytest

from mcp_hangar.application.services.event_tailer import EventTailer
from mcp_hangar.domain.contracts.event_bus import HandlerKind
from mcp_hangar.domain.events import DomainEvent
from mcp_hangar.domain.events.producer import set_instance_id
from mcp_hangar.infrastructure.event_bus import EventBus
from mcp_hangar.infrastructure.persistence.backends.postgresql.event_store import PostgresEventStore

pytestmark = pytest.mark.live

DSN = os.environ.get("HANGAR_TEST_POSTGRES_DSN", "")

psycopg2 = pytest.importorskip("psycopg2", reason="the postgres extra is not installed")

if not DSN:
    pytest.skip("HANGAR_TEST_POSTGRES_DSN is not set", allow_module_level=True)


@dataclass
class _ThingHappened(DomainEvent):
    thing: str = "x"


class _DirectFactory:
    @contextmanager
    def get_connection(self):
        conn = psycopg2.connect(DSN)
        try:
            yield conn
        finally:
            conn.close()


class _Replica:
    """One gateway: its own bus, its own store handle, one shared database.

    The identity is **minted**, as it is in production -- `set_instance_id`
    takes a label and appends a per-process suffix, so a replica's identity is
    never the label it was given. Writing the harness the other way round, with
    the tailer told the label while events carried the minted id, produced a
    tailer that skipped nothing: it is worth knowing that the failure looks
    exactly like "the skip does not work" rather than like a mismatch.
    """

    def __init__(self, label: str, prefix: str) -> None:
        self.instance_id = set_instance_id(label)
        self.view: list[DomainEvent] = []
        self.exported: list[DomainEvent] = []

        self.store = PostgresEventStore(_DirectFactory(), table_prefix=prefix)
        self.store.initialize()
        self.bus = EventBus()
        self.bus.set_event_store(self.store)
        self.bus.subscribe(_ThingHappened, self.view.append, kind=HandlerKind.PROJECTION)
        self.bus.subscribe(_ThingHappened, self.exported.append, kind=HandlerKind.EFFECT)
        self.tailer = EventTailer(self.store, self.bus, self.instance_id)

    def publish(self, stream: str, thing: str) -> None:
        """Publish as this replica would: locally *and* into the shared log.

        The process identity is what an event picks up at construction, so it
        has to be this replica's for the duration. Two replicas in one process
        is the contrivance; everything else here is what production does.
        """
        import mcp_hangar.domain.events.producer as producer

        before = producer._instance_id
        producer._instance_id = self.instance_id
        try:
            self.bus.publish_to_stream(stream, [_ThingHappened(thing=thing)], -1)
        finally:
            producer._instance_id = before


@pytest.fixture
def replicas():
    prefix = "twonode_"
    with _DirectFactory().get_connection() as conn, conn.cursor() as cur:
        cur.execute(f"DROP TABLE IF EXISTS {prefix}events, {prefix}streams, {prefix}snapshots")
        conn.commit()
    # Constructed together, so both cursors start at the same empty head.
    yield _Replica("gateway-a", prefix), _Replica("gateway-b", prefix)
    with _DirectFactory().get_connection() as conn, conn.cursor() as cur:
        cur.execute(f"DROP TABLE IF EXISTS {prefix}events, {prefix}streams, {prefix}snapshots")
        conn.commit()


class TestOneEventReachesEachReplicaExactlyOnce:
    def test_the_producer_keeps_it_once_and_the_peer_gets_it_once(self, replicas) -> None:
        a, b = replicas

        a.publish("mcp_server:math", "started")
        a.tailer.tick()
        b.tailer.tick()

        assert len(a.view) == 1, "the producer applied its own event twice"
        assert len(b.view) == 1, "the peer did not see it, or saw it more than once"

    def test_polling_again_changes_nothing(self, replicas) -> None:
        a, b = replicas
        a.publish("mcp_server:math", "started")

        for _ in range(3):
            a.tailer.tick()
            b.tailer.tick()

        assert (len(a.view), len(b.view)) == (1, 1)

    def test_the_siem_receives_one_copy_per_event_across_the_fleet(self, replicas) -> None:
        # The property phase 2 is really about. Two replicas, two events, two
        # exports -- one per event, on the replica that produced it.
        a, b = replicas

        a.publish("mcp_server:math", "started")
        b.publish("mcp_server:weather", "started")
        a.tailer.tick()
        b.tailer.tick()

        assert len(a.exported) == 1
        assert len(b.exported) == 1
        assert [event.thing for event in a.exported] == ["started"]

    def test_both_replicas_end_with_the_same_view(self, replicas) -> None:
        # Which is the point of a projection: after the tail has caught up,
        # neither replica's answer depends on where the request landed.
        a, b = replicas

        a.publish("mcp_server:math", "from-a")
        b.publish("mcp_server:weather", "from-b")
        a.tailer.tick()
        b.tailer.tick()

        assert sorted(event.thing for event in a.view) == ["from-a", "from-b"]
        assert sorted(event.thing for event in b.view) == ["from-a", "from-b"]


class TestATailedEventIsNotWrittenBack:
    def test_the_log_does_not_grow_when_a_replica_applies_a_peers_event(self, replicas) -> None:
        # If applying a tailed event published it again, each replica would echo
        # the other's events and the log would grow without bound -- and every
        # replica would keep re-delivering the echoes.
        a, b = replicas
        a.publish("mcp_server:math", "started")
        a.tailer.tick()
        b.tailer.tick()

        with _DirectFactory().get_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM twonode_events")
            count = int(cur.fetchone()[0])
            conn.commit()

        assert count == 1


class TestAReplicaThatJoinsLate:
    def test_it_does_not_replay_the_history_of_the_cluster(self, replicas) -> None:
        # Its view comes from the snapshot plus the tail, so the tail must start
        # at the head. Replaying would apply everything that ever happened to
        # every pod that joins -- on every rollout.
        a, _b = replicas
        a.publish("mcp_server:math", "old news")

        late = _Replica("gateway-c", "twonode_")

        assert late.tailer.tick() == 0
        assert late.view == []

    def test_it_sees_everything_after_it_joined(self, replicas) -> None:
        a, _b = replicas
        a.publish("mcp_server:math", "old news")
        late = _Replica("gateway-c", "twonode_")

        a.publish("mcp_server:weather", "fresh news")
        late.tailer.tick()

        assert [event.thing for event in late.view] == ["fresh news"]


class TestATailedEventLinksToItsOrigin:
    """The origin survives JSONB and comes back from the watermark read (#1288)."""

    @pytest.fixture
    def exporter(self, monkeypatch):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

        from mcp_hangar.infrastructure import event_bus
        from mcp_hangar.observability.tracing import _TextFreeTracer

        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        tracer = _TextFreeTracer(provider.get_tracer("test-1288"))
        monkeypatch.setattr(event_bus, "get_tracer", lambda name: tracer)
        exporter.tracer = tracer
        return exporter

    @staticmethod
    def _delivery(exporter):
        [span] = [
            s for s in exporter.get_finished_spans() if s.attributes.get("hangar.event.delivery_mode") == "tailed"
        ]
        return span

    def test_the_peers_span_links_to_the_producers_trace(self, replicas, exporter) -> None:
        a, b = replicas
        with exporter.tracer.start_as_current_span("operation") as operation:
            a.publish("mcp_server:math", "started")

        assert b.tailer.tick() == 1

        delivery = self._delivery(exporter)
        [link] = delivery.links
        assert link.context.trace_id == operation.get_span_context().trace_id
        assert delivery.parent is None
        assert delivery.attributes["hangar.event.producer"] == a.instance_id
        assert (len(b.view), len(b.exported)) == (1, 0)

    @pytest.mark.parametrize("metadata", [None, "7", '"text"', "[]", '{"origin": {"traceparent": "nonsense"}}'])
    def test_a_legacy_or_malformed_origin_loads_and_gives_no_link(self, replicas, exporter, metadata) -> None:
        a, b = replicas
        with exporter.tracer.start_as_current_span("operation"):
            a.publish("mcp_server:math", "started")
        with _DirectFactory().get_connection() as conn, conn.cursor() as cur:
            # A new `xact_id` is not assigned by an UPDATE, so the tail still finds the row.
            cur.execute("UPDATE twonode_events SET metadata = %s", (metadata,))
            conn.commit()

        assert b.tailer.tick() == 1

        assert self._delivery(exporter).links == ()
        assert [event.thing for event in b.view] == ["started"]
