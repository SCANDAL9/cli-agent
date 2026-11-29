# Phase 3A — Opt-in Rust provider integration

**Outcome: the reversible integration is implemented and functionally verified on the tested CPython 3.12/Linux lane, but application-level performance evaluation is incomplete. Keep Python as the default; do not make a performance claim from the pilot.**

The Rust provider is selected only by explicit configuration. The Python provider, embedding JSON format, database schema, and search ranking remain unchanged. The one end-to-end pilot hit the preserved 384 MiB RSS safety cap, so the four-mode comparison stopped after its first Python run.

Application integration and its focused tests are in commit `56820b8938198dc260dea7b7d28f8a1ff0a05bbe` (`feat: add opt-in Rust embedding provider`). The isolated benchmark runner is in `c3f898a936f667cc508056aff27f7887a0955440` (`test: add Phase 3A application benchmark harness`). Pre-existing unrelated worktree changes remain uncommitted and outside these units.

## What changed

| Area | Change | Boundary kept |
|---|---|---|
| Configuration | `[embeddings].provider` and `CLI_AGENT_EMBEDDING_PROVIDER`; default `python` | No root dependency or `uv_build` change |
| Provider adapter | Lazy Prototype B import, conservative Python dispatch, optional shadow comparison | Search depends only on the existing `EmbeddingProvider` contract |
| Lifecycle | One provider-owned worker, one active call plus two queued calls, item/UTF-8-byte limits, ordered close | No unbounded executor per request, no internal kernel parallelism |
| Rust binding | New owned-input methods release the GIL only while running the existing native pipeline | Existing API and algorithm retained; no Python objects cross into detached work |
| Observability | Local structured events for selection, load/fallback, queue/execution, batch sizes, cancellation, shutdown, and shadow digest comparison | No input text and no remote telemetry |

Prototype A, historical artifacts, and the Rust core remain in their experimental locations. The application imports only `src/cli_agent/rust_embedding_provider.py`; it does not import the experimental benchmark harness.

## Verification evidence

- **42 focused application/provider tests passed after the concurrency correction**, including default/config behavior, existing search and CLI tests, bounded queue, repeated cancellation, missing/incompatible extension behavior, and exact persisted-row/search parity on an isolated fixture.
- **155 experimental Python tests passed.**
- **13 Rust tests passed;** `cargo fmt --check`, Clippy with warnings denied, and release workspace build passed.
- A fresh release wheel built and installed with `uv pip --target` outside the repository for CPython 3.12: `phase2c_native-0.1.0-cp312-cp312-manylinux_2_34_x86_64.whl`, 279,438 bytes, SHA-256 `0bbad61e67dc6d463ca47d193b78d5665711cad13c587af427d5fdb5ec70dd7e`. The installed wheel imported and matched four inputs while `rustc` was absent from `PATH`.
- The independent high-risk review found a real B1 defect: a second cancellation during the native drain could release tracking while the worker still ran. The correction now keeps awaiting the same shielded future; the independent blocker-only recheck passed both single- and repeated-cancel probes (2 passed, 150,672 KiB peak, below the 393,216 KiB cap).
- A fresh independent offline Cargo test build in scratch was stopped at 393,420 KiB against the unchanged 393,216 KiB cap (exit 125). This is a resource-limited verification gap, not a test failure; no retry or cap increase occurred. The earlier in-workspace Rust suite still passed 13/13.
- An isolated differential probe matched Python for eight ASCII/Unicode/empty/surrogate examples. An isolated application fixture produced identical persisted JSON rows and complete search results for Python and Rust.
- With `rustc` absent from `PATH`, the configuration/provider suite passed **19 tests**. The Python-mode test proves it does not call the native loader. Missing and incompatible native modules were tested through injected loaders.
- `pyproject.toml` and the root `uv_build` setup are unchanged. After approval, `uv build --wheel` succeeded inside the existing Nix development shell using its isolated build environment, from the current dirty working tree (not a clean checkout). The resulting pure-Python wheel was 197,638 bytes (`cli_agent-0.1.0-py3-none-any.whl`, SHA-256 `2ab0777bd69ff8bdeee202de2cf0016d4bc596d19efb81236b8f180aefe56d4e`). Installing it with `uv pip --target --no-deps` and importing the installed package under CPython 3.12.15 succeeded; with `rustc` removed from `PATH`, configuration resolved to `python` and the native extension was not loaded. The full CLI workflow was not launched because the only application pilot already exceeded the preserved 384 MiB RSS cap before indexing.

## Application-path pilot and safety stop

The clean tracked HEAD at `afd4cf2` contains **813 chunks across 44 Python files / 718,405 bytes**, with source digest `241fa879e167e01ef1356cc63cad5091e1d7467992ae91c512aa2fa6daa762c7`. The historical dirty 814-chunk snapshot (`f67585e0…`) was not mixed into this experiment.

One exploratory Python-default pilot indexed the clean 813-chunk corpus into isolated SQLite storage and searched it. It reported 2.812 s index wall time, 1.881 s process CPU during indexing, 289 chunks/s, 83.8 ms to re-index `search.py` (31 chunks), and a 69.9 ms median across five warm queries. The scheduled query did not start until indexing finished; the single heartbeat sample was delayed by 2.72 s. Persisted-data and query-result digests are in `results.json`.

However, the process high-water RSS was already **776,696 KiB** at the pre-index sample, above the preserved **393,216 KiB (384 MiB)** cap. Attribution was not isolated, and this pilot also imported the dirty working-tree application containing unrelated pre-existing `main.py` changes. The pilot is therefore retained as a negative safety observation, not a valid performance baseline. No integrated-Python, Rust, shadow, or repeated run was started; the cap was not raised. The harness now refuses workload execution when its preflight sees the cap exceeded.

### Requested conclusions

1. **Same behavior with Rust disabled?** The tested provider/search path preserved exact vectors, persisted JSON rows, and search results. The entire CLI process was not independently clean-installed.
2. **Works without the extension?** The root wheel builds, installs, and imports without bundling the native extension; the default config is Python and the extension remains unloaded. Missing/incompatible extension fallback and 19 provider/config tests with `rustc` absent from `PATH` passed. Full CLI startup/workflow was not exercised under the memory safety cap.
3. **Production surface changed?** `config.py`, `main.py`, and `search.py`, plus the isolated adapter and the experimental PyO3 binding. No storage, ranking, or root packaging changes.
4. **Maintenance cost?** One adapter and a platform-specific optional wheel; the verified ABI is CPython 3.12 only. Compilation took 30.26 s in this run and the wheel is 279 KB.
5. **End-to-end speedup?** Not established. Only one safety-invalid Python pilot exists; Rust was not measured end-to-end.
6. **Responsiveness during real indexing?** The pilot observed a 2.72 s heartbeat delay with Python, but it is a single out-of-cap dirty-app run. There is no same-condition Rust comparison.
7. **Data/search compatibility?** Exact equality passed on the isolated integration fixture; no schema or serialization code changed. This is finite test evidence, not universal equivalence.
8. **Fallback conditions?** Missing, load-incompatible, and API-incompatible extension; unsupported input types; and per-item byte limit. Unexpected Rust computation failures propagate in Rust mode. Shadow mode logs its error and still returns Python's authoritative output.
9. **Rollback?** Configuration can select Python; the extension is optional; persisted JSON remains readable without migration. The integration fixture verifies the same data/search result through both providers.
10. **Keep the experiment?** The opt-in code is worth retaining for bounded, local validation only. No recommendation is made about a production default.
11. **Still pending?** Safe comparative end-to-end benchmarking; a full CLI smoke execution within the memory safety cap; platform/ABI policy; and decisions about application startup memory and production acceptance targets.

## Reproduction and limits

Use `artifacts/performance/phase3a/results.json` for exact versions, hashes, commands, raw pilot values, and test outcomes. The application benchmark runner lives at `experiments/rust_embeddings/phase3a/benchmark_application.py`; it defaults to three randomized/interleaved repetitions per mode and a 180-second child timeout, but its preserved RSS cap preflight currently stops this application-import lane before workload execution.

The 813 clean baseline is reproducible from the tracked commit. The 814 snapshot remains historical and local. Python `tracemalloc` does not measure Rust allocator memory; Linux `ru_maxrss` is process high-water RSS. The runner now samples child RSS from process start and stops at the inherited cap, then performs a second pre-workload HWM check; this hardening was not exercised by rerunning the stopped workload. The build was verified only for NixOS 26.11 / Linux x86_64 / host glibc 2.44 / CPython 3.12.15 / Unicode 15.0; no other ABI or platform is claimed.
