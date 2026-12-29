"""Common database utilities for SQLite and PostgreSQL.

Provides shared connection management, schema migrations, and utilities
that can be reused across different stores (auth, events, knowledge base).
"""

import sqlite3
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Protocol

import structlog

from .database import _WAL_RETRYABLE_CODES, _split_sql_statements

logger = structlog.get_logger(__name__)


@dataclass
class SQLiteConfig:
    """SQLite database configuration.

    Attributes:
        path: Path to database file. Use ":memory:" for in-memory.
        enable_wal: Enable Write-Ahead Logging for better concurrency.
        busy_timeout_ms: Timeout for busy handler in milliseconds.
        foreign_keys: Enable foreign key constraints.
    """

    path: str = ":memory:"
    enable_wal: bool = True
    busy_timeout_ms: int = 5000
    foreign_keys: bool = True

    def __post_init__(self):
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)


@dataclass
class PostgresConfig:
    """PostgreSQL database configuration.

    Attributes:
        host: Database host.
        port: Database port.
        database: Database name.
        user: Database user.
        password: Database password.
        min_connections: Minimum pool connections.
        max_connections: Maximum pool connections.
    """

    host: str = "localhost"
    port: int = 5432
    database: str = "mcp_hangar"
    user: str = "mcp_hangar"
    password: str = field(default="", repr=False)
    min_connections: int = 2
    max_connections: int = 10


class IConnectionFactory(Protocol):
    """Protocol for database connection factories."""

    def get_connection(self) -> Any:
        """Get a database connection with no open transaction.

        Invariant: the yielded connection starts a caller's unit of work with a
        clean transaction state. The pooled implementations honour this on the
        way *in* (a returned connection is rolled back before reuse); callers are
        expected to honour it on the way *out* by ending whatever transaction
        they opened -- write paths ``commit()``/``rollback()`` explicitly, and
        read-only paths that only ``SELECT`` still ``commit()`` before yielding
        the connection back, so it is never handed to the next borrower "idle in
        transaction".
        """
        ...

    def close(self) -> None:
        """Close all connections."""
        ...


class SQLiteConnectionFactory:
    """Thread-safe SQLite connection factory.

    A file-backed database gets one connection per thread, from thread-local
    storage. No other thread touches that connection, so it needs no lock.

    An in-memory database gets one connection for the factory's whole life,
    because each new connection to `:memory:` is a new, empty database. Every
    thread therefore shares it, and `get_connection()` holds `self._lock` for as
    long as a caller has it. Two reasons, and either alone is enough:

    * One `sqlite3.Connection` is not safe to drive from two threads at once.
      From Python 3.12 the connection's statement cache can hand the same
      prepared statement to two threads running the same SQL, and one resets it
      under the other: the reader gets `InterfaceError: bad parameter or other
      API misuse`, a short row, or `NULL` where a value was stored.
    * A connection has a single transaction. A read on another thread would run
      inside a write's open transaction and see rows not yet committed, and its
      `commit()` would commit that write halfway through.

    The lock is re-entrant, so a caller that opens a second `get_connection()`
    block on the same thread, while its first is open, does not deadlock.
    """

    def __init__(self, config: SQLiteConfig):
        self._config = config
        self._local = threading.local()
        # Held for the whole `with get_connection()` body on the shared
        # in-memory connection, and by `close()`. Unused in file-backed mode.
        self._lock = threading.RLock()

        # For in-memory database, keep a persistent connection
        self._persistent_conn: sqlite3.Connection | None = None
        if config.path == ":memory:":
            self._persistent_conn = self._create_connection()

    def _create_connection(self) -> sqlite3.Connection:
        """Create a new database connection with proper settings."""
        conn = sqlite3.connect(
            self._config.path,
            check_same_thread=False,
            timeout=self._config.busy_timeout_ms / 1000,
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout = {self._config.busy_timeout_ms}")

            if self._config.foreign_keys:
                conn.execute("PRAGMA foreign_keys = ON")

            if self._config.enable_wal and self._config.path != ":memory:":
                _enable_wal_sync(conn, self._config.busy_timeout_ms)
        except BaseException:
            conn.close()
            raise

        return conn

    @contextmanager
    def get_connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Get a database connection for the current thread.

        For an in-memory database this is the one shared connection, and the
        caller holds `self._lock` until its `with` block ends. Everything done
        on the connection -- execute, fetch, commit -- must happen inside that
        block: fetch every row there, and never keep a cursor to read later,
        because by then another thread may be using the connection.

        Yields:
            sqlite3.Connection configured for use.
        """
        conn = self._persistent_conn
        if conn is not None:
            with self._lock:
                yield conn
            return

        if not hasattr(self._local, "connection") or self._local.connection is None:
            self._local.connection = self._create_connection()

        yield self._local.connection

    def close(self) -> None:
        """Close all connections.

        The shared in-memory connection is closed under `self._lock`, so it
        waits for a caller still inside `get_connection()`.
        """
        with self._lock:
            if self._persistent_conn:
                try:
                    self._persistent_conn.commit()
                except Exception:  # noqa: BLE001 -- infra-boundary: best-effort cleanup on close
                    pass
                self._persistent_conn.close()
                self._persistent_conn = None

        if hasattr(self._local, "connection") and self._local.connection:
            try:
                self._local.connection.commit()
                self._local.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:  # noqa: BLE001 -- infra-boundary: best-effort cleanup on close
                pass
            self._local.connection.close()
            self._local.connection = None


def _enable_wal_sync(conn: sqlite3.Connection, busy_timeout_ms: int) -> None:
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
                if timeout_clamped:
                    remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                    conn.execute(f"PRAGMA busy_timeout = {remaining_ms}")
                row = conn.execute("PRAGMA journal_mode").fetchone()
                if row is not None and str(row[0]).lower() == "wal":
                    return
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                conn.execute(f"PRAGMA busy_timeout = {remaining_ms}")
                timeout_clamped = True
                conn.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", None)
                is_retryable = isinstance(code, int) and (code & 0xFF) in _WAL_RETRYABLE_CODES
                if not is_retryable or time.monotonic() >= deadline:
                    raise
                sleep_for = min(delay, max(0.0, deadline - time.monotonic()))
                if sleep_for > 0:
                    time.sleep(sleep_for)
                delay = min(delay * 2, 0.1)
    finally:
        if timeout_clamped:
            conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")


#: One advisory-lock key for every piece of DDL this backend runs, so all of it
#: serializes against every other process pointed at the same database. An
#: arbitrary constant; only its uniqueness within the deployment matters, and
#: advisory locks live in their own namespace where nothing else can collide
#: with it. Fits a signed bigint, which is what PostgreSQL takes.
POSTGRES_SCHEMA_LOCK_KEY: Final = 7_902_331_477_119_284_101


def postgres_ddl(sql: str) -> str:
    """The same DDL, serialized against concurrent creators.

    **`CREATE TABLE IF NOT EXISTS` is not concurrency-safe in PostgreSQL.** Two
    sessions can both find the table absent, both proceed, and the loser dies on
    a system-catalog unique violation:

        duplicate key value violates unique constraint "pg_type_typname_nsp_index"
        DETAIL: Key (typname, typnamespace)=(events, 2200) already exists.

    Sequentially it is idempotent, which is why this survived every test and
    every single-gateway deployment. Concurrently it is a coin toss -- and a
    replica set is exactly a set of processes that start at the same moment
    against the same database. Measured on the first HA release candidate:
    `replicas: 3` against an empty database crashed **two of the three** pods on
    first boot, three times out of three. It self-heals on the restart, because
    by then the tables exist, so the deployment converges and the only trace is
    a restart counter and a PostgreSQL catalog error in a log nobody reads.

    The lock is taken *in the same transaction* as the DDL and released when it
    commits, so there is no unlock to forget and no second connection to hold.
    """
    return f"SELECT pg_advisory_xact_lock({POSTGRES_SCHEMA_LOCK_KEY});\n{sql}"


@contextmanager
def postgres_schema_lock(connection_factory: Any) -> Generator[None, None, None]:
    """Hold the DDL lock across work that runs on a *different* connection.

    For the one creator that cannot use `postgres_ddl`: `MigrationRunner` is
    dialect-agnostic and opens its own connection, so the lock cannot ride
    along in its transaction. A session-level lock on a connection of our own
    serializes it just the same -- every racer takes the same key first.

    Needs a second connection from the pool while this one is held, which the
    default `min_connections: 2` provides. A deployment that sets
    `max_connections: 1` would wait here forever, and that is a configuration
    no pooled backend can honour anyway.
    """
    with connection_factory.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT pg_advisory_lock({POSTGRES_SCHEMA_LOCK_KEY})")
        conn.commit()
        try:
            yield
        finally:
            with conn.cursor() as cur:
                cur.execute(f"SELECT pg_advisory_unlock({POSTGRES_SCHEMA_LOCK_KEY})")
            conn.commit()


class PostgresConnectionFactory:
    """PostgreSQL connection factory with connection pooling.

    Uses psycopg2 ThreadedConnectionPool for thread-safe connections.
    """

    def __init__(self, config: PostgresConfig):
        self._config = config
        self._pool = None

    def _ensure_pool(self):
        """Lazily create connection pool."""
        if self._pool is None:
            try:
                import psycopg2  # noqa: F401
                from psycopg2 import pool
            except ImportError as e:
                raise ImportError(
                    "psycopg2 is required for PostgreSQL. Install with: pip install psycopg2-binary"
                ) from e

            self._pool = pool.ThreadedConnectionPool(
                minconn=self._config.min_connections,
                maxconn=self._config.max_connections,
                host=self._config.host,
                port=self._config.port,
                database=self._config.database,
                user=self._config.user,
                password=self._config.password,
            )

    @contextmanager
    def get_connection(self) -> Generator[Any, None, None]:
        """Get a database connection from the pool.

        Yields:
            psycopg2 connection.
        """
        self._ensure_pool()
        assert self._pool is not None
        conn = self._pool.getconn()
        try:
            yield conn
        finally:
            if self._pool:
                self._pool.putconn(conn)

    def close(self) -> None:
        """Close the connection pool."""
        if self._pool:
            self._pool.closeall()
            self._pool = None


class MigrationRunner:
    """Runs database migrations in order.

    Supports both SQLite and PostgreSQL via connection factory.
    """

    def __init__(
        self,
        connection_factory: IConnectionFactory,
        migrations: list[dict],
        table_name: str = "schema_migrations",
    ):
        """Initialize migration runner.

        Args:
            connection_factory: Factory for database connections.
            migrations: List of migration dicts with 'version', 'name', 'sql'.
            table_name: Name of migrations tracking table.
        """
        self._conn_factory = connection_factory
        self._migrations = sorted(migrations, key=lambda m: m["version"])
        self._table_name = table_name

    def run(self) -> int:
        """Run pending migrations.

        Returns:
            Number of migrations applied.
        """
        with self._conn_factory.get_connection() as conn:
            if hasattr(conn, "executescript"):
                return self._run_sqlite(conn)

            # Create migrations table
            self._ensure_migrations_table(conn)

            # Get current version
            current_version = self._get_current_version(conn)

            # Apply pending migrations
            applied = 0
            for migration in self._migrations:
                if migration["version"] > current_version:
                    self._apply_migration(conn, migration)
                    applied += 1

            return applied

    def _run_sqlite(self, conn: sqlite3.Connection) -> int:
        """Apply pending SQLite migrations in one `BEGIN IMMEDIATE` transaction.

        An already-migrated file is recognised with plain reads, so a store that
        starts while another connection is writing does not wait for it.
        Otherwise the write lock is taken before the version is read, so
        runners racing on one file apply each migration once. Statements run
        one by one because `executescript()` commits on its own and would drop
        the lock, and a failure rolls back every migration of the run. Inside
        the transaction `PRAGMA foreign_keys = OFF` is a no-op and `VACUUM`
        cannot run, so a migration must not rely on either.
        """
        target = max((m["version"] for m in self._migrations), default=0)
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (self._table_name,)
        ).fetchone()
        if table is not None and self._get_current_version(conn) >= target:
            return 0

        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        try:
            self._ensure_migrations_table(conn, commit=False)
            current_version = self._get_current_version(conn)
            pending = [m for m in self._migrations if m["version"] > current_version]
            for migration in pending:
                logger.info("applying_migration", version=migration["version"], name=migration["name"])
                for statement in _split_sql_statements(migration["sql"]):
                    conn.execute(statement)
                conn.execute(
                    f"INSERT INTO {self._table_name} (version, name, applied_at) VALUES (?, ?, ?)",
                    (migration["version"], migration["name"], datetime.now(UTC).isoformat()),
                )
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise

        for migration in pending:
            logger.info("migration_applied", version=migration["version"], name=migration["name"])
        return len(pending)

    def _ensure_migrations_table(self, conn, commit: bool = True) -> None:
        """Create migrations tracking table if not exists."""
        cursor = conn.cursor()
        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {self._table_name} (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
        """
        )
        if commit:
            conn.commit()

    def _get_current_version(self, conn) -> int:
        """Get the current schema version."""
        cursor = conn.cursor()
        cursor.execute(f"SELECT MAX(version) FROM {self._table_name}")
        row = cursor.fetchone()
        return row[0] if row and row[0] else 0

    def _apply_migration(self, conn, migration: dict) -> None:
        """Apply a single migration."""
        cursor = conn.cursor()

        logger.info(
            "applying_migration",
            version=migration["version"],
            name=migration["name"],
        )

        # Execute migration SQL
        if hasattr(conn, "executescript"):
            # SQLite
            conn.executescript(migration["sql"])
        else:
            # PostgreSQL
            cursor.execute(migration["sql"])

        # Record migration
        cursor.execute(
            (
                f"INSERT INTO {self._table_name} (version, name, applied_at) VALUES (?, ?, ?)"
                if hasattr(conn, "executescript")
                else f"INSERT INTO {self._table_name} (version, name, applied_at) VALUES (%s, %s, %s)"
            ),
            (migration["version"], migration["name"], datetime.now(UTC).isoformat()),
        )

        conn.commit()

        logger.info(
            "migration_applied",
            version=migration["version"],
            name=migration["name"],
        )


def create_connection_factory(
    driver: str,
    sqlite_config: SQLiteConfig | None = None,
    postgres_config: PostgresConfig | None = None,
) -> IConnectionFactory:
    """Create appropriate connection factory based on driver.

    Args:
        driver: Database driver ("sqlite" or "postgresql").
        sqlite_config: SQLite configuration (if driver is sqlite).
        postgres_config: PostgreSQL configuration (if driver is postgresql).

    Returns:
        Connection factory for the specified driver.

    Raises:
        ValueError: If unknown driver or missing config.
    """
    if driver == "sqlite":
        if sqlite_config is None:
            sqlite_config = SQLiteConfig()
        return SQLiteConnectionFactory(sqlite_config)

    elif driver in ("postgresql", "postgres"):
        if postgres_config is None:
            postgres_config = PostgresConfig()
        return PostgresConnectionFactory(postgres_config)

    else:
        raise ValueError(f"Unknown database driver: {driver}")
