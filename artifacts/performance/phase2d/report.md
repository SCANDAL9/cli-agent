# Phase 2D — Compatibility, scale, and architecture decision

**Decision:** Keep Python as the production implementation. Continue Prototype B only as an isolated research candidate, guarded by the conservative Python fallback. The scale evidence favors B for embeddings, but the 50k study is partial, Unicode support has ongoing maintenance cost, and the current shell could not rebuild the extension.

## What was tested

The original 814-chunk corpus contains 44 Python files and has source SHA-256 `f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc`. Experiments used embedding dimension 64 and separate real, cyclic replicated-real, repeated-token synthetic, distinct-token synthetic, and generated-Python indexing workloads. Synthetic strings preserve the source-length sequence; workload hashes, token and Unicode distributions, generation seeds, and raw measurements are in [results.json](results.json).

| Environment | Observed value |
|---|---|
| Python | CPython 3.12.15; Unicode database 15.0.0 |
| OS / architecture | Linux 6.18.57, x86_64, glibc 2.44 |
| CPU | 13th Gen Intel Core i3-1305U; six logical CPUs |
| Available RAM at first segment | 579,788,800 bytes (~553 MiB) |
| Rust shell tools | `rustc` unavailable in the active shell; existing release extensions remained importable |
| Phase 2C toolchain record | Rust 1.99.1, Cargo 1.99.0, Maturin 1.15.0, NixOS 26.11; no Phase 2D tool install or build |

The command recorded the available-memory snapshot at run start. The environment’s `platform.processor()` was empty, so the model name was corroborated from `/proc/cpuinfo`. Segment-specific frequency/thermal conditions were not recorded for every resumed invocation; randomized ordering controls variant order within a workload, not drift between separate segments.

## Compatibility result

The experimental dispatcher admits Rust only for exact built-in `str` plus exact built-in `int` dimensions from 1 through 256. Batch dispatch additionally requires an exact `list` or `tuple` containing exact built-in strings. Other types and dimensions go to the frozen Python reference; `bool`, subclasses, objects implementing `__index__`, custom arithmetic, and unsupported ranges are not silently coerced by the dispatcher.

The focused dispatcher suite passed **31 tests**; the complete experimental suite passed **109 tests**. Tested values matched bit-for-bit and the checked SQLite JSON rows and ranked results matched. Coverage includes every supported fast-path dimension with representative ASCII, Unicode, combining marks and isolated surrogates, plus the requested duck-typed and invalid-input cases. Large representable dimensions were route-tested against a sentinel reference instead of allocating a huge vector. This is finite evidence, **not a proof for every Python object or future runtime**.

Known boundary: Prototype B’s direct binding extracts dimensions into a Rust integer and cannot itself preserve every Python arithmetic dispatch quirk. The wrapper avoids claiming that broader contract by falling back. No change was made to the production provider.

## Scale results

Times below are per full embedding workload. Each scenario used fresh worker processes and randomized interleaving. RSS is the median sampled process peak during the operation, not Python-only allocation. All rows with a Python reference completed with bitwise-equal outputs.

| Workload | Variant | Wall median / p95 | MAD / IQR | CPU median | RSS peak median | n |
|---|---|---:|---:|---:|---:|---:|
| Real 814 | Python original | 717.84 / 731.89 ms | 14.05 / 75.58 ms | 680.58 ms | 31.7 MiB | 5 |
| Real 814 | Python `hash_cache` | 474.94 / 519.64 ms | 44.69 / 100.04 ms | 460.82 ms | 31.7 MiB | 5 |
| Real 814 | Prototype A batch | 320.57 / 431.23 ms | 27.26 / 59.48 ms | 310.38 ms | 64.6 MiB | 5 |
| Real 814 | Prototype B batch | **113.73 / 127.31 ms** | 13.19 / 23.76 ms | **112.53 ms** | 30.4 MiB | 5 |
| Real 814 | Dispatcher batch | 126.87 / 147.50 ms | 20.62 / 24.02 ms | 124.79 ms | 30.4 MiB | 5 |
| Synthetic repeated 5k | Python original | 3,506.79 / 3,617.98 ms | 67.63 / 94.62 ms | 3,428.01 ms | 66.3 MiB | 4 |
| Synthetic repeated 5k | Python `hash_cache` | 1,653.74 / 1,736.81 ms | 61.29 / 102.90 ms | 1,619.46 ms | 66.2 MiB | 4 |
| Synthetic repeated 5k | Prototype A batch | 1,757.61 / 2,138.27 ms | 31.56 / 129.71 ms | 1,744.28 ms | 270.7 MiB | 4 |
| Synthetic repeated 5k | Prototype B batch | **1,083.77 / 1,335.59 ms** | 77.28 / 154.74 ms | **1,068.38 ms** | 76.9 MiB | 4 |
| Synthetic distinct 5k | Python original | 3,103.32 / 3,421.33 ms | 59.76 / 158.02 ms | 3,025.40 ms | 66.8 MiB | 4 |
| Synthetic distinct 5k | Python `hash_cache` | 1,534.01 / 1,756.19 ms | 88.94 / 207.82 ms | 1,512.51 ms | 66.9 MiB | 4 |
| Synthetic distinct 5k | Prototype A batch | 1,752.01 / 2,124.05 ms | 129.24 / 272.64 ms | 1,719.57 ms | 215.3 MiB | 4 |
| Synthetic distinct 5k | Prototype B batch | **882.31 / 942.50 ms** | 15.96 / 38.82 ms | **861.54 ms** | 76.5 MiB | 4 |
| Replicated real 10k | Python original | 7,909.24 / 8,307.90 ms | 195.30 / 296.98 ms | 7,678.65 ms | 71.1 MiB | 3 |
| Replicated real 10k | Python `hash_cache` | 5,194.42 / 5,650.56 ms | 417.99 / 437.07 ms | 5,071.72 ms | 71.3 MiB | 3 |
| Replicated real 10k | Prototype B batch | **1,494.31 / 1,497.56 ms** | 3.25 / 26.45 ms | **1,390.37 ms** | 76.8 MiB | 3 |

At 10k, Prototype A exceeded the 384 MiB worker guard before any timed sample in all three embedding workloads. At 50k replicated-real, one sample completed for Python original (45.15 s), `hash_cache` (30.31 s), Prototype B (7.69 s) and dispatch (8.09 s); B matched Python bit-for-bit. Prototype A exceeded the guard during the operation. A single sample is **not** a reliable p95 or a stable performance estimate. In that run B’s sampled RSS peak was 275.4 MiB versus 242.0 MiB for Python; B is not universally lower-memory.

Both 50k synthetic embedding workloads exceeded the worker RSS guard before timing. The 50k synthetic full-index Prototype B run exceeded it during the operation. Those cases have no latency measurement and are recorded as resource-limited failures, not as slow results.

| Full indexing workload | Python original median / p95 | Prototype B median / p95 | Samples | Persisted rows |
|---|---:|---:|---:|---|
| Real 814 | 2,479.46 / 2,568.10 ms | 2,003.80 / 2,038.88 ms | 3 | Exact |
| Synthetic 1k | 1,387.68 / 1,401.28 ms | 805.30 / 808.97 ms | 3 | Exact |
| Synthetic 5k | 6,251.45 / 6,374.73 ms | 3,919.13 / 3,931.62 ms | 2 | Exact |
| Synthetic 10k | 13,482.53 / 13,756.50 ms | 8,252.06 / 8,547.81 ms | 2 | Exact |
| Synthetic 50k | — | — | 0 | Worker RSS guard reached |

The small sample counts at 5k/10k make tail percentiles descriptive. Full-index time includes the existing `HybridSearchEngine.index_file` path and isolated SQLite writes; source fixture creation is outside the timed worker. The B improvements through 10k are real within this run, but the 50k database path was not demonstrated.

### Throughput and memory growth

Embedding throughput follows the measured median interval. On the real 814 input, Python original completed ~1,134 inputs/s and B ~7,157/s. On repeated 5k synthetic input, the rates were ~1,426/s (Python), ~3,023/s (`hash_cache`), and ~4,614/s (B); distinct 5k yielded ~1,611/s, ~3,259/s, and ~5,667/s. The completed 10k replicated-real case measured ~1,264/s for Python and ~6,692/s for B. The one 50k replicated-real sample measured ~1,107/s for Python and ~6,503/s for B.

Full-index throughput was ~328 chunks/s for Python and ~406 for B on real 814; on generated 1k/5k/10k it was ~721/800/742 chunks/s for Python and ~1,242/1,276/1,212 chunks/s for B. The 50k full-index throughput is unmeasured.

RSS growth during the operation differs from total process RSS. The median operation delta at real 814 was ~18.0 MiB for A versus ~0.36 MiB for B. At repeated 5k it was ~138.1 MiB for A versus ~11.0 MiB for B; at distinct 5k it was ~104.0 versus ~10.2 MiB. B’s delta was ~23.8 MiB at replicated-real 10k versus ~18.8 MiB for Python, and ~162.2 MiB at replicated-real 50k versus ~129.0 MiB for Python. RSS deltas are resident-page growth, not allocation counts, and the sample-polling caveat still applies.

## Measurement controls and limitations

- The first monolithic runner attempt ended with observed exit code 143 after about four minutes. Its cause is unknown; no causal explanation is asserted. Because that runner had no scenario checkpoints, no samples from that attempt were recovered. The event is archived under `probes/interrupted_monolithic_run.json`; the first preflight-only no-measurement JSON remains archived separately.
- To avoid repeating that loss, the harness now supports `--section`, `--sizes`, `--cases`, and `--resume`. It atomically checkpoints after every case. A regression test simulates interruption and proves resume preserves completed work. The measured run is 16 segments.
- Safety bounds: 384 MiB per measurement worker, 512 MiB minimum available-memory preflight, 600 seconds per case, 1,800 seconds per invocation, and 512 MiB scratch per case. `/proc/<pid>/status` is sampled every 50 ms; short RSS peaks can be missed. Parent-side fixture-generation peak RSS is not capped by the worker cap.
- Timed runs do not include `cProfile` or `tracemalloc`. Wall, process CPU, throughput, p95, MAD, IQR, checksums, successful/failed sample counts, and worker RSS samples are retained in `results.json`. For n=1, p95/MAD/IQR are not meaningful estimates; for n=2–3 they are weak tail summaries.
- Scale scenarios use 5 repetitions at 814/1k, 4 at 5k, 3 at 10k, and 1 at 50k. The randomized order is reproducible per case, but separate segments can experience frequency, thermal, or background-load drift. No exact frequency lock was applied.
- The 814-chunk Phase 2D Python median (717.84 ms) differs from Phase 2C’s historical 623.71 ms. These runs use different benchmark contexts; compare variants within one run, not absolute medians across phases. Their relative ordering is similar.
- The current shell lacks `rustc`; Phase 2D did not rebuild or cold-compile the extensions. Existing release modules were used. No tools or dependencies were installed. The complete experimental Python test suite passes, but a fresh Nix/Rust build was not repeated.
- Phase 2D scale status is intentionally `partial`, not `complete`; the 10k A and 50k constrained scopes remain false in `completed_scopes`.

## Unicode and architecture implications

The Unicode table generator requires exact CPython 3.12.15 / UCD 15.0.0 and reads CPython’s private `_PyUnicode_IsCaseIgnorable` and `_PyUnicode_IsCased` symbols through `ctypes`. It generates 437 `Case_Ignorable` and 157 `Cased` intervals. Re-running it in a temporary directory reproduced generator-output SHA-256 `0488c3426fb828ea820dac40f69ddcde8c169c6b1b2723ddab49ef8034a158e0`. The checked-in formatted Rust table has a different byte hash after `cargo fmt`, but a semantic range comparison found all ordered ranges identical. See [learning.md](learning.md) for the reproducible check and maintenance cost.

Prototype B is the recommended **research** candidate, not a production selection. It lowers Python token/intermediate-object work and leads the embeddings benchmark, while A retains Python expansion and has sharply higher batch RSS. B pays for version-pinned Unicode casing tables, contextual sigma handling, isolated-surrogate handling and another text-processing core. The exact conservative dispatcher makes that trade reversible: Python stays the behavioral reference and fallback. See [architecture_decision.md](architecture_decision.md) for the full factor-by-factor comparison.

## Concurrency and search — next investigation only

No concurrency or search optimization was implemented. The future concurrency matrix is Python sync, Python worker, Rust sync with GIL held/released, and Rust worker with GIL held/released. Measure event-loop heartbeat drift separately from GIL availability: synchronous native work still blocks its event-loop thread even if the GIL is released. Include request latency/throughput, queue delay/depth, bounded backpressure, cancellation completion, worker saturation and CPU.

Phase 2C’s read-only 814-row search audit attributed median instrumented time to JSON decoding (~36.3 ms/query), cosine (~25.2–26.4 ms), dense SQLite fetch (~5.0–5.2 ms), and much smaller FTS5, ranking, query embedding and result-building stages. These are instrumented stage measurements, **not additive end-to-end timings**. The separate full-search benchmark over persisted Python vectors was ~293 ms for Python and ~286 ms for B batch with exact outputs. Future comparisons should test the Python baseline, a bounded decoded-vector cache, NumPy, Rust JSON+cosine, contiguous vectors, a versioned binary format, and vector indexes against one immutable database/query fixture and exact ranking/recall checks. No format, schema or ranking change is authorized here.

## Verification and stop point

- `pytest experiments/rust_embeddings/tests -q -o addopts=''`: **109 passed**.
- Focused dispatch suite: **31 passed**.
- `ruff check`, `ruff format --check`, and `git diff --check`: passed for the changed experimental harness/tests before artifact generation.
- Release Rust rebuild, concurrent execution tests, production integration, and search optimization: not run by design or unavailable in the active shell.

Phase 2D ends here. Approval is required before concurrency experiments or any production integration.
