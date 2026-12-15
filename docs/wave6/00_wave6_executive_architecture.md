# Wave 6: High-Speed Native Core, Storage Engine & Autonomous Workflows

## 1. Executive Vision & Problem Statement

As `cli-agent` evolved through Wave 5, it gained sophisticated capabilities: a reactive multi-agent swarm, headless LSP bridges, dynamic worktrees, and asynchronous event buses. However, the operational reality revealed critical architectural bottlenecks:

1. **Python Tooling Bottlenecks**: `list_directory`, `search_code`, and code inspections rely on synchronous or thread-bound Python routines (`os.walk`, regex matching line-by-line). In medium-to-large repositories, file discovery and pattern matching consume hundreds of megabytes of RAM and induce freezes of 1,500ms to 5,000ms.
2. **Database Concurrency Contention**: SQLite in local single-file mode (`~/.config/cli-agent/memory.db`) throws `OperationalError: database is locked` when multi-agent DAG workers in ephemeral worktrees attempt concurrent writes. Moreover, memories and sessions are isolated per physical machine with no distributed replication.
3. **Absence of Deterministic Engineering Pipelines**: While the agent can improvise steps reactively, complex multi-stage tasks (TDD implementation, automated migrations, vulnerability remediation, release cut) lack a structured, stateful, resumable workflow engine with rollback checkpoints.
4. **Sub-optimal Code Diffing & Structural Rewriting**: Diff calculation and structural pattern replacements lack the semantic precision and speed of dedicated tools (`delta`, `difftastic`, `ast-grep`).

Wave 6 re-architects the foundation of `cli-agent` into a native-accelerated, cloud-replicated, workflow-driven powerhouse without sacrificing pure-Python portability.

---

## 2. Wave 6 Scope & Sub-Wave Structure

Wave 6 is organized into four complementary architectural increments:

```
┌─────────────────────────────────────────────────────────────────────────────────────────┐
│                                WAVE 6 ARCHITECTURE SUITE                                │
├───────────────────────────┬───────────────────────────┬─────────────────────────────────┤
│ Wave 6.1: Rust Tooling    │ Wave 6.2: LibSQL & Turso  │ Wave 6.3: Autonomous Workflows  │
│ • ripgrep (rg) streaming  │ • Unified StorageEngine   │ • Declarative YAML/TOML DAGs    │
│ • fd-find file discovery  │ • Embedded LibSQL replica │ • Preconditions & Verify Gates  │
│ • ast-grep & difftastic   │ • Cloud Turso sync        │ • Git ephemeral checkpoints     │
│ • Graceful Py fallback    │ • Vector index support    │ • Interactive REPL runners      │
├───────────────────────────┴───────────────────────────┴─────────────────────────────────┤
│ Wave 6.4: Unified High-Velocity Developer Experience & Verification                     │
│ • Integrated benchmarks (hyperfine) • Preflight /doctor verification • Full coverage    │
└─────────────────────────────────────────────────────────────────────────────────────────┘
```

- **Wave 6.1: Rust-Powered High-Speed Tool Belt & Structural Rewriter** (`01_rust_accelerated_core_tooling.md`): Native execution wrappers for `ripgrep`, `fd`, `ast-grep` (`sg`), and `difftastic`/`delta` with automatic fallback to pure Python.
- **Wave 6.2: LibSQL & Turso Distributed Storage Engine** (`02_libsql_and_turso_storage_engine.md`): Unified storage abstraction layer replacing disconnected SQLite files, enabling zero-lock concurrent swarm writes, vector indexing, and remote multi-device replication.
- **Wave 6.3: Autonomous Declarative Workflows Engine** (`03_autonomous_declarative_workflows.md`): Deterministic pipeline runtime with step graphs, verify gates, auto-rollback checkpoints, and pre-built engineering recipes.
- **Wave 6.4: Verification Matrix, Benchmarking & Tooling Health** (`04_wave6_verification_matrix.md`): Comprehensive test suite, stress benchmarks, and system health checks.

---

## 3. Wave 7 & Wave 8 Strategic Horizon

To satisfy the broader architectural expansion requested:

- **Wave 7: Semantic Code Intelligence & Deep Indexing Layer**
  - Continuous incremental code intelligence using native LSP language servers (Pyright, Rust-Analyzer, gopls, tsserver) managed via background daemon.
  - Native embedding models (`bge-small-en-v1.5` / `all-MiniLM-L6-v2`) cached in LibSQL vector tables for sub-5ms semantic code search.
  - Multi-file semantic impact analysis graphs before executing destructive changes.

- **Wave 8: Autonomous Sandboxed Execution & Agent Orchestration (Micro-Containers & WebAssembly)**
  - Optional zero-overhead isolated execution using Linux namespaces / `bwrap` (Bubblewrap) or WebAssembly (Wasmtime) for untrusted code execution.
  - Multi-agent swarm distributed across networked nodes via LibSQL synchronization and event streaming.

---

## 4. Architecture Invariants & Standards

1. **Zero Mandatory External Binaries**: All native tooling (`rg`, `fd`, `sg`, `difft`, Turso) is strictly additive. If a developer runs `cli-agent` in a minimal environment without these binaries, the system automatically falls back to internal pure-Python routines with zero user-facing breakage.
2. **Strict Type Safety**: 100% adherence to `mypy --strict` and complete docstrings with type hints.
3. **Async-First Execution**: No long-running synchronous subprocess calls on the main thread; all CLI and database operations are executed via non-blocking `asyncio.create_subprocess_exec` or dedicated worker threads.
4. **Resilience & Idempotence**: Workflows and tool operations must be idempotent and support clean state rollbacks on execution failures.
