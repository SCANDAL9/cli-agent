# Wave 8: Sandboxed Execution, WebAssembly Runtime & Distributed Swarm

## 1. Executive Vision & Motivation

As `cli-agent` achieves autonomous multi-agent capability and workflow execution, safety, isolation, and distributed scalability become paramount:
1. **Untrusted Code Execution & Destructive Risk**: Running arbitrary build scripts, test suites, or external code generators directly on the host workstation risks accidental filesystem corruption, secret exfiltration, or environment poisoning.
2. **Container Overhead vs. Speed**: Docker containers introduce significant startup latency (800ms–2500ms) and high memory overhead, making per-task container sandboxing too slow for rapid TDD loops.
3. **Cross-Machine Autonomous Swarms**: Large operations (e.g. multi-repository migrations or full-stack integration suites) benefit from executing across multiple workstations or remote developer instances coordinated seamlessly.

Wave 8 introduces **zero-overhead local sandboxing** using native Linux isolation primitives (`bubblewrap` / namespaces) and lightweight **WebAssembly (Wasmtime/WASIX)** runtimes, coupled with **Distributed Swarm Coordination** via Turso/LibSQL synchronization.

---

## 2. Architecture & Modules

```
┌────────────────────────────────────────────────────────────────────────┐
│                        CLI-AGENT SWARM CORE                            │
└───────────────────┬────────────────────────────────┬───────────────────┘
                    │                                │
                    ▼                                ▼
       ┌────────────────────────┐      ┌────────────────────────┐
       │ Sandboxed Subprocess   │      │ WebAssembly Runtime    │
       │ Manager (bwrap / ns)   │      │ (Wasmtime Plugin Host) │
       └────────────┬───────────┘      └────────────┬───────────┘
                    │                               │
       ┌────────────┴───────────┐                   ▼
       ▼                        ▼            Safe, Cross-Platform
  Read-Only Host Root      Isolated Worktree   Tooling & Linter
  (Isolated /tmp & /net)   With Ephemeral Env  Plugins (<5ms startup)
```

### 2.1. Lightweight OS Sandboxing (`src/cli_agent/sandbox.py`)
- Leverages Linux unprivileged user namespaces and `bubblewrap` (`bwrap`) when available:
  - Mounts root filesystem `/` as strictly **read-only**.
  - Mounts dedicated ephemeral `/tmp` and only binds the specific Git worktree folder with read-write permissions.
  - Configurable network isolation: disables network sockets during test runs or untrusted command executions unless explicitly permitted.
  - Startup overhead: **<15ms** (compared to 1500ms+ for Docker).
- **Graceful Fallback**: If unprivileged user namespaces or `bwrap` are absent, falls back to strict path validation and POSIX permission checks.

### 2.2. WebAssembly (WASM/WASI) Tool Extensions
- Embedded `wasmtime` engine allowing community plugins, custom linters, and specialized tokenizers to run at near-native speed with absolute memory safety.
- Plugins cannot escape their WASI sandbox or access ungranted directories or environment secrets.

### 2.3. Distributed Multi-Node Swarm Coordination
- Extends Wave 5's DAG Swarm and Wave 6's Turso LibSQL Engine.
- Agents running on separate machines (e.g., CI server, developer desktop, cloud VM) communicate over synchronized LibSQL tables and EventBus webhooks.
- Master agent orchestrates tasks; distributed workers claim worktree jobs, execute tests in sandboxes, and push clean diffs back to the main repository.

---

## 3. High-Value Capabilities

1. **`run_sandboxed_command`**: Runs arbitrary shell commands with guaranteed isolation from host credentials (`~/.ssh`, `~/.aws`, `~/.config`).
2. **Deterministic Hermetic Builds**: Executes tests in clean environments free from host environment variable contamination.
3. **Distributed Batch Refactoring**: Distributes refactor pipelines across 10+ cores or remote nodes in parallel.

---

## 4. Verification & Safety Metrics

- **Sandbox Escape Prevention**: Verified through automated penetration tests (attempting read of `/root` and write to `/etc`).
- **Sandboxed Execution Latency Overhead**: Sub-25ms overhead over raw subprocess execution.
- **Resource Limits**: Strict CPU time and memory capping via Linux cgroups v2 / `prlimit`.
