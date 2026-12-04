"""The dispatch checkpoint under concurrent publishers, on a real PostgreSQL server (#2357).

The same scenarios as `tests/unit/test_the_dispatch_mark_keeps_up_with_concurrent_publishers.py`
(see `tests/_dispatch_checkpoint_scenarios.py`). They matter more here: a
`BIGSERIAL` hands out positions in allocation order, not commit order, so one
transaction can hold a lower position and commit after another's higher one.
The unit fake cannot show that.

Each test gets a schema of its own, through `search_path`, so the event tables
and the fixed-name `dispatch_checkpoint` table are both private to it and are
dropped afterwards.

Opt-in, like the other `live` tests: set `HANGAR_TEST_POSTGRES_DSN`. See
`tests/integration/test_postgres_tail_does_not_skip.py` for the one-liner that
starts a server.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

import pytest

from mcp_hangar.domain.events import ToolInvocationCompleted
from mcp_hangar.infrastructure.persistence.backends.postgresql.dispatch_checkpoint import PostgresDispatchCheckpoint
from mcp_hangar.infrastructure.persistence.backends.postgresql.event_store import PostgresEventStore
from tests._dispatch_checkpoint_scenarios import SCENARIOS, CheckpointFactory

pytestmark = pytest.mark.live

DSN = os.environ.get("HANGAR_TEST_POSTGRES_DSN", "")

psycopg2 = pytest.importorskip("psycopg2", reason="the postgres extra is not installed")

if not DSN:
    pytest.skip("HANGAR_TEST_POSTGRES_DSN is not set", allow_module_level=True)


class _SchemaFactory:
    """A new connection per use, confined to one schema."""

    def __init__(self, schema: str) -> None:
        self._schema = schema

    @contextmanager
    def get_connection(self) -> Iterator[Any]:
        conn = psycopg2.connect(DSN, options=f"-c search_path={self._schema}")
        try:
            yield conn
        finally:
            conn.close()


@pytest.fixture
def schema() -> Iterator[str]:
    name = f"dispatch_{uuid4().hex[:10]}"
    conn = psycopg2.connect(DSN)
    try:
        with conn.cursor() as cur:
            cur.execute(f"CREATE SCHEMA {name}")
        conn.commit()
        yield name
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA {name} CASCADE")
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def backend(schema: str) -> tuple[PostgresEventStore, CheckpointFactory]:
    factory = _SchemaFactory(schema)
    store = PostgresEventStore(factory)
    store.initialize()
    return store, lambda: PostgresDispatchCheckpoint(factory)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.__name__)
def test_scenario(
    scenario: Callable[[PostgresEventStore, CheckpointFactory], None],
    backend: tuple[PostgresEventStore, CheckpointFactory],
) -> None:
    scenario(*backend)


def test_append_with_positions_returns_the_positions_the_log_holds(
    backend: tuple[PostgresEventStore, CheckpointFactory],
) -> None:
    store, _ = backend
    event = ToolInvocationCompleted(mcp_server_id="math", tool_name="t", duration_ms=1.0)
    store.append_at_end("mcp_server:other", [event])

    result = store.append_with_positions("mcp_server:math", [event, event], None)

    logged = [position for position, stream, _ in store.read_all() if stream == "mcp_server:math"]
    assert result.version == 1
    assert result.positions == tuple(logged)
