"""Database connection management for SQLite persistence.

Provides async-compatible database access with connection pooling,
migrations, and health checking.
"""

import asyncio
import sqlite3
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite

from ...logging_config import get_logger

logger = get_logger(__name__)


@dataclass
class DatabaseConfig:
    """Configuration for database connection.

    Attributes:
        path: Path to SQLite database file. Use ":memory:" for in-memory.
        timeout: Connection timeout in seconds.
        isolation_level: SQLite isolation level.
        check_same_thread: Whether to enforce same-thread access.
        enable_wal: Enable Write-Ahead Logging for better concurrency.
        busy_timeout_ms: Timeout for busy handler in milliseconds.
    """

    path: str = "data/mcp_hangar.db"
    timeout: float = 30.0
    isolation_level: str | None = "DEFERRED"
    check_same_thread: bool = False
    enable_wal: bool = True
    busy_timeout_ms: int = 5000

    def __post_init__(self):
        # Ensure data directory exists for file-based database
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)


class Database:
    """Async SQLite database wrapper with connection pooling.

    Provides:
    - Async connection management
    - Automatic migrations
    - Connection health checking
    - Thread-safe connection pool
    """

    def __init__(self, config: DatabaseConfig | None = None):
        """Initialize database with configuration.

        Args:
            config: Database configuration. Defaults to file-based DB.
        """
        self._config = config or DatabaseConfig()
        self._lock = asyncio.Lock()
        self._initialized = False
        self._migrations_applied = False
        # Set while migrations are running. They open connections themselves,
        # and without this the ensure-on-connect above would recurse into the
        # initialization it is already inside.
        self._initializing = False

    @property
    def config(self) -> DatabaseConfig:
        """Get current database configuration."""
        return self._config

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[aiosqlite.Connection]:
        """Get a database connection, creating the schema if it is not there.

        The schema used to arrive only from an explicit `initialize()`, whose
        one caller -- the since-deleted `bootstrap.runtime.initialize_runtime`
        (#978) -- had no callers of its own. So on every path that reached a repository without going
        through that dead function, the tables did not exist. It stayed
        invisible for as long as nothing wrote: the fleet's own repository had
        no production writer until #794, and the moment it got one, registering
        a server on `persistence.backend: sqlite` failed with
        `no such table: mcp_server_configs`.

        Making the schema a precondition of *having a connection* removes the
        ordering question rather than answering it. `initialize()` is already
        idempotent and guarded by a lock, so this costs a boolean check per
        connection after the first.

        Yields:
            Async SQLite connection

        Example:
            async with db.connection() as conn:
                await conn.execute("SELECT * FROM mcp_servers")
        """
        if not self._initialized and not self._initializing:
            await self.initialize()
        conn = await aiosqlite.connect(
            self._config.path,
            timeout=self._config.timeout,
            isolation_level=self._config.isolation_level,
        )
        try:
            # Configure connection
            await conn.execute(f"PRAGMA busy_timeout = {self._config.busy_timeout_ms}")

            if self._config.enable_wal and self._config.path != ":memory:":
                await _enable_wal(conn, self._config.busy_timeout_ms)

            # Enable foreign keys
            await conn.execute("PRAGMA foreign_keys = ON")

            conn.row_factory = aiosqlite.Row
            yield conn
        finally:
            await conn.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Get a database connection within a transaction.

        Automatically commits on success, rolls back on exception.

        Yields:
            Async SQLite connection
        """
        async with self.connection() as conn:
            try:
                yield conn
                await conn.commit()
            except (aiosqlite.Error, ValueError, TypeError) as e:
                logger.debug("transaction_rollback", error=str(e))
                await conn.rollback()
                raise

    async def initialize(self) -> None:
        """Initialize database and run migrations.

        Creates tables and applies any pending migrations.
        Safe to call multiple times - idempotent.
        """
        async with self._lock:
            if self._initialized:
                return

            self._initializing = True
            try:
                await self._apply_migrations()
            finally:
                self._initializing = False
            self._initialized = True
            logger.info(f"Database initialized: {self._config.path}")

    async def _apply_migrations(self) -> None:
        """Apply database migrations atomically under a write lock."""
        expected_names = {name for name, _ in MIGRATIONS}
        async with self.connection() as conn:
            # Fast read-only pre-check: an already-migrated database needs no
            # write lock, so initialize() succeeds even while another connection
            # holds a write transaction.
            cursor = await conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = '_migrations'")
            if await cursor.fetchone() is not None:
                cursor = await conn.execute("SELECT name FROM _migrations")
                applied = {row[0] for row in await cursor.fetchall()}
                if expected_names.issubset(applied):
                    self._migrations_applied = True
                    return

            await conn.execute("BEGIN IMMEDIATE")
            try:
                # Create migrations tracking table
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS _migrations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL UNIQUE,
                        applied_at TEXT NOT NULL DEFAULT (datetime('now'))
                    )
                """
                )

                # Re-read under the write lock before applying pending migrations
                cursor = await conn.execute("SELECT name FROM _migrations")
                applied = {row[0] for row in await cursor.fetchall()}

                # Apply pending migrations in order
                for migration_name, migration_sql in MIGRATIONS:
                    if migration_name not in applied:
                        logger.info(f"Applying migration: {migration_name}")
                        for statement in _split_sql_statements(migration_sql):
                            await conn.execute(statement)
                        await conn.execute(
                            "INSERT INTO _migrations (name) VALUES (?)",
                            (migration_name,),
                        )

                await conn.commit()
            except BaseException:
                if conn.in_transaction:
                    await conn.rollback()
                raise
            self._migrations_applied = True

    async def health_check(self) -> dict[str, Any]:
        """Check database health.

        Returns:
            Dictionary with health status and metrics
        """
        try:
            async with self.connection() as conn:
                # Basic connectivity check
                cursor = await conn.execute("SELECT 1")
                await cursor.fetchone()

                # Get database stats
                cursor = await conn.execute("SELECT COUNT(*) FROM mcp_server_configs")
                row1 = await cursor.fetchone()
                assert row1 is not None
                mcp_server_count = row1[0]

                cursor = await conn.execute("SELECT COUNT(*) FROM audit_log")
                row2 = await cursor.fetchone()
                assert row2 is not None
                audit_count = row2[0]

                return {
                    "status": "healthy",
                    "database_path": self._config.path,
                    "initialized": self._initialized,
                    "migrations_applied": self._migrations_applied,
                    "mcp_server_count": mcp_server_count,
                    "audit_entries": audit_count,
                }
        except Exception as e:  # noqa: BLE001 -- infra-boundary: health check returns unhealthy on any error
            logger.error(f"Database health check failed: {e}")
            return {
                "status": "unhealthy",
                "error": str(e),
                "database_path": self._config.path,
            }

    async def close(self) -> None:
        """Close database resources.

        For SQLite with aiosqlite, connections are managed per-operation,
        but this method ensures clean shutdown.
        """
        self._initialized = False
        logger.info("Database closed")


_WAL_RETRYABLE_CODES = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})


async def _enable_wal(conn: aiosqlite.Connection, busy_timeout_ms: int) -> None:
    """Enable WAL mode, retrying briefly when concurrent openers race on the switch.

    Switching a SQLite database from rollback journal mode to WAL requires an
    EXCLUSIVE lock; SQLite may return ``SQLITE_BUSY``/``SQLITE_LOCKED``
    immediately rather than waiting on ``busy_timeout`` when another connection
    holds a lock at the same instant. Total wall-clock wait is bounded by
    ``busy_timeout_ms``.
    """
    budget_s = max(busy_timeout_ms / 1000.0, 0.1)
    deadline = time.monotonic() + budget_s
    delay = 0.01
    timeout_clamped = False
    try:
        while True:
            try:
                cursor = await conn.execute("PRAGMA journal_mode")
                row = await cursor.fetchone()
                if row is not None and str(row[0]).lower() == "wal":
                    return
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                await conn.execute(f"PRAGMA busy_timeout = {remaining_ms}")
                timeout_clamped = True
                await conn.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError as exc:
                primary_code = exc.sqlite_errorcode & 0xFF
                if primary_code not in _WAL_RETRYABLE_CODES or time.monotonic() >= deadline:
                    raise
                sleep_for = min(delay, max(0.0, deadline - time.monotonic()))
                if sleep_for > 0:
                    await asyncio.sleep(sleep_for)
                delay = min(delay * 2, 0.1)
    finally:
        if timeout_clamped:
            await conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")


def _split_sql_statements(sql: str) -> list[str]:
    """Split a SQL migration script into individual executable statements.

    Scans to each semicolon and uses ``sqlite3.complete_statement`` to decide
    whether a statement is complete, so triggers containing ``BEGIN ... END;``
    blocks, string literals containing semicolons, and multiple statements on
    one line are all handled safely. Statements are executed via
    ``conn.execute()`` inside a ``BEGIN IMMEDIATE`` transaction instead of
    ``conn.executescript()``, which implicitly commits and drops the write lock.
    """
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql.splitlines(keepends=True):
        start = 0
        while True:
            semi = line.find(";", start)
            if semi == -1:
                buffer.append(line[start:])
                break
            buffer.append(line[start : semi + 1])
            candidate = "".join(buffer)
            if sqlite3.complete_statement(candidate):
                statement = candidate.strip()
                if statement:
                    statements.append(statement)
                buffer.clear()
            start = semi + 1
    remainder = "".join(buffer).strip()
    if remainder and not all(not line.strip() or line.strip().startswith("--") for line in remainder.splitlines()):
        statements.append(remainder)
    return statements


# Database migrations - applied in order inside a single BEGIN IMMEDIATE transaction.
# Because migrations run inside a transaction, `PRAGMA foreign_keys = OFF` is a
# no-op in SQLite (table rebuilds relying on it would silently keep foreign keys
# enforced), and non-transactional statements such as `VACUUM` or
# `PRAGMA journal_mode` cannot be used here.
MIGRATIONS: list[tuple[str, str]] = [
    (
        "001_initial_schema",
        """
        -- McpServer configurations table
        CREATE TABLE IF NOT EXISTS mcp_server_configs (
            mcp_server_id TEXT PRIMARY KEY,
            mode TEXT NOT NULL,
            config_json TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        -- Index for listing enabled mcp_servers
        CREATE INDEX IF NOT EXISTS idx_mcp_server_configs_enabled
            ON mcp_server_configs(enabled);

        -- Audit log table
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            action TEXT NOT NULL,
            actor TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            old_state_json TEXT,
            new_state_json TEXT,
            metadata_json TEXT,
            correlation_id TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        -- Indexes for audit log queries
        CREATE INDEX IF NOT EXISTS idx_audit_log_entity
            ON audit_log(entity_id, entity_type);
        CREATE INDEX IF NOT EXISTS idx_audit_log_timestamp
            ON audit_log(timestamp DESC);
        CREATE INDEX IF NOT EXISTS idx_audit_log_correlation
            ON audit_log(correlation_id) WHERE correlation_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_audit_log_action
            ON audit_log(action, timestamp DESC);
        """,
    ),
    (
        "002_add_mcp_server_metadata",
        """
        -- Add metadata column to mcp_server_configs
        ALTER TABLE mcp_server_configs ADD COLUMN metadata_json TEXT;

        -- Add last_started_at for recovery prioritization
        ALTER TABLE mcp_server_configs ADD COLUMN last_started_at TEXT;

        -- Add failure_count for recovery decisions
        ALTER TABLE mcp_server_configs ADD COLUMN consecutive_failures INTEGER DEFAULT 0;
        """,
    ),
    (
        "003_add_audit_indexes",
        """
        -- Composite index for time-range queries with filters
        CREATE INDEX IF NOT EXISTS idx_audit_log_time_entity
            ON audit_log(timestamp DESC, entity_type);

        -- Index for actor-based queries (who did what)
        CREATE INDEX IF NOT EXISTS idx_audit_log_actor
            ON audit_log(actor, timestamp DESC);
        """,
    ),
    (
        "004_audit_identity_columns",
        """
        -- Identity columns for caller-aware audit trail
        ALTER TABLE audit_log ADD COLUMN caller_user_id TEXT;
        ALTER TABLE audit_log ADD COLUMN caller_agent_id TEXT;
        ALTER TABLE audit_log ADD COLUMN caller_session_id TEXT;
        ALTER TABLE audit_log ADD COLUMN caller_principal_type TEXT;

        -- Index for identity-based queries (what did user X do?)
        CREATE INDEX IF NOT EXISTS idx_audit_log_caller_user
            ON audit_log(caller_user_id, timestamp DESC)
            WHERE caller_user_id IS NOT NULL;

        -- Index for agent-based queries
        CREATE INDEX IF NOT EXISTS idx_audit_log_caller_agent
            ON audit_log(caller_agent_id, timestamp DESC)
            WHERE caller_agent_id IS NOT NULL;
        """,
    ),
    (
        "005_peer_key_names",
        """
        -- The peer-key name record (ADR-030 §9). Not a column of
        -- mcp_server_configs: a deletion only disables that row and the next
        -- create of the name rewrites it, and the record must outlive both.
        CREATE TABLE IF NOT EXISTS peer_key_names (
            name TEXT PRIMARY KEY,
            key_ref TEXT NOT NULL UNIQUE
        );
        """,
    ),
    (
        "006_peer_key_row_guard",
        """
        -- A live row under a recorded name carries the recorded key_ref
        -- (#1987). This release's writes already do; the triggers bind a
        -- release that predates the record and writes the same file.
        CREATE TRIGGER IF NOT EXISTS peer_key_row_guard_insert
        BEFORE INSERT ON mcp_server_configs
        WHEN NEW.enabled AND EXISTS (
            SELECT 1 FROM peer_key_names
            WHERE name = NEW.mcp_server_id
              AND key_ref IS NOT json_extract(NEW.config_json, '$.tls.peer_identity.key_ref')
        )
        BEGIN
            SELECT RAISE(ABORT, 'the name is in the peer-key name record with another key_ref');
        END;

        CREATE TRIGGER IF NOT EXISTS peer_key_row_guard_update
        BEFORE UPDATE ON mcp_server_configs
        WHEN NEW.enabled AND EXISTS (
            SELECT 1 FROM peer_key_names
            WHERE name = NEW.mcp_server_id
              AND key_ref IS NOT json_extract(NEW.config_json, '$.tls.peer_identity.key_ref')
        )
        BEGIN
            SELECT RAISE(ABORT, 'the name is in the peer-key name record with another key_ref');
        END;
        """,
    ),
    (
        "007_group_records",
        """
        -- What the group API made (#2172). No foreign key: a member added to a
        -- group the file declares has no group row to name.
        CREATE TABLE IF NOT EXISTS mcp_server_groups (
            group_id TEXT PRIMARY KEY,
            strategy TEXT NOT NULL,
            min_healthy INTEGER NOT NULL DEFAULT 1,
            description TEXT
        );
        CREATE TABLE IF NOT EXISTS mcp_server_group_members (
            group_id TEXT NOT NULL,
            member_id TEXT NOT NULL,
            weight INTEGER NOT NULL DEFAULT 1,
            priority INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (group_id, member_id)
        );
        """,
    ),
    (
        "008_group_row_claims",
        """
        -- Whether a configuration file declared the group, or named the member
        -- in it (#2171). An older release ignores the column, and its inserts
        -- leave it NULL, which reads as unclaimed.
        ALTER TABLE mcp_server_groups ADD COLUMN claimed_by_file INTEGER;
        ALTER TABLE mcp_server_group_members ADD COLUMN claimed_by_file INTEGER;
        """,
    ),
    (
        "009_group_row_generations",
        """
        -- Which creation of a group a row is, and which one a member was added
        -- to (#2231). An older release ignores the column; NULL reads as 0.
        ALTER TABLE mcp_server_groups ADD COLUMN generation INTEGER;
        ALTER TABLE mcp_server_group_members ADD COLUMN generation INTEGER;
        """,
    ),
]


# Singleton database instance
_database: Database | None = None
_database_lock = threading.Lock()


def get_database(config: DatabaseConfig | None = None) -> Database:
    """Get or create the global database instance.

    Args:
        config: Optional configuration. Only used when creating new instance.

    Returns:
        Database instance
    """
    global _database
    with _database_lock:
        if _database is None:
            _database = Database(config)
        return _database


def set_database(database: Database) -> None:
    """Set the global database instance.

    Useful for testing with custom configurations.

    Args:
        database: Database instance to use
    """
    global _database
    with _database_lock:
        _database = database


async def initialize_database(config: DatabaseConfig | None = None) -> Database:
    """Initialize and return the database.

    Convenience function that gets the database and initializes it.

    Args:
        config: Optional database configuration

    Returns:
        Initialized database instance
    """
    db = get_database(config)
    await db.initialize()
    return db
