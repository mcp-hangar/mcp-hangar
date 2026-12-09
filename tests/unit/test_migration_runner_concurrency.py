"""Regression tests for concurrent SQLite migrations in ``MigrationRunner`` (#2381).

``MigrationRunner.run()`` read ``SELECT MAX(version)`` without a write lock and
applied each SQLite migration with ``conn.executescript()``, which commits
implicitly before the ``INSERT`` that records the version. Two connections that
started together both saw version 0 and the loser failed with
``UNIQUE constraint failed: <table>.version``.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from mcp_hangar.infrastructure.persistence.database_common import (
    MigrationRunner,
    SQLiteConfig,
    SQLiteConnectionFactory,
)

TABLE = "race_migrations"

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
        "sql": "ALTER TABLE items ADD COLUMN generation INTEGER NOT NULL DEFAULT 0;",
    },
    {
        "version": 3,
        "name": "log_inserts",
        "sql": """
            -- a comment; with a semicolon
            CREATE TRIGGER IF NOT EXISTS items_ai AFTER INSERT ON items
            BEGIN
                INSERT INTO item_log (item_id, note) VALUES (NEW.id, 'a;b');
            END;
        """,
    },
]


def _prepare_wal_file(db_path: Path) -> None:
    """Switch the file to WAL up front so the race under test is the migration, not the WAL switch."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    finally:
        conn.close()


def _recorded(db_path: Path) -> list[tuple[int, str]]:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(f"SELECT version, name FROM {TABLE} ORDER BY version").fetchall()
    finally:
        conn.close()


def _run_threads(db_path: Path, count: int) -> tuple[list[int], list[BaseException]]:
    barrier = threading.Barrier(count)
    applied: list[int] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        factory = SQLiteConnectionFactory(SQLiteConfig(path=str(db_path)))
        try:
            barrier.wait()
            result = MigrationRunner(factory, MIGRATIONS, table_name=TABLE).run()
            with lock:
                applied.append(result)
        except BaseException as exc:  # noqa: BLE001 -- collected and asserted on by the caller
            with lock:
                errors.append(exc)
        finally:
            factory.close()

    threads = [threading.Thread(target=worker) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return applied, errors


def test_concurrent_threads_apply_each_migration_once(tmp_path: Path) -> None:
    db_path = tmp_path / "threads.db"
    _prepare_wal_file(db_path)

    applied, errors = _run_threads(db_path, count=8)

    assert not errors, errors
    assert sum(applied) == len(MIGRATIONS)
    assert _recorded(db_path) == [(m["version"], m["name"]) for m in MIGRATIONS]


def test_concurrent_processes_apply_each_migration_once(tmp_path: Path) -> None:
    rounds, workers = 8, 4
    db_paths = [tmp_path / f"processes-{n}.db" for n in range(rounds)]
    for db_path in db_paths:
        _prepare_wal_file(db_path)
    worker_code = (
        "import json, sys, time\n"
        "from mcp_hangar.infrastructure.persistence.database_common import (\n"
        "    MigrationRunner, SQLiteConfig, SQLiteConnectionFactory)\n"
        "start, table, migrations = float(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3])\n"
        "applied = []\n"
        "for n, path in enumerate(sys.argv[4:]):\n"
        "    factory = SQLiteConnectionFactory(SQLiteConfig(path=path))\n"
        "    time.sleep(max(0.0, start + n * 0.5 - time.time()))\n"
        "    applied.append(MigrationRunner(factory, migrations, table_name=table).run())\n"
        "    factory.close()\n"
        "print(json.dumps(applied))\n"
    )
    start = time.time() + 1.5
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", worker_code, str(start), TABLE, json.dumps(MIGRATIONS), *map(str, db_paths)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(workers)
    ]
    applied_per_round = [0] * rounds
    failures: list[str] = []
    for idx, proc in enumerate(procs):
        out, err = proc.communicate(timeout=120)
        if proc.returncode != 0:
            failures.append(f"process {idx} (rc={proc.returncode}):\n{err[-1500:]}")
            continue
        for n, applied in enumerate(json.loads(out)):
            applied_per_round[n] += applied

    assert not failures, "\n---\n".join(failures)
    assert applied_per_round == [len(MIGRATIONS)] * rounds
    for db_path in db_paths:
        assert _recorded(db_path) == [(m["version"], m["name"]) for m in MIGRATIONS]


def test_trigger_migration_is_split_into_whole_statements(tmp_path: Path) -> None:
    db_path = tmp_path / "trigger.db"
    factory = SQLiteConnectionFactory(SQLiteConfig(path=str(db_path)))
    try:
        assert MigrationRunner(factory, MIGRATIONS, table_name=TABLE).run() == len(MIGRATIONS)
        assert MigrationRunner(factory, MIGRATIONS, table_name=TABLE).run() == 0
    finally:
        factory.close()

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("INSERT INTO items (label) VALUES ('x')")
        assert conn.execute("SELECT note FROM item_log").fetchall() == [("a;b",)]
    finally:
        conn.close()


def test_migrated_database_is_noop_while_another_connection_holds_the_write_lock(tmp_path: Path) -> None:
    db_path = tmp_path / "locked.db"
    factory = SQLiteConnectionFactory(SQLiteConfig(path=str(db_path), busy_timeout_ms=200))
    writer = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        assert MigrationRunner(factory, MIGRATIONS, table_name=TABLE).run() == len(MIGRATIONS)

        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO items (label) VALUES ('held')")

        started = time.monotonic()
        assert MigrationRunner(factory, MIGRATIONS, table_name=TABLE).run() == 0
        assert time.monotonic() - started < 0.15
    finally:
        writer.execute("ROLLBACK")
        writer.close()
        factory.close()


def test_failed_migration_rolls_back_everything_it_did(tmp_path: Path) -> None:
    db_path = tmp_path / "rollback.db"
    broken = [
        MIGRATIONS[0],
        {
            "version": 2,
            "name": "half_applied",
            "sql": "CREATE TABLE half (id INTEGER PRIMARY KEY);\nINSERT INTO missing_table VALUES (1);",
        },
    ]
    factory = SQLiteConnectionFactory(SQLiteConfig(path=str(db_path)))
    try:
        with pytest.raises(sqlite3.OperationalError):
            MigrationRunner(factory, broken, table_name=TABLE).run()

        conn = sqlite3.connect(str(db_path))
        try:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        finally:
            conn.close()
        assert "half" not in tables
        assert "items" not in tables
        assert TABLE not in tables

        assert MigrationRunner(factory, MIGRATIONS, table_name=TABLE).run() == len(MIGRATIONS)
    finally:
        factory.close()
