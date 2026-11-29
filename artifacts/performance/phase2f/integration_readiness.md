# Phase 2F — Integration readiness decision

## Decision

**Apta con condiciones:** Prototype B is suitable to continue toward a narrowly scoped, opt-in integration experiment after the conditions below are resolved. It is **not approved for production integration by this Phase 2F work**, and it is not suitable as the default provider today. Python remains the production provider.

The evidence is strongest for exact compatibility on the tested corpus and improved event-loop responsiveness when the native kernel runs in a worker. Persisted-content SHA-256 was fbbd67d7937b40f7b2424088645e09c0593469c0f5932952af3d9cae00fc47e7; search-result SHA-256 was d86a39f436bbeaaeaba20d0d9f69c53fa3a6d83342339809341f9dfcace92856. It is weak for a broad throughput claim: the persistence-inclusive median was not faster than Python, workloads above 10k were safety-skipped, and only one build/platform lane was tested.

## Evidence supporting continued investigation

| Criterion | Evidence | Boundary |
|---|---|---|
| Embedding correctness | 814-chunk output vector checksum matches bit-for-bit; synthetic 1k/5k/10k checksums match; storage row and search digests match | Finite inputs and one measured source snapshot |
| Reversible behavior | Python dispatcher remains available; missing/incompatible native extension can use Python fallback; Rust remains under experiments/rust_embeddings | Production dispatch/flag not implemented |
| Memory bound | 3-batch in-flight window, item+UTF-8 byte caps, incremental digest/sink; 5k tracemalloc peak 2.27 MB Python streaming, 1.44 MB B | Largest current-file AST, Python/Rust conversions, SQLite cache and allocator internals are outside the logical bound |
| Responsiveness | In 814-chunk probe, B-worker heartbeat median 7.0 ms vs Python-incremental 68.1 ms; during storage, per-run median heartbeat delay 28 ms vs 117 ms | Small sample; parser/SQLite/search remain synchronous and B storage throughput was not better |
| Failure handling | 21 focused tests; bounded queue/permits release; failures propagate; rollback and restart tested; active native work joined on cancellation | Tested schedules only; cancellation cannot preempt native call or synchronous I/O |
| Build | Fresh offline release build and extension import succeeded in Nix development environment | Linux x86_64/CPython 3.12 only |
| Performance | B median was lower in the isolated embedding-stream workload; 814 persistence-inclusive median was 2.804 s versus 2.787 s Python incremental | No demonstrated end-to-end indexing speedup; p95 based on 2–5 samples is weak |

## Minimal future architecture

No production code was changed. For a later approved experiment, preserve the existing asynchronous EmbeddingProvider contract in src/cli_agent/search.py:87–99:

- Keep FastLocalEmbeddingProvider as the always-available Python reference and default.
- Add a Rust adapter implementing the same query/text-batch methods; do not change callers or persisted JSON vectors.
- Select Rust only behind an explicit feature flag that defaults off.
- Handle extension absence or ABI/import incompatibility during adapter construction by retaining Python. Emit an observable reason category.
- Keep Python fallback for inputs the validated dispatcher does not accept. Do not turn unexpected native computation errors into silent success/fallback; propagate them so corruption and regressions remain visible.
- If Rust is enabled, submit blocking calculation to a bounded worker, retain the verified item/byte backpressure, and keep SQLite connections on their owning event-loop thread.
- Compare exact vector bits and persisted/search checksums before accepting the provider. If outputs differ, do not persist them.
- Rollback is disabling the flag and returning to the untouched Python implementation. No schema migration or reindexing is required for exact same vectors; changes to algorithm/Unicode semantics need a separate, explicit embedding-version decision.

This interface, flag name/location, logging contract, worker lifetime and shutdown policy are proposals only. No production feature flag or new runtime contract has been selected.

## Compatibility and packaging policy still needed

### Current measured lane

- CPython 3.12.15 on NixOS 26.11, Linux x86_64, glibc 2.44.
- Prototype B wheel: phase2e_native-0.1.0-cp312-cp312-manylinux_2_34_x86_64.whl, 270,254 bytes.
- Extracted extension: 664,240 bytes.
- Wheel build/import succeeded from temporary files without installing into the production virtual environment.
- The crate uses a CPython-minor-specific cp312 ABI; no abi3 guarantee was tested.
- Fresh release workspace build: 57 seconds using an empty external Cargo target directory; no-op incremental build against that directory: 0.9 seconds. The dependency cache was already available offline. Total scratch Cargo target was about 336 MB.

This proves only that one Linux x86_64 / CPython 3.12 lane can be built and imported. It does not establish support for other Python minors, Windows, macOS, ARM, musl, or older glibc. Choose those targets before setting release policy; do not advertise compatibility from this one wheel.

### Decisions requiring product/maintainer approval

1. **Corpus baseline:** preserve the historical 814 corpus by versioning the exact source snapshot, or make a new clean-HEAD 813 corpus baseline without rewriting historical reports.
2. **Runtime matrix:** which Python minors, operating systems, architectures and libc targets must ship; whether to keep per-minor wheels or investigate abi3.
3. **Activation:** feature-flag location/name, who may enable it, whether it is process-wide or per project, and diagnostic visibility.
4. **Fallback boundary:** which import/load errors are recoverable; unexpected kernel exceptions must remain visible rather than silently switching implementations.
5. **Worker policy:** maximum concurrent calls, queue capacity/byte budget, fairness for small queries, shutdown deadline, and what cancellation promises to callers.
6. **Embedding versioning:** persisted embeddings currently have no explicit algorithm/runtime version. Exact bit compatibility reduces immediate migration risk, but future algorithm or Unicode changes need a version/invalidation policy. Phase 2F made no storage change.
7. **Acceptance targets:** business-level latency, throughput, memory and event-loop SLOs. Use measurements by workload; do not invent percentage thresholds or treat the small-sample p95 as a service objective.

## Required gates before an integration experiment

1. Put the selected source snapshot and legacy fixtures under explicit versioned provenance, or formally adopt a new baseline.
2. Build/import/test wheels for each approved platform/Python lane using the project’s locked Nix/Cargo/Python setup.
3. Add continuous differential tests for exact vector bits, JSON persistence and representative search results against Python.
4. Keep the flag disabled by default; test Python fallback on missing extension and unsupported input; test visible propagation of unexpected Rust errors.
5. Exercise saturation, cancellation, startup/shutdown and memory caps at the selected production worker limits.
6. Run an opt-in canary on representative repository sizes and record real latency, CPU, RSS and heartbeat. Do not accept a Rust-only embedding win if synchronous parsing/storage still dominates the user-visible path.
7. Define observability and rollback before enabling the flag beyond a controlled test environment.

## Rollback and data safety

The safest rollback is an immediate flag-off path to the unchanged Python provider. The extension must not modify SQLite connections or perform persistence; callers own persistence and transactions. Keep the existing persisted-vector JSON representation. If any differential check fails, stop the experimental run before writing the affected batch and fall back only when the failure is a classified availability/compatibility condition—not when the native algorithm raises an unexpected error. Previously committed per-file transactions remain durable; recovery should re-index the affected file idempotently.

## Risks that remain

- The exact historical 814 source is a dirty local snapshot; full prior experimental suites rely on unversioned Phase 1B helper/golden files.
- 50k data was not measured under the preserved 384 MiB RSS cap.
- Synthetic scale runs had only two or three repetitions.
- Python parsing, synchronous SQLite/FTS5 and search-side JSON/cosine/ranking continue to execute on the event loop.
- Rust input and output conversion costs remain; Python tracemalloc does not account for Rust allocator memory.
- The executor, task cancellation, queue fairness and shutdown behavior have only one-worker controlled evidence.
- Only Linux x86_64, CPython 3.12 was built/imported; distribution across release targets is unknown.
- The persisted embedding rows do not identify the algorithm/Unicode runtime version.

## Approval boundary

Phase 2F closes here. Prototype B remains experimental. This document does not authorize production changes, packaging changes, a feature flag, schema changes, internal parallelism, release distribution, or deployment. A separate explicit approval is required before implementing the integration experiment.
