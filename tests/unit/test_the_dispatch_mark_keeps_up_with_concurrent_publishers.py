"""The dispatch checkpoint under concurrent publishers, on the in-memory and SQLite stores (#2357).

The scenarios live in `tests/_dispatch_checkpoint_scenarios.py`; the same ones
run against a real PostgreSQL server in
`tests/integration/test_dispatch_checkpoint_on_one_postgres.py`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mcp_hangar.domain.contracts.event_bus import HandlerKind
from mcp_hangar.domain.contracts.event_store import ConcurrencyError, IEventStore
from mcp_hangar.domain.events import DomainEvent, ToolInvocationCompleted
from mcp_hangar.infrastructure.event_bus import EventBus
from mcp_hangar.infrastructure.persistence import (
    InMemoryDispatchCheckpoint,
    InMemoryEventStore,
    SqliteDispatchCheckpoint,
)
from mcp_hangar.infrastructure.persistence.sqlite_event_store import SQLiteEventStore
from mcp_hangar.stream_ids import MCP_SERVER
from tests._dispatch_checkpoint_scenarios import SCENARIOS, CheckpointFactory

Backend = tuple[IEventStore, CheckpointFactory]


def _in_memory(_tmp_path: Path) -> Backend:
    checkpoint = InMemoryDispatchCheckpoint()
    return InMemoryEventStore(), lambda: checkpoint


def _sqlite(tmp_path: Path) -> Backend:
    db = tmp_path / "events.db"
    return SQLiteEventStore(db), lambda: SqliteDispatchCheckpoint(db)


BACKENDS: dict[str, Callable[[Path], Backend]] = {"in_memory": _in_memory, "sqlite": _sqlite}


@pytest.fixture(params=sorted(BACKENDS))
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Backend]:
    store, checkpoints = BACKENDS[request.param](tmp_path)
    yield store, checkpoints
    close = getattr(store, "close", None)
    if close is not None:
        close()


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.__name__)
def test_scenario(scenario: Callable[[IEventStore, CheckpointFactory], None], backend: Backend) -> None:
    scenario(*backend)


def _event(tag: str) -> ToolInvocationCompleted:
    return ToolInvocationCompleted(mcp_server_id="math", tool_name=tag, duration_ms=1.0)


class TestAppendWithPositions:
    def test_it_returns_the_positions_the_log_holds_the_batch_at(self, backend: Backend) -> None:
        store, _ = backend
        store.append_at_end("mcp_server:other", [_event("before")])

        result = store.append_with_positions("mcp_server:math", [_event("a"), _event("b")], None)

        assert result.version == 1
        logged = [position for position, stream, _ in store.read_all() if stream == "mcp_server:math"]
        assert result.positions == tuple(logged)

    def test_an_expected_version_is_still_checked(self, backend: Backend) -> None:
        store, _ = backend
        store.append_with_positions("mcp_server:math", [_event("a")], -1)

        with pytest.raises(ConcurrencyError):
            store.append_with_positions("mcp_server:math", [_event("b")], -1)

        result = store.append_with_positions("mcp_server:math", [_event("b")], 0)
        assert result.version == 1


class _PositionsUnknown(InMemoryEventStore):
    """A store written before `append_with_positions` existed: it inherits the default."""

    def append_with_positions(self, stream_id: str, events: list[DomainEvent], expected_version: int | None):  # type: ignore[no-untyped-def]
        return IEventStore.append_with_positions(self, stream_id, events, expected_version)


class TestAStoreThatCannotSayWhereItWrote:
    def test_the_default_reports_the_version_and_no_positions(self) -> None:
        # Imported here so that the scenarios above still run, and fail on their
        # assertions, against a tree without the fix.
        from mcp_hangar.domain.contracts.event_store import AppendResult

        result = _PositionsUnknown().append_with_positions("mcp_server:math", [_event("a")], None)
        assert result == AppendResult(version=0, positions=None)

    def test_the_bus_still_advances_the_mark_for_one_publisher(self) -> None:
        store, checkpoint = _PositionsUnknown(), InMemoryDispatchCheckpoint()
        bus = EventBus(event_store=store, dispatch_checkpoint=checkpoint)
        seen: list[DomainEvent] = []
        bus.subscribe_to_all(seen.append, kind=HandlerKind.EFFECT)

        for i in range(3):
            bus.publish_aggregate_events(MCP_SERVER, "math", [_event(str(i))])

        assert len(seen) == 3
        assert checkpoint.read() == 3

    def test_a_subclass_that_overrides_an_append_is_not_bypassed(self) -> None:
        """An override of `append_at_end` alone must still be the append the bus calls."""
        calls: list[str] = []

        class _Audited(InMemoryEventStore):
            def append_at_end(self, stream_id: str, events: list[DomainEvent]) -> int:
                calls.append(stream_id)
                return super().append_at_end(stream_id, events)

        store, checkpoint = _Audited(), InMemoryDispatchCheckpoint()
        bus = EventBus(event_store=store, dispatch_checkpoint=checkpoint)

        bus.publish_aggregate_events(MCP_SERVER, "math", [_event("a")])

        assert calls == ["mcp_server:math"]
        assert checkpoint.read() == 1
