# Wave 6.4: Verification Matrix & High-Velocity Benchmarking

## 1. Overview & Objectives

Wave 6 introduces performance-critical native tooling, distributed storage synchronization, and a deterministic workflow execution engine. This verification matrix establishes rigorous criteria to ensure:
- Sub-millisecond latency gains are realized and measured.
- Zero breaking changes occur when running on environments without optional native binaries.
- SQLite-to-Turso data migration is lossless and transactions remain ACID-compliant during parallel agent swarm execution.
- Workflows cleanly roll back on failures without leaving dirty git states or orphan processes.

---

## 2. Benchmark & Performance Targets

| Operation | Wave 5 Baseline (Pure Python / SQLite) | Wave 6 Target (Rust Core / LibSQL) | Benchmark Tool |
| :--- | :--- | :--- | :--- |
| **Code Search (20,000 files)** | ~2,800 ms (os.walk + re) | **< 35 ms** (ripgrep streaming) | `hyperfine` |
| **Directory Scan (depth=4)** | ~450 ms (os.scandir tree) | **< 15 ms** (fd-find native) | `hyperfine` |
| **AST Structural Replace (50 files)** | ~1,200 ms (custom AST parse/print) | **< 60 ms** (ast-grep native) | `hyperfine` |
| **Concurrent Memory Writes (8 workers)** | Database Locked / Contention error | **0 errors, < 10ms per write** | `pytest -m concurrent` |
| **Workflow Step Verification (gate)** | Manual prompt review (~15s) | **< 120 ms** (automated verify gate) | Pytest async |

---

## 3. Unit & Integration Test Suites

### 3.1. Wave 6.1: Rust Core Tools (`tests/test_fast_tools.py`)
- `test_tool_capability_detection`: Verifies detection of `rg`, `fd`, `sg`, `difft`, and `delta`.
- `test_fast_search_code_ripgrep_matches`: Verifies ripgrep output matches expected lines and contexts accurately.
- `test_fast_search_code_fallback_on_missing_binary`: Mocks missing `rg` in PATH; ensures fallback to pure Python yields identical match results.
- `test_fast_list_directory_matches_python_walk`: Validates that `fd` directory tree conforms exactly to legacy `list_directory` schema.
- `test_ast_grep_structural_replacement`: Tests semantic syntax replacement on test fixtures.

### 3.2. Wave 6.2: Storage Engine & Turso (`tests/test_storage_engine.py`)
- `test_sqlite_engine_wal_and_transactions`: Validates atomic commit/rollback behavior.
- `test_concurrent_swarm_memory_writes`: Fires 10 concurrent async tasks writing to `MemoryStore` simultaneously; asserts 0 lock errors.
- `test_fts5_memory_search_compatibility`: Verifies full-text search syntax and relevance ranking works identically on SQLite and LibSQL.
- `test_storage_backend_factory_auto_fallback`: Verifies graceful fallback to local SQLite when remote Turso credentials are not configured.

### 3.3. Wave 6.3: Autonomous Workflows (`tests/test_workflows.py`)
- `test_workflow_loader_validates_yaml_schema`: Tests validation of well-formed and malformed workflow definition files.
- `test_workflow_runner_sequential_execution`: Runs a multi-step test workflow asserting order of execution and state variable passing.
- `test_workflow_verify_gate_failure_and_rollback`: Tests a workflow where step 3 fails a verify gate, ensuring git state is cleanly restored to the pre-run checkpoint.
- `test_workflow_repl_commands`: Tests `/workflow list`, `/workflow describe`, and `/workflow run` commands.

---

## 4. Test Execution Command

All tests are executed within the standard project quality pipeline:

```bash
# 1. Run unit and integration tests
uv run pytest tests/test_fast_tools.py tests/test_storage_engine.py tests/test_workflows.py -v

# 2. Strict typing verification
uv run mypy --strict src/ tests/

# 3. Code formatting & linting
uv run ruff check src/ tests/
```
