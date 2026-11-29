# Phase 3A integration decision

## Decision

**Readiness: conditionally suitable to retain as a local opt-in experiment.** No provider-default recommendation is made in this phase; Python remains the existing default. The end-to-end comparison could not be completed safely.

The integration is reversible and does not change persisted data. Retain it only behind the explicit provider setting while the outstanding package-install and RSS questions remain visible.

## Evidence by criterion

| Criterion | Result | Evidence / caveat |
|---|---|---|
| Python default | **Pass, finite tests** | Config defaults to `python`; the tested engine fixture produced identical persisted vectors and full search results. |
| No native extension selected | **Pass for provider path** | Python mode does not call the native loader; 19 config/provider tests passed with `rustc` absent from `PATH`. A full root-package installation was not exercised. |
| Explicit Rust mode | **Pass on one lane** | CPython 3.12.15 extension built and imported on NixOS/Linux x86_64. No other ABI or platform is claimed. |
| Compatibility and rollback | **Pass on tested fixture** | JSON rows and search results matched; Python mode can be selected without changing storage or migrating rows. This is finite, not universal, evidence. |
| Worker lifecycle | **Pass for tested schedules** | Independent review caught and corrected repeated cancellation releasing tracking early. The targeted single/repeated-cancel recheck passed; queue bounds, bounded batches, and orderly close are also tested. Not a proof of race freedom for every schedule. |
| Build/install without Rust | **Partial** | From the current dirty working tree (not a clean checkout), the root pure-Python wheel built under the existing Nix shell's isolated `uv_build`, installed into a temporary target, and imported under CPython 3.12.15 with `rustc` absent from `PATH`, default provider `python`, and no native module loaded. Nineteen provider/config tests also passed without `rustc`. Full CLI startup/workflow remains untested under the inherited RSS cap. |
| End-to-end benefit | **Not established** | One Python-only pilot exceeded the inherited 384 MiB RSS cap. No Rust, integrated-Python, or shadow performance comparison was run after that. |
| Maintenance surface | **Contained but nonzero** | One Python adapter, provider selection/factory/lifecycle seam, new PyO3 methods, and a CPython-specific wheel. Every additional Python/OS/architecture lane needs a build and differential test. |

## Integration map

1. `EmbeddingProvider` remains the application-facing strategy. `HybridSearchEngine` does not import PyO3 or know extension names.
2. `load_config` reads `[embeddings].provider` and then lets `CLI_AGENT_EMBEDDING_PROVIDER` override it. Allowed values are `python`, `rust`, and `shadow`; omission means `python`.
3. `main._configure_embedding_provider` configures the existing lazy singleton factory before application search starts. Python selection installs no native factory. Rust/shadow selection imports the Python adapter but still delays native module import until the first compatible embedding call.
4. `RustEmbeddingProvider` owns the bounded executor and the fallback rules. `HybridSearchEngine.aclose` forwards close; the CLI wrapper closes the engine before its event loop ends.
5. In `shadow`, Python's result is returned and persisted. Rust only computes a bounded comparison sample; mismatches/errors are logged locally without the input text.

## Fallback and error policy

| Condition | Rust mode | Shadow mode |
|---|---|---|
| Extension module missing | Log `extension_missing`, use Python | Log comparison skipped, return Python |
| Import/dynamic loader failure | Log `extension_incompatible`, use Python | Log comparison skipped, return Python |
| Required native function absent | Log `extension_api_incompatible`, use Python | Log comparison skipped, return Python |
| Non-exact built-in text/container type or unsupported batch | Use Python | Skip comparison; return Python |
| One text exceeds 128 KiB UTF-8 | Use Python for that text without truncation | Skip/limit sample; return Python |
| Unexpected native computation failure | Propagate it; do not conceal a kernel defect | Log error; retain Python as authoritative result |
| Python/native mismatch in shadow | Not applicable | Log `mismatch` plus vector digests; never substitute Rust output |

Logs are local structured Python events only. They do not include source text, and no remote telemetry was added.

## Local activation and rollback

Rust stays inactive unless explicitly selected. The release extension is optional and is not part of root project dependencies or `uv_build` configuration.

```bash
# Select the reference/default implementation for one run or shell.
CLI_AGENT_EMBEDDING_PROVIDER=python <usual-cli-agent-command>

# Opt into Rust only after building/importing the CPython 3.12 experimental wheel.
CLI_AGENT_EMBEDDING_PROVIDER=rust <usual-cli-agent-command>

# Compare one bounded sample while Python remains authoritative.
CLI_AGENT_EMBEDDING_PROVIDER=shadow <usual-cli-agent-command>
```

The environment variable takes precedence over TOML. To roll back: set it to `python` (or remove the `[embeddings]` override), stop the process so its provider shuts down, and optionally remove the local extension wheel. Existing JSON vectors remain readable and searchable; no migration is required. The isolated fixture verified exact stored-vector and search-result parity for the tested examples.

## Risks and decisions still open

- **RSS gate:** The application-path pilot reported a 776,696 KiB high-water value before engine construction, compared with the inherited 393,216 KiB cap. Cause and current-vs-high-water attribution were not isolated. The benchmark runner now refuses work above the cap. Do not raise the cap; first determine whether a safe, attributable app-startup path can be measured.
- **Independent Rust rebuild:** A fresh offline Cargo test in the verifier's scratch tree was stopped at 393,420 KiB, 204 KiB above the unchanged cap. Earlier Rust tests and release build passed in the project workspace; the scratch rebuild is an incomplete proof due to resources, not a reported Rust assertion failure.
- **CLI execution:** The pure-Python root wheel was built, temporarily installed, and imported successfully without the native extension; the normal provider/config suite passed with `rustc` absent from `PATH`. A full CLI startup/workflow was not attempted because the application-path pilot had already exceeded the unchanged 384 MiB RSS cap before indexing. Do not launch it through the benchmark harness until safe, attributable headroom is established.
- **Platform policy:** Only CPython 3.12 / Linux x86_64 was built. The wheel is `cp312-cp312`, `manylinux_2_34_x86_64`; there is no `abi3` claim. Python 3.14, other Python minor versions, macOS, Windows, musl, and other CPU architectures remain unverified.
- **Unicode/runtime versioning:** Tested against CPython 3.12.15 and Unicode 15.0 tables. Persisted embeddings have no algorithm/runtime version field; changes to Unicode tables or embedding behavior need an explicit invalidation/version policy before broader rollout.
- **Responsiveness:** The one pilot observed substantial heartbeat delay under Python, but it was a single out-of-cap run. There is no matched Rust result. Tree-sitter, persistence, and search-side SQLite/JSON/cosine/ranking remain synchronous and can still block the event loop.
- **Service targets:** No application SLO for startup, latency, throughput, RSS, fallback rate, or shutdown has been approved. Phase 3A invents none.

## Required before any wider canary

1. Once application startup can be measured safely within the inherited cap, run a bounded CLI smoke execution from the temporary pure-Python wheel with no native extension and no Rust toolchain.
2. Establish a clean, attributable application-import RSS preflight within the existing cap; otherwise stop the full application benchmark and request a revised safety decision rather than raising the cap.
3. Only after those gates pass, run interleaved Python-original, integrated-Python, Rust, and shadow workloads on isolated 813-chunk storage. Report invalid/incomplete runs and do not mix the historical 814 corpus.
4. Keep Rust opt-in and retain Python as the authoritative rollback path until the user explicitly approves any product/default change.
