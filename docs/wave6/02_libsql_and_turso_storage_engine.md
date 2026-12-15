# Wave 6.2: LibSQL & Turso Unified Storage Engine

## 1. Context & Motivation

Persistent storage in `cli-agent` currently suffers from architectural fragmentation and operational concurrency limits:
- `memory.py`, `session.py`, `search.py`, and `code_graph.py` maintain separate SQLite database connections and duplicate schema creation logic.
- Under Wave 5's Concurrent DAG Swarm, parallel agents in ephemeral worktrees executing simultaneous writes trigger `sqlite3.OperationalError: database is locked`.
- Developer learnings, past debugging resolutions, and session summaries are locked inside a local machine's `~/.config/cli-agent/memory.db`. Switching machines, moving to cloud remote instances, or working inside containerized environments causes context amnesia.

**Turso / LibSQL** solves these problems:
1. **Drop-in SQLite Compatibility**: LibSQL is an open-source, backwards-compatible fork of SQLite supporting all existing queries and FTS5 syntax.
2. **Embedded Replica Architecture**: Read operations are served locally at sub-millisecond in-process speeds; writes are synchronized continuously to Turso cloud.
3. **High Concurrency**: Multi-process lock-free transactions enable parallel DAG workers to record memories and telemetry concurrently.
4. **Vector Search Ready**: Native LibSQL vector search extensions allow embedding queries directly in SQL without fragile in-memory caches.

---

## 2. Architectural Design

```
┌────────────────────────────────────────────────────────┐
│                   CLI-Agent Runtime                    │
│   (MemoryStore, SessionStore, CodeGraphStore, Bus)     │
└───────────────────────────┬────────────────────────────┘
                            │
                            ▼
              ┌───────────────────────────┐
              │   StorageEngine Interface │
              │  (Abstract Base Protocol) │
              └─────────────┬─────────────┘
                            │
             ┌──────────────┴──────────────┐
             ▼                             ▼
  ┌──────────────────────┐      ┌──────────────────────┐
  │ LocalSQLiteEngine    │      │ TursoLibSQLEngine    │
  │ • Zero dependencies  │      │ • Embedded replica   │
  │ • Pure sqlite3 WAL   │      │ • Cloud remote sync  │
  │ • In-process locking │      │ • High-concurrency   │
  └──────────────────────┘      └──────────────────────┘
```

### 2.1. Unified Storage Interface (`src/cli_agent/storage/base.py`)

Defines the contract:
- `execute(sql, params)` -> records
- `executemany(sql, params_list)`
- `execute_transaction(statements)`
- `create_fts_table(table_name, columns)`
- `close()`

### 2.2. Dual Backend Implementation

1. **`SQLiteEngine` (`src/cli_agent/storage/sqlite.py`)**:
   - Default when no remote Turso configuration is specified.
   - Operates on standard Python `sqlite3` using WAL mode, `busy_timeout=30000`, and optimized connection pooling.

2. **`TursoEngine` (`src/cli_agent/storage/turso.py`)**:
   - Activated when `TURSO_DATABASE_URL` is set in configuration.
   - Supports:
     - Remote-only connection mode (`libsql-client-py` / HTTP protocol).
     - Local embedded replica sync mode (writes push upstream, reads run locally against embedded file).

### 2.3. Migration & Refactoring of Existing Stores
- `MemoryStore` refactored to use `StorageEngine`.
- `SessionStore` refactored to use `StorageEngine`.
- Automatic migration script copying records from legacy `~/.config/cli-agent/memory.db` to the active storage engine on first launch.

---

## 3. Configuration & Secrets

Environment variables in `config.py`:
- `CLI_AGENT_STORAGE_BACKEND`: `"auto"` (default), `"sqlite"`, or `"turso"`.
- `TURSO_DATABASE_URL`: Remote Turso database URL (`libsql://...`).
- `TURSO_AUTH_TOKEN`: JWT authentication token.
- `TURSO_SYNC_INTERVAL`: Sync frequency in seconds (default: 30s).
