"""Regression tests for concurrent SQLite schema migrations (#2378).

``Database._apply_migrations()`` previously read ``_migrations`` without a
write lock and applied each migration with ``conn.executescript()``, which
implicitly commits and runs in autocommit mode. When multiple threads or
processes initialized the same SQLite file concurrently, they raced on the
unguarded ``ALTER TABLE ... ADD COLUMN`` statements (such as ``generation`` in
``009_group_row_generations``) and ``INSERT INTO _migrations``.
"""

from __future__ import annotations

import asyncio
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from mcp_hangar.infrastructure.persistence import database as database_module
from mcp_hangar.infrastructure.persistence.database import MIGRATIONS, Database, DatabaseConfig


def _schema_snapshot(db_path: Path) -> dict[str, object]:
    """Return a deterministic snapshot of tables, columns, triggers, and applied migrations."""
    conn = sqlite3.connect(str(db_path))
    try:
        tables = sorted(
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        )
        columns = {
            table: [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()] for table in tables
        }
        triggers = sorted(
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall()
        )
        indexes = sorted(
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        )
        migrations = [row[0] for row in conn.execute("SELECT name FROM _migrations ORDER BY name").fetchall()]
        return {
            "tables": tables,
            "columns": columns,
            "triggers": triggers,
            "indexes": indexes,
            "migrations": migrations,
        }
    finally:
        conn.close()


def _seed_pre_009_database(db_path: Path) -> None:
    """Create a SQLite database migrated through 008 with pre-existing rows."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE _migrations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                applied_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        for name, sql in MIGRATIONS:
            if name == "009_group_row_generations":
                break
            conn.executescript(sql)
            conn.execute("INSERT INTO _migrations (name) VALUES (?)", (name,))

        conn.execute(
            """
            INSERT INTO mcp_server_configs (mcp_server_id, mode, config_json, enabled, version)
            VALUES ('existing-srv', 'subprocess', '{"command": ["echo"]}', 1, 1)
            """
        )
        conn.execute(
            """
            INSERT INTO mcp_server_groups (group_id, strategy, min_healthy, description, claimed_by_file)
            VALUES ('existing-grp', 'round_robin', 1, 'seeded group', 1)
            """
        )
        conn.execute(
            """
            INSERT INTO mcp_server_group_members (group_id, member_id, weight, priority, claimed_by_file)
            VALUES ('existing-grp', 'existing-srv', 2, 1, 1)
            """
        )
        conn.commit()
    finally:
        conn.close()


def _run_migration_worker_processes(db_path: Path, count: int) -> None:
    """Spawn ``count`` processes that call ``Database.initialize()`` together."""
    worker_code = (
        "import asyncio, sys, time\n"
        "from mcp_hangar.infrastructure.persistence.database import Database, DatabaseConfig\n"
        "db_path, go_at = sys.argv[1], float(sys.argv[2])\n"
        "delay = go_at - time.time()\n"
        "if delay > 0:\n"
        "    time.sleep(delay)\n"
        "asyncio.run(Database(DatabaseConfig(path=db_path)).initialize())\n"
    )
    go_at = time.time() + 0.5
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", worker_code, str(db_path), str(go_at)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(count)
    ]
    failures: list[str] = []
    for idx, proc in enumerate(procs):
        _, err = proc.communicate(timeout=60)
        if proc.returncode != 0:
            failures.append(f"process {idx} (rc={proc.returncode}):\n{err[-1500:]}")
    assert not failures, "\n---\n".join(failures)


def _run_migration_worker_threads(db_path: Path, count: int) -> list[BaseException]:
    """Run ``count`` threads calling ``Database.initialize()`` behind a barrier."""
    barrier = threading.Barrier(count)
    errors: list[BaseException] = []
    errors_lock = threading.Lock()

    def _worker() -> None:
        barrier.wait()
        try:
            asyncio.run(Database(DatabaseConfig(path=str(db_path))).initialize())
        except BaseException as exc:  # noqa: BLE001 -- capture every failure from thread
            with errors_lock:
                errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive()
    return errors


def test_concurrent_threads_migrating_fresh_sqlite_file_succeed(tmp_path: Path) -> None:
    baseline_path = tmp_path / "baseline.db"
    asyncio.run(Database(DatabaseConfig(path=str(baseline_path))).initialize())
    expected_schema = _schema_snapshot(baseline_path)

    for round_idx in range(5):
        db_path = tmp_path / f"fresh_round_{round_idx}.db"
        errors = _run_migration_worker_threads(db_path, count=8)
        assert not errors, f"round {round_idx} failed with {errors!r}"
        assert _schema_snapshot(db_path) == expected_schema


def test_concurrent_threads_migrating_pre_009_sqlite_file_preserve_data(tmp_path: Path) -> None:
    baseline_path = tmp_path / "baseline.db"
    asyncio.run(Database(DatabaseConfig(path=str(baseline_path))).initialize())
    expected_schema = _schema_snapshot(baseline_path)

    for round_idx in range(5):
        db_path = tmp_path / f"pre009_round_{round_idx}.db"
        _seed_pre_009_database(db_path)
        errors = _run_migration_worker_threads(db_path, count=8)
        assert not errors, f"round {round_idx} failed with {errors!r}"
        assert _schema_snapshot(db_path) == expected_schema

        conn = sqlite3.connect(str(db_path))
        try:
            srv = conn.execute("SELECT mcp_server_id, mode FROM mcp_server_configs").fetchall()
            grp = conn.execute("SELECT group_id, strategy, generation FROM mcp_server_groups").fetchall()
            mem = conn.execute("SELECT group_id, member_id, generation FROM mcp_server_group_members").fetchall()
        finally:
            conn.close()

        assert srv == [("existing-srv", "subprocess")]
        assert grp == [("existing-grp", "round_robin", None)]
        assert mem == [("existing-grp", "existing-srv", None)]


def test_concurrent_processes_migrating_sqlite_file_succeed(tmp_path: Path) -> None:
    baseline_path = tmp_path / "baseline.db"
    asyncio.run(Database(DatabaseConfig(path=str(baseline_path))).initialize())
    expected_schema = _schema_snapshot(baseline_path)

    fresh_path = tmp_path / "proc_fresh.db"
    _run_migration_worker_processes(fresh_path, count=6)
    assert _schema_snapshot(fresh_path) == expected_schema

    pre009_path = tmp_path / "proc_pre009.db"
    _seed_pre_009_database(pre009_path)
    _run_migration_worker_processes(pre009_path, count=6)
    assert _schema_snapshot(pre009_path) == expected_schema

    conn = sqlite3.connect(str(pre009_path))
    try:
        grp = conn.execute("SELECT group_id, generation FROM mcp_server_groups").fetchall()
        mem = conn.execute("SELECT group_id, member_id, generation FROM mcp_server_group_members").fetchall()
    finally:
        conn.close()

    assert grp == [("existing-grp", None)]
    assert mem == [("existing-grp", "existing-srv", None)]


def test_migrating_already_migrated_database_is_noop_and_preserves_data(tmp_path: Path) -> None:
    db_path = tmp_path / "already_migrated.db"
    asyncio.run(Database(DatabaseConfig(path=str(db_path))).initialize())

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            INSERT INTO mcp_server_configs (mcp_server_id, mode, config_json, enabled, version)
            VALUES ('srv-1', 'subprocess', '{"command": ["true"]}', 1, 3)
            """
        )
        conn.execute(
            """
            INSERT INTO mcp_server_groups (group_id, strategy, min_healthy, description, claimed_by_file, generation)
            VALUES ('grp-1', 'round_robin', 1, 'keep me', 0, 4)
            """
        )
        conn.execute(
            """
            INSERT INTO mcp_server_group_members (group_id, member_id, weight, priority, claimed_by_file, generation)
            VALUES ('grp-1', 'srv-1', 1, 1, 0, 4)
            """
        )
        conn.commit()
        before_migrations = conn.execute("SELECT id, name, applied_at FROM _migrations ORDER BY id").fetchall()
    finally:
        conn.close()

    # Re-initializing with a brand-new Database instance must be a no-op.
    asyncio.run(Database(DatabaseConfig(path=str(db_path))).initialize())

    conn = sqlite3.connect(str(db_path))
    try:
        after_migrations = conn.execute("SELECT id, name, applied_at FROM _migrations ORDER BY id").fetchall()
        srv = conn.execute("SELECT mcp_server_id, version FROM mcp_server_configs").fetchall()
        grp = conn.execute("SELECT group_id, generation FROM mcp_server_groups").fetchall()
        mem = conn.execute("SELECT group_id, member_id, generation FROM mcp_server_group_members").fetchall()
    finally:
        conn.close()

    assert after_migrations == before_migrations
    assert srv == [("srv-1", 3)]
    assert grp == [("grp-1", 4)]
    assert mem == [("grp-1", "srv-1", 4)]


def test_failed_migration_rolls_back_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "rollback.db"
    asyncio.run(Database(DatabaseConfig(path=str(db_path))).initialize())

    broken_migrations = [
        *MIGRATIONS,
        (
            "999_broken_migration",
            """
            ALTER TABLE mcp_server_groups ADD COLUMN should_roll_back INTEGER;
            SELECT * FROM table_that_does_not_exist;
            """,
        ),
    ]
    monkeypatch.setattr(database_module, "MIGRATIONS", broken_migrations)

    with pytest.raises(sqlite3.OperationalError):
        asyncio.run(Database(DatabaseConfig(path=str(db_path))).initialize())

    conn = sqlite3.connect(str(db_path))
    try:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(mcp_server_groups)").fetchall()]
        applied = [row[0] for row in conn.execute("SELECT name FROM _migrations").fetchall()]
    finally:
        conn.close()

    assert "should_roll_back" not in columns
    assert "999_broken_migration" not in applied


def test_initialize_on_already_migrated_db_does_not_block_on_active_writer(tmp_path: Path) -> None:
    db_path = tmp_path / "already_migrated_writer.db"
    asyncio.run(Database(DatabaseConfig(path=str(db_path))).initialize())

    writer = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        db = Database(DatabaseConfig(path=str(db_path), busy_timeout_ms=200))
        asyncio.run(db.initialize())
        assert db._initialized is True
    finally:
        if writer.in_transaction:
            writer.execute("ROLLBACK")
        writer.close()


def test_split_sql_statements_handles_multiple_statements_per_line_and_triggers() -> None:
    sql = (
        "-- leading comment with ; inside\n"
        "CREATE TABLE t (id INT, note TEXT); INSERT INTO t VALUES (1, 'a;b');\n"
        "CREATE TRIGGER tr BEFORE INSERT ON t BEGIN SELECT RAISE(ABORT, 'nope;'); END;\n"
        "-- trailing comment\n"
    )
    statements = database_module._split_sql_statements(sql)
    assert len(statements) == 3

    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for stmt in statements:
            conn.execute(stmt)
        conn.execute("COMMIT")
        assert conn.execute("SELECT id, note FROM t").fetchall() == [(1, "a;b")]
    finally:
        conn.close()
