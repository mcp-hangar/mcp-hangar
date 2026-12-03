"""A warm front-door `tools/call` opens no SQLite connection (#2346, budget of #2311).

The #2311 profile counted eight `sqlite3.connect()` per call, all from the event
store and the dispatch checkpoint: the call publishes the `BatchInvocation*`
batch and the `ToolInvocation*` batch, and each publish opened four. The budget
agreed on #2311 is zero.

The call goes over the real streamable-HTTP transport (`_front_door_harness`),
so it runs on the threads a served call runs on, the batch's own thread
included. The bus gets a file-backed store and checkpoint, as `serve` builds
them. Nothing on the call path is patched; `sqlite3.connect` is only counted.

Naming: neutral placeholders only (store, read_item, tenant:a).
"""

from __future__ import annotations

import sqlite3
import threading
from collections import Counter
from pathlib import Path

import pytest

from mcp_hangar.infrastructure.persistence import SqliteDispatchCheckpoint, SQLiteEventStore
from mcp_hangar.server.context import get_context
from tests.integration._front_door_harness import TENANT_A, front_door

READ = "read_item"
CALLS = 5


def test_a_warm_call_opens_no_sqlite_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with front_door((READ,)) as door:
        bus = get_context().runtime.event_bus
        db = tmp_path / "events.db"
        store, checkpoint = SQLiteEventStore(db), SqliteDispatchCheckpoint(db)
        previous_store, previous_checkpoint = bus.event_store, bus._dispatch_checkpoint
        bus.set_event_store(store)
        bus.set_dispatch_checkpoint(checkpoint)
        try:
            door.result(TENANT_A, READ, {"id": "warm-up"})
            stored_after_warm_up = store.get_event_count()
            assert stored_after_warm_up > 0, "precondition: the call path publishes to this store"

            made: list[str] = []
            real = sqlite3.connect

            def counting(*args, **kwargs):  # type: ignore[no-untyped-def]
                made.append(threading.current_thread().name)
                return real(*args, **kwargs)

            monkeypatch.setattr(sqlite3, "connect", counting)
            for n in range(CALLS):
                door.result(TENANT_A, READ, {"id": f"item-{n}"})
            monkeypatch.setattr(sqlite3, "connect", real)

            stored = store.get_event_count() - stored_after_warm_up
            assert stored >= 2 * CALLS, f"each call publishes its batch and its invocation events, stored {stored}"
            assert made == [], f"{len(made)} SQLite connections for {CALLS} warm calls: {Counter(made)}"
            assert checkpoint.read() == max(position for position, _, _ in store.read_all(0, 100_000))
        finally:
            bus.set_event_store(previous_store)
            bus._dispatch_checkpoint = previous_checkpoint
            checkpoint.close()
            store.close()
