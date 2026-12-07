**core:** serialize SQLite schema migrations under `BEGIN IMMEDIATE` and execute
migration statements inside the transaction instead of via `executescript()`,
preventing `duplicate column name` and `UNIQUE constraint failed: _migrations.name`
errors when multiple connections or processes initialize the same database
concurrently; also retry the initial `PRAGMA journal_mode = WAL` switch briefly
when concurrent openers race on it
