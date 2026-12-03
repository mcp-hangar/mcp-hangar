"""Adapters for `IDispatchCheckpoint`.

The SQLite one lives in the same database file as the events it tracks. That is
deliberate: a checkpoint in a different file can be restored, copied or wiped
independently of the log it refers to, and then it names a position that means
nothing. One file, one truth about how far delivery got.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from mcp_hangar.domain.contracts.dispatch_checkpoint import IDispatchCheckpoint
from mcp_hangar.logging_config import get_logger

logger = get_logger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS dispatch_checkpoint (
    id INTEGER PRIMARY KEY CHECK (id = 0),
    position INTEGER NOT NULL
);
"""


class InMemoryDispatchCheckpoint(IDispatchCheckpoint):
    """Non-durable checkpoint, for tests and for a non-durable event store.

    Paired with an in-memory store it is exactly as durable as the log it tracks,
    which is the only pairing that makes sense: a durable checkpoint over a
    volatile log would claim delivery of events that no longer exist.
    """

    def __init__(self) -> None:
        self._position = 0
        self._lock = threading.Lock()

    def read(self) -> int:
        with self._lock:
            return self._position

    def advance(self, position: int) -> None:
        with self._lock:
            self._position = max(self._position, position)


class SqliteDispatchCheckpoint(IDispatchCheckpoint):
    """Checkpoint stored beside the events, in the same database file."""

    def __init__(self, db_path: str | Path) -> None:
        """Initialize and create the table if it is missing.

        Args:
            db_path: The same path the event store was given.
        """
        self._db_path = str(db_path)
        self._lock = threading.Lock()
        self._is_memory = self._db_path == ":memory:"
        # A `:memory:` database is per-connection, so a checkpoint opened that
        # way would never see the store's tables and vice versa. Callers that
        # want in-memory should use InMemoryDispatchCheckpoint; this guards the
        # mistake rather than silently tracking a different database.
        if self._is_memory:
            raise ValueError(
                "SqliteDispatchCheckpoint needs a file path: a ':memory:' database is "
                "per-connection, so this would track a different database from the store. "
                "Use InMemoryDispatchCheckpoint instead."
            )
        # One connection for the checkpoint's whole life, used under
        # `self._lock` from whichever thread publishes. It used to be a new one
        # for every `read` and `advance`, two per published batch, on the
        # `tools/call` path (#2346), and `with conn:` only committed, it did not
        # close. `close()` releases it.
        self._conn: sqlite3.Connection | None = sqlite3.connect(self._db_path, check_same_thread=False)
        with self._lock:
            conn = self._shared()
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)

    def _shared(self) -> sqlite3.Connection:
        """The one connection. Callers hold `self._lock` for as long as they use it."""
        if self._conn is None:
            raise sqlite3.ProgrammingError("SqliteDispatchCheckpoint is closed")
        return self._conn

    def read(self) -> int:
        # Outside any transaction and read to the end, so the connection keeps
        # no snapshot and sees what another process advanced in the meantime.
        with self._lock:
            rows = self._shared().execute("SELECT position FROM dispatch_checkpoint WHERE id = 0").fetchall()
            return int(rows[0][0]) if rows else 0

    def advance(self, position: int) -> None:
        # `MAX(excluded, existing)` in one statement rather than read-then-write:
        # two processes advancing concurrently must not let the slower one move
        # the mark backwards over delivery the faster one already recorded.
        with self._lock:
            conn = self._shared()
            try:
                conn.execute(
                    """
                    INSERT INTO dispatch_checkpoint (id, position) VALUES (0, ?)
                    ON CONFLICT(id) DO UPDATE SET position = MAX(position, excluded.position)
                    """,
                    (position,),
                )
                conn.commit()
            finally:
                # The connection outlives this call: a transaction left open by
                # a failed commit would hold the database's write lock.
                if conn.in_transaction:
                    conn.rollback()

    def close(self) -> None:
        """Close the connection. Idempotent; a later `read` or `advance` raises `ProgrammingError`."""
        with self._lock:
            conn, self._conn = self._conn, None
            if conn is not None:
                conn.close()
