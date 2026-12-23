"""Regression tests for concurrent SQLite migrations and WAL switch (#2381, #2386).

`MigrationRunner.run()` read the schema version without a write lock and
applied each SQLite migration with `conn.executescript()`, which commits on its
own and runs in autocommit mode. Two connections starting together on one file
both saw version 0 and raced: the loser died on `duplicate column name` or on
`UNIQUE constraint failed: <table>.version`. `MetricsHistoryStore` and
`SagaStateStore` run it on every start. Same race class as #2378 for `Database`.

On a brand-new file (not yet in WAL mode), concurrent `SQLiteConnectionFactory`
openers also raced on `PRAGMA journal_mode = WAL` with immediate
`database is locked` errors (#2386).
"""

from __future__ import annotations

import json
import os
import selectors
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import TracebackType

import pytest

from mcp_hangar.infrastructure.persistence.database_common import MigrationRunner, SQLiteConfig, SQLiteConnectionFactory

TABLE = "race_migrations"

#: Version 2 is not idempotent (`ADD COLUMN`), so a second application fails.
#: Version 3 holds a trigger body and a semicolon inside a string literal and a
#: comment, which a naive split on `;` would cut apart.
MIGRATIONS: list[dict] = [
    {
        "version": 1,
        "name": "create_items",
        "sql": """
            CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, label TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS item_log (item_id INTEGER, note TEXT);
        """,
    },
    {
        "version": 2,
        "name": "add_generation",
        "sql": "ALTER TABLE items ADD COLUMN generation INTEGER;",
    },
    {
        "version": 3,
        "name": "log_trigger",
        "sql": """
            -- a comment; with a semicolon
            CREATE TRIGGER IF NOT EXISTS items_logged AFTER INSERT ON items
            BEGIN
                INSERT INTO item_log (item_id, note) VALUES (NEW.id, 'created; logged');
            END;
        """,
    },
]

_WORKER = """
import json, sys, traceback
from mcp_hangar.infrastructure.persistence.database_common import (
    MigrationRunner,
    SQLiteConfig,
    SQLiteConnectionFactory,
)

migrations = json.loads(sys.argv[1])
table = sys.argv[2]
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    db_path = line.strip()
    if not db_path:
        break
    factory = SQLiteConnectionFactory(SQLiteConfig(path=db_path))
    try:
        applied = MigrationRunner(factory, migrations, table_name=table).run()
    except BaseException:
        payload = {"error": traceback.format_exc()[-1500:]}
    else:
        payload = {"applied": applied}
    finally:
        factory.close()
    print(json.dumps(payload), flush=True)
"""


def _wal_file(path: Path) -> Path:
    """Create an empty database already in WAL mode.

    Switching a brand-new file to WAL happens in `SQLiteConnectionFactory`, before
    `run()` is called, and can itself race (#2386); creating the file in WAL first
    keeps these tests about the migration race alone.
    """
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    finally:
        conn.close()
    return path


def _runner(path: Path, migrations: list[dict] = MIGRATIONS, busy_timeout_ms: int = 5000) -> MigrationRunner:
    factory = SQLiteConnectionFactory(SQLiteConfig(path=str(path), busy_timeout_ms=busy_timeout_ms))
    return MigrationRunner(factory, migrations, table_name=TABLE)


def _recorded_versions(path: Path) -> list[int]:
    conn = sqlite3.connect(str(path))
    try:
        return [row[0] for row in conn.execute(f"SELECT version FROM {TABLE} ORDER BY version")]
    finally:
        conn.close()


def _journal_mode(path: Path) -> str:
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute("PRAGMA journal_mode").fetchone()
        assert row is not None
        return str(row[0]).lower()
    finally:
        conn.close()


def _assert_fully_migrated(path: Path) -> None:
    assert _recorded_versions(path) == [1, 2, 3]
    conn = sqlite3.connect(str(path))
    try:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(items)")]
        conn.execute("INSERT INTO items (label) VALUES ('probe')")
        notes = [row[0] for row in conn.execute("SELECT note FROM item_log")]
    finally:
        conn.close()
    assert columns == ["id", "label", "generation"]
    assert notes == ["created; logged"]


def _run_threads(path: Path, count: int) -> tuple[list[int], list[BaseException]]:
    """Run `count` runners on one file, each on its own thread and connection, released together."""
    barrier = threading.Barrier(count)
    results: list[int] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        runner = _runner(path)
        barrier.wait()
        try:
            applied = runner.run()
            with lock:
                results.append(applied)
        except BaseException as exc:  # noqa: BLE001 -- collect every thread failure
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive()
    return results, errors


class _WorkerPool:
    """Reusable pool of worker subprocesses that pay Python/package import cost once.

    Each worker imports `database_common` once at startup and waits on stdin for
    a database path per round. Reusing workers across rounds avoids spawning
    dozens of cold Python interpreters (which exceeded the 60s timeout on loaded
    CI runners) and releases all workers together after imports are done.
    """

    def __init__(self, count: int = 6, startup_timeout_s: float = 30.0) -> None:
        self._count = count
        self._startup_timeout_s = startup_timeout_s
        self._procs: list[subprocess.Popen[bytes]] = []
        self._buffers: list[bytearray] = []

    def __enter__(self) -> _WorkerPool:
        self._procs = [
            subprocess.Popen(
                [sys.executable, "-c", _WORKER, json.dumps(MIGRATIONS), TABLE],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
            for _ in range(self._count)
        ]
        self._buffers = [bytearray() for _ in range(self._count)]
        try:
            replies = self._read_replies(timeout_s=self._startup_timeout_s)
            for idx, reply in enumerate(replies):
                if not reply.get("ready"):
                    raise RuntimeError(f"worker {idx} failed to start: {reply!r}")
        except BaseException:
            self._shutdown()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._shutdown()

    def _shutdown(self) -> None:
        for proc in self._procs:
            if proc.stdin is not None and not proc.stdin.closed:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
        for proc in self._procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None and not pipe.closed:
                    pipe.close()
        self._procs = []
        self._buffers = []

    def _read_replies(self, timeout_s: float) -> list[dict[str, object]]:
        deadline = time.monotonic() + timeout_s
        results: list[dict[str, object] | None] = [None] * len(self._procs)
        pending: set[int] = set()

        for idx, buf in enumerate(self._buffers):
            newline = buf.find(b"\n")
            if newline != -1:
                line = bytes(buf[:newline])
                del buf[: newline + 1]
                results[idx] = json.loads(line.decode("utf-8"))
            else:
                pending.add(idx)

        with selectors.DefaultSelector() as sel:
            for idx in pending:
                stdout = self._procs[idx].stdout
                assert stdout is not None
                sel.register(stdout.fileno(), selectors.EVENT_READ, idx)

            while pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"workers {sorted(pending)} did not reply within {timeout_s:.1f}s")
                events = sel.select(timeout=remaining)
                if not events:
                    continue
                for key, _ in events:
                    idx = int(key.data)
                    chunk = os.read(key.fd, 4096)
                    if not chunk:
                        sel.unregister(key.fd)
                        pending.remove(idx)
                        proc = self._procs[idx]
                        proc.wait(timeout=5)
                        err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
                        results[idx] = {"error": f"exited unexpectedly (rc={proc.returncode}):\n{err[-1500:]}"}
                        continue
                    buf = self._buffers[idx]
                    buf.extend(chunk)
                    newline = buf.find(b"\n")
                    if newline != -1:
                        line = bytes(buf[:newline])
                        del buf[: newline + 1]
                        sel.unregister(key.fd)
                        pending.remove(idx)
                        results[idx] = json.loads(line.decode("utf-8"))

        return [r for r in results if r is not None]

    def run_round(self, path: Path, timeout_s: float = 30.0) -> tuple[int, list[str]]:
        """Dispatch `path` to every worker together and collect applied counts and failures."""
        payload = f"{path}\n".encode()
        for proc in self._procs:
            assert proc.stdin is not None
            proc.stdin.write(payload)
            proc.stdin.flush()

        applied = 0
        failures: list[str] = []
        for idx, reply in enumerate(self._read_replies(timeout_s=timeout_s)):
            if "error" in reply:
                failures.append(f"process {idx}:\n{reply['error']}")
            else:
                count = reply["applied"]
                assert isinstance(count, int)
                applied += count
        return applied, failures


def test_concurrent_threads_apply_each_migration_once(tmp_path: Path) -> None:
    for round_idx in range(10):
        path = _wal_file(tmp_path / f"threads_{round_idx}.db")
        results, errors = _run_threads(path, count=8)
        assert not errors, f"round {round_idx}: {errors!r}"
        assert sum(results) == len(MIGRATIONS)
        _assert_fully_migrated(path)


def test_concurrent_threads_on_fresh_file_switch_to_wal_and_migrate(tmp_path: Path) -> None:
    for round_idx in range(30):
        path = tmp_path / f"fresh_threads_{round_idx}.db"
        results, errors = _run_threads(path, count=8)
        assert not errors, f"round {round_idx}: {errors!r}"
        assert sum(results) == len(MIGRATIONS)
        assert _journal_mode(path) == "wal"
        _assert_fully_migrated(path)


def test_concurrent_processes_apply_each_migration_once(tmp_path: Path) -> None:
    with _WorkerPool(count=6) as pool:
        for round_idx in range(3):
            path = _wal_file(tmp_path / f"procs_{round_idx}.db")
            applied, failures = pool.run_round(path)
            assert not failures, f"round {round_idx}:\n" + "\n---\n".join(failures)
            assert applied == len(MIGRATIONS)
            _assert_fully_migrated(path)


def test_concurrent_processes_on_fresh_file_switch_to_wal_and_migrate(tmp_path: Path) -> None:
    with _WorkerPool(count=6) as pool:
        for round_idx in range(15):
            path = tmp_path / f"fresh_procs_{round_idx}.db"
            applied, failures = pool.run_round(path)
            assert not failures, f"round {round_idx}:\n" + "\n---\n".join(failures)
            assert applied == len(MIGRATIONS)
            assert _journal_mode(path) == "wal"
            _assert_fully_migrated(path)


def test_wal_switch_raises_within_busy_timeout_when_locked(tmp_path: Path) -> None:
    """A WAL switch that keeps failing still raises within `busy_timeout_ms`."""
    path = tmp_path / "locked_rollback.db"
    blocker = sqlite3.connect(str(path), isolation_level=None)
    try:
        blocker.execute("PRAGMA journal_mode = DELETE")
        blocker.execute("CREATE TABLE seed (id INTEGER)")
        blocker.execute("BEGIN")
        blocker.execute("SELECT * FROM seed").fetchall()

        factory = SQLiteConnectionFactory(SQLiteConfig(path=str(path), busy_timeout_ms=200))
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            with factory.get_connection():
                pass
        elapsed = time.monotonic() - started
        assert elapsed < 1.0, f"WAL switch waited too long: {elapsed:.3f}s"
    finally:
        if blocker.in_transaction:
            blocker.execute("ROLLBACK")
        blocker.close()


def test_wal_switch_skips_when_already_wal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An already-WAL database skips `PRAGMA journal_mode = WAL` and leaves `busy_timeout` untouched."""
    executed: list[str] = []

    class _AlreadyWalConn:
        row_factory: object = None

        def execute(self, sql: str) -> object:
            executed.append(sql)

            class _Cursor:
                def fetchone(self) -> tuple[str]:
                    return ("wal",)

            return _Cursor()

        def close(self) -> None:
            pass

    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: _AlreadyWalConn())
    factory = SQLiteConnectionFactory(SQLiteConfig(path=str(tmp_path / "already.db"), busy_timeout_ms=5000))
    with factory.get_connection():
        pass
    assert "PRAGMA journal_mode" in executed
    assert "PRAGMA journal_mode = WAL" not in executed
    assert executed.count("PRAGMA busy_timeout = 5000") == 1


def test_wal_switch_does_not_retry_non_busy_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-BUSY/LOCKED OperationalError raises immediately, restores `busy_timeout`, and closes the conn."""
    executed: list[str] = []
    closed = False

    class _ReadonlyError(sqlite3.OperationalError):
        sqlite_errorcode = sqlite3.SQLITE_READONLY

    class _FailingConn:
        row_factory: object = None

        def execute(self, sql: str) -> object:
            executed.append(sql)
            if sql == "PRAGMA journal_mode":

                class _Cursor:
                    def fetchone(self) -> tuple[str]:
                        return ("delete",)

                return _Cursor()
            if sql == "PRAGMA journal_mode = WAL":
                raise _ReadonlyError("attempt to write a readonly database")
            return None

        def close(self) -> None:
            nonlocal closed
            closed = True

    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: _FailingConn())
    factory = SQLiteConnectionFactory(SQLiteConfig(path=str(tmp_path / "readonly.db"), busy_timeout_ms=5000))
    started = time.monotonic()
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        with factory.get_connection():
            pass
    assert time.monotonic() - started < 0.5
    assert executed.count("PRAGMA journal_mode = WAL") == 1
    assert executed[-1] == "PRAGMA busy_timeout = 5000"
    assert closed is True


def test_migrated_file_does_not_wait_for_an_active_writer(tmp_path: Path) -> None:
    path = _wal_file(tmp_path / "migrated.db")
    assert _runner(path).run() == len(MIGRATIONS)

    writer = sqlite3.connect(str(path), isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO items (label) VALUES ('uncommitted')")
        started = time.monotonic()
        assert _runner(path, busy_timeout_ms=200).run() == 0
        assert time.monotonic() - started < 1.0
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_failing_migration_rolls_back_the_whole_run(tmp_path: Path) -> None:
    path = _wal_file(tmp_path / "rollback.db")
    broken = [
        *MIGRATIONS,
        {
            "version": 4,
            "name": "broken",
            "sql": "CREATE TABLE half (id INTEGER); SELECT * FROM table_that_does_not_exist;",
        },
    ]

    with pytest.raises(sqlite3.OperationalError, match="table_that_does_not_exist"):
        _runner(path, broken).run()

    conn = sqlite3.connect(str(path))
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()
    assert not tables & {"items", "item_log", "half"}
    assert TABLE not in tables or _recorded_versions(path) == []

    assert _runner(path).run() == len(MIGRATIONS)
    _assert_fully_migrated(path)


def test_in_memory_database_migrates_once() -> None:
    factory = SQLiteConnectionFactory(SQLiteConfig(path=":memory:"))
    assert MigrationRunner(factory, MIGRATIONS, table_name=TABLE).run() == len(MIGRATIONS)
    assert MigrationRunner(factory, MIGRATIONS, table_name=TABLE).run() == 0
    with factory.get_connection() as conn:
        versions = [row[0] for row in conn.execute(f"SELECT version FROM {TABLE} ORDER BY version")]
        conn.commit()
    assert versions == [1, 2, 3]
