# Wave 6.1: Rust-Accelerated Core Tooling & Structural Rewriter

## 1. Context & Motivation

In large codebases, file search and tree walking in pure Python bottleneck developer productivity and agent autonomy:
- `search_code` in Python walks directory trees using `os.walk`, reads every file into memory, and compiles regular expressions. In a repo with 20,000 files, this takes 2.5–6.0 seconds and triggers high memory spikes.
- `list_directory` constructs deep tree representations with slow stat-calls, delaying directory exploration.
- Complex refactoring across dozens of files requires AST-aware pattern matching and replacement. Regular expressions fail on multiline structures, nested parentheses, and whitespace differences.

Modern workstations and developer distributions have access to high-performance native CLI tools written in Rust and C++ (`ripgrep`, `fd`, `ast-grep`, `difftastic`, `delta`). Integrating them directly with streaming subprocess parsers accelerates operations by **20x to 80x**.

---

## 2. Core Architectural Components

### 2.1. Native Tool Registry & Detector (`src/cli_agent/fast_tools.py`)

A centralized, cached probe inspects the host environment for available native accelerators upon runtime startup:

```python
class ToolCapability:
    has_ripgrep: bool
    has_fd: bool
    has_ast_grep: bool
    has_delta: bool
    has_difftastic: bool
```

### 2.2. Native Ripgrep Wrapper (`fast_search_code`)
- Executes `rg --json --context 1 --max-count <limit> <pattern> <path>`.
- Parses ripgrep's JSON streaming output lines (`begin`, `match`, `context`, `end`) without loading intermediate buffers.
- Features automatic PCRE2 multiline regex support, exclusion of `.gitignore` paths, binary file skipping, and sub-15ms response times.
- **Fallback**: If `rg` is unavailable or errors out, transparently routes to the existing `tools.py` Python regex walk.

### 2.3. Native FD-Find Wrapper (`fast_list_directory`)
- Executes `fd --hidden --exclude .git --max-depth <depth> . <path>`.
- Instantly returns sorted, structured directory trees with directory/file flags in <10ms.
- **Fallback**: Defaults to `os.scandir` / `os.walk` when `fd` or `fdfind` is missing.

### 2.4. Structural AST Rewriter via ast-grep (`ast_grep_replace`)
- Uses `sg run --pattern <pattern> --rewrite <replacement> --lang <lang>` for semantic, syntax-tree aware transformations.
- Unlike regex, matches AST nodes (e.g. replacing `foo($A, $B)` with `bar($B, $A)` safely across varying indentations, comments, and line breaks).
- Emits unified diffs for human-in-the-loop (HITL) review.

### 2.5. Enhanced Diffs (`delta` & `difftastic`)
- Tool responses for code edits (`edit_file`, `write_file`) format diffs using syntax-highlighted semantic diff utilities if present in terminal interactive sessions.

---

## 3. Data Flow Diagram

```
User / Agent Tool Call
          │
          ▼
┌───────────────────────────┐
│ fast_tools.search_code()  │
└─────────────┬─────────────┘
              │
      Is 'rg' available?
     /                  \
   YES                   NO
   /                      \
  ▼                        ▼
Run `rg --json`       Fallback: `os.walk` + `re`
Process JSON stream   Python string matching
  │                        │
  └───────────┬────────────┘
              ▼
   Normalized ToolResult
```

---

## 4. Preflight Health Integration

Wave 6.1 extends the `/doctor` command (`src/cli_agent/doctor.py`) with a dedicated "High-Speed Native Accelerators" inspection card, informing the developer which Rust binaries are active and offering package manager installation recommendations (`nix-env`, `apt`, `brew`, `pacman`, `cargo`).
