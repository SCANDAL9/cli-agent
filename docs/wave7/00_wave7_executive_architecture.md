# Wave 7: Deep Semantic Code Intelligence, Persistent LSP Daemon & Vector Graph

## 1. Executive Vision & Motivation

While Wave 5 introduced a reactive multi-agent team and a headless single-turn LSP bridge (`lsp.py`), large-scale software engineering requires **continuous, deep semantic code comprehension**:
1. **Cold-start Re-indexing Overhead**: Current AST and Tree-Sitter parsing runs per request or rebuilds indices on demand. In large polyglot repositories, this generates redundant CPU spikes and latency.
2. **Beyond Plain Text and FTS5**: Sparse keyword matching (BM25/FTS5) misses conceptual equivalents (e.g. searching for "token rate limit recovery" won't find `exponential_backoff_retry` unless exact words match).
3. **Multi-Language LSP Daemon Management**: A true autonomous agent must not just call an LSP server ephemerally; it needs a persistent background daemon managing `pyright`, `rust-analyzer`, `gopls`, `zls`, and `typescript-language-server`, continuously receiving document diagnostics, code actions, and type definitions without warm-up delays.

Wave 7 builds a persistent semantic intelligence layer connecting Tree-Sitter ASTs, fast vector embeddings, and persistent LSP daemons into an ultra-low-latency code graph.

---

## 2. Core Architecture Modules

```
┌────────────────────────────────────────────────────────────────────────┐
│                        CLI-AGENT RUNTIME                               │
└───────────────────┬────────────────────────────────┬───────────────────┘
                    │                                │
                    ▼                                ▼
       ┌────────────────────────┐      ┌────────────────────────┐
       │ Persistent LSP Daemon  │      │ Incremental Code Graph │
       │ Manager (lsp_daemon.py)│      │ & Vector Index (LibSQL)│
       └────────────┬───────────┘      └────────────┬───────────┘
                    │                               │
        ┌───────────┴───────────┐       ┌───────────┴───────────┐
        ▼                       ▼       ▼                       ▼
   Pyright /             Rust-Analyzer /  Embedding Engine      Persistent
   tsserver (Python/TS)  gopls (Rust/Go)  (fast-embed / ONNX)   Vector Store
```

### 2.1. Persistent LSP Daemon Manager (`src/cli_agent/lsp_daemon.py`)
- Maintains warm background processes for language servers detected in the workstation.
- Supports JSON-RPC 2.0 full duplex over standard I/O with automatic crash recovery.
- Maintains open document buffers (`textDocument/didOpen`, `textDocument/didChange`) to compute real-time diagnostics before files are even saved to disk.
- Provides immediate answers (<10ms) to:
  - `textDocument/definition` (precise symbol jump).
  - `textDocument/references` (exhaustive project-wide callers).
  - `textDocument/codeAction` (automatic imports and quick-fixes).
  - `textDocument/publishDiagnostics` (immediate feedback on syntax/type errors).

### 2.2. Fast Local Vector Embeddings & Hybrid Search (`src/cli_agent/semantic_index.py`)
- Integrates local fast embedding runtimes (`fastembed` or ONNX-accelerated quantized models like `bge-small-en-v1.5` or `all-MiniLM-L6-v2`) requiring zero external API keys or cloud roundtrips.
- Pairs with LibSQL's vector index extension or an in-process Annoy/HNSW index.
- Combines sparse FTS5 (exact keywords, symbol names) and dense vector similarity (intent, concept) using Reciprocal Rank Fusion (RRF).

### 2.3. Incremental Symbol & Dependency Graph
- Observes filesystem changes via native file watchers (using `watchexec` or Linux `inotify`).
- Incrementally updates symbol definitions, caller hierarchies, and import graphs only for modified files, reducing index update times from seconds to <5ms.

---

## 3. High-Value Agent Tool Additions

1. `semantic_search_code`: Queries code intent semantically (e.g., "where are auth tokens refreshed?").
2. `get_symbol_call_tree`: Traces upstream callers and downstream callee chains across multiple files.
3. `get_type_hierarchy`: Inspects base classes, derived implementations, and interface contracts.
4. `apply_code_action`: Applies LSP-recommended automated fixes (import resolution, uncalled coroutine warnings).

---

## 4. Verification & Success Metrics

- **Semantic Query Latency**: <50ms for top-5 code chunks across 50,000 LOC.
- **Diagnostic Turnaround**: <25ms from file modification to receiving LSP type errors.
- **Memory Footprint**: Background daemon idle RAM capped under 180MB.
