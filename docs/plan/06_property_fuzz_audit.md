# Property-Fuzz Audit and Wave Implementation Status

**Snapshot:** local `main` at `544dc75` after fast-forwarding from `origin/main` on 2026-11-21. The audit includes pre-existing local worktree changes; none were modified here. The Wave 6–8 documents are local, untracked planning artifacts and were left untouched.

## Executive Summary

The repository has several demonstrable invariant violations despite its focused unit suites passing. The highest-priority issue is cross-project code-search leakage. Wave 6 and Wave 8 proposals are not implemented; Wave 7 overlaps with existing foundations but is only partially implemented. No whole wave should be marked complete.

Hypothesis is not installed or declared in the development dependencies. The probes below used temporary, seeded generators and left no tests or harnesses in the repository.

## Demonstrated Findings

| ID | Rule under test | Observed result | Evidence and implication |
|---|---|---|---|
| SEARCH-01 — project isolation | Every result requested for project A must belong to A; adding project B must not change A's result set. | A seeded generator created 50 project pairs; all **50/50** searches for a B-only token while scoped to A returned B's file. | `src/cli_agent/search.py:486–495` retrieves FTS IDs without a project predicate, and `:535–539` fetches rows by ID alone. Filter sparse candidates and final row retrieval by project. Focused search suite: **7 passed**. |
| BREAKER-01 — non-negative cooldown | A malformed negative `Retry-After` must not shorten the configured cooldown after a 429. | **100/100** seeded negative retry hints allowed a request immediately after the breaker entered `OPEN`. Minimal probe: `Retry-After: -30`, 60-second configured cooldown, zero jitter. | `src/cli_agent/circuit_breaker.py:218–247` parses negative numbers; `_trip` uses the parsed delay. Reject or clamp negative hints before they affect cooldown. Focused breaker suite: **14 passed**. |
| DAG-01 — canonical file collisions | If two allowed-file spellings resolve to the same path, shared-file serialization must place their nodes in different tiers. | One counterexample in 2,000 generated graph inputs: `x2/../d2/d5/f5.py` versus `d2/d5/f5.py` remained in the same tier when auto-serialization was enabled. The matching noncanonical allowlist was then rejected by `write_file` after target resolution. | `src/cli_agent/team.py:247–263` and `src/cli_agent/tools.py:78–88, 174–208` normalize differently from the resolved write target. Share one root-aware normalizer or reject noncanonical paths before dispatch. Focused DAG suite: **11 passed**. |
| POLICY-01 — persistent writes | A policy class documented as read-only must not silently classify persistent writes as safe. | With a temporary SQLite store, `save_memory` persisted a row while `SecurityPolicy.check_permission` returned permitted with “Safe read-only tool auto-permitted.” | `src/cli_agent/security.py:49–64` classifies `save_memory` as `SAFE`; `src/cli_agent/tools.py:339–355` writes through `MemoryStore`. Decide whether this mutation needs a separate approval category; the current policy and behavior disagree. |
| TEST-01 — unit isolation | Unit tests must not write into a user's persistent database. | The default-HOME unit run failed at `tests/unit/test_tools.py:167` with “attempt to write a readonly database.” Running the suite with a temporary `HOME` avoided the failure, confirming the test uses the default global store. | `src/cli_agent/tools.py:24` creates a default `MemoryStore`; inject a `tmp_path` store in the tool-dispatch test. Otherwise a writable developer HOME can be mutated by the test. |
| LSP-01 — shutdown during startup | Stopping the LSP manager during subprocess startup must reap the process transport and its tasks. | The LSP tests and full unit suite emit an unraisable asyncio `BaseSubprocessTransport` warning during lifecycle cleanup. | `src/cli_agent/lsp.py:510–518, 689–710` cancels initialization and stops the loop; a spawn in progress may not yet be in `_clients` for cleanup. Ensure in-flight starts and reader tasks are awaited and reaped. LSP suite: **15 passed, 1 warning**. |

## Security Boundary Requiring a Product Decision

`read_file` successfully read an absolute file outside `worker_execution_scope` even with `allowed_files=[]`. Current code clearly enforces a **write** ACL, not a read ACL, so this is not classified as a confirmed defect without a stricter read-isolation requirement. Decide whether worker scopes should constrain reads; if yes, enforce a sandbox-root check on `read_file` and other read tools and test that rejected reads reveal no content.

## Wave Status Against the Repository

| Wave | Status | Existing capability versus proposed work |
|---|---|---|
| Wave 6.1 — Rust-accelerated core tooling | **Not implemented** | The proposed Rust-backed `rg`/`fd`/`ast-grep` wrappers and enhanced diff engine were not found. Existing Python file/search tools are not equivalent. |
| Wave 6.2 — LibSQL/Turso storage | **Not implemented** | Memory and session persistence use direct SQLite implementations; no shared LibSQL/Turso backend is present. |
| Wave 6.3 — declarative workflows | **Not implemented** | No workflow loader, checkpoint runtime, recipes, or `/workflow` command was found. The existing DAG swarm is a separate capability. |
| Wave 7 — persistent LSP daemon and semantic indexing | **Partially implemented** | Headless LSP diagnostics, hybrid FTS/RRF search, and a symbol graph exist. The proposed definition/references/code-action tools, fastembed/ONNX vector backend, and watcher-driven incremental index are not evidenced. Do not mark Wave 7 complete. |
| Wave 8 — OS sandbox, WASM, distributed swarm | **Not implemented** | Worker path scoping is not OS-level isolation of host files, network, or credentials; no WASM execution or cross-machine swarm runtime was found. |

The Wave 6–8 proposal files are not in the fetched `origin/main` diff and remain untracked locally. They were not edited. The original five-phase roadmap now links to this status instead of implying those later proposals are already completed.

## Verification Record

- After the fast-forward to `544dc75`, the full unit suite ran under a temporary `HOME`: **283 passed, 1 asyncio subprocess warning**.
- Without the temporary `HOME`, the restricted environment caused one unit-test failure because the tool test attempted to write to the default persistent memory database.
- Focused suites passed while the generated invariants above failed; passing examples do not establish the missing isolation, cooldown, or canonical-path rules.
