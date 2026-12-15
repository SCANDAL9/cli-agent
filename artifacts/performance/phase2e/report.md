# Phase 2E: Concurrency, Responsiveness, and Bounded Memory

**Decision:** keep Python as the production implementation. Prototype B remains an isolated candidate; when responsiveness matters, the evidence favors running its synchronous native call in a bounded worker and releasing the GIL, while consuming bounded microlots. This is not authorization to integrate it.

## Executive findings

- Releasing the GIL does **not** make a synchronous call asynchronous. E3 still blocks the event-loop thread; E5 moved the call to a worker and was substantially more responsive.
- Rust reduced embedding time, but worker dispatch added overhead on the 814-chunk input. A worker is justified by responsiveness, not automatically by throughput.
- A 256-item E5 microlot was the best **pre-correction** balance in the 5k replicated-real workload: about 7.5% slower than one full batch, with about 32.5% lower worker RSS. This is exploratory evidence (two timed repetitions), not a universal optimum; the semaphore overhead was not remeasured in the microlot matrix.
- Cancellation of a coroutine did not terminate work already executing in a worker. The worker stopped cooperatively at a batch boundary, after completing residual work.
- The corrected harness bounds queued, running, and out-of-order completed batches with a sliding window of `queue capacity + worker count`; it still loads and retains the entire input text list, so it does not prove fully streaming source ingestion or a 50k bounded-memory result.
- SQLite/FTS5 persistence in the disposable index simulation remained synchronous on the event-loop thread. It is a separate responsiveness bottleneck and was not changed.

## Scope and reproducibility

All changes and measurements are experimental under `experiments/rust_embeddings/`; SQLite/FTS5 data lives in temporary directories. Production Python, its package metadata, persistent storage, and the search/ranking implementation were not changed by Phase 2E. Existing unrelated dirty worktree changes were preserved.

The ordinary shell lacks `rustc` because this repository's reproducible Rust toolchain is exposed by the existing Nix dev shell, not by the interactive shell's `PATH`. The already-pinned shell was recovered; no tool installation, update, lockfile regeneration, or global configuration change was performed. Build with:

```sh
nix develop ./experiments/rust_embeddings
```

The fresh release extensions were built with the project CPython 3.12.15 and imported from `.venv`, using an external temporary Cargo target directory. Exact versions, command records, hashes, and paths are in `results.json` under `metadata`. The corpus contains 814 chunks from 44 files and has SHA-256 `f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc`; the longest real chunk contained 56,357 characters.

Environment: NixOS 26.11; x86_64 Linux 6.18.57/glibc 2.44; six logical CPUs (13th Gen Intel Core i3-1305U); 7.5 GiB RAM; CPython 3.12.15 / Unicode 15.0.0; PyO3 0.30.1. The host load averages were 6.13, 7.89, and 8.07 during the recorded run, so CPU contention and run-to-run drift are material caveats.

### Safety limits

| Guard | Limit |
|---|---:|
| Minimum `MemAvailable` before starting a case | 512 MiB |
| Per-worker and aggregate harness/worker RSS ceiling | 384 MiB |
| Per-case wall limit | 600 s |
| Per-invocation wall limit | 1,800 s |
| Per-case scratch ceiling | 512 MiB |
| RSS sampling interval | 50 ms |

Cases stopped by guards were not retried with higher limits. Atomic checkpoints support resumption. Three wrapper invocations ended with exit 143 / SIGTERM, with cause unknown; their checkpoints were resumed successfully. A separate first attempt stopped at the memory-availability guard and later succeeded under the same limits. The final JSON records both facts. One invalid initial trace file is retained at `results.invalid-trace-truncation.json` for audit, marked excluded from the baseline; it is not a result used for conclusions.

## Method

Six variants used the same Python reference algorithm or the same Prototype B Rust core and inputs:

| Variant | Execution path |
|---|---|
| E0 | Python synchronously in the event-loop thread |
| E1 | Python in a worker |
| E2 | Rust synchronously with the GIL held |
| E3 | Rust synchronously with the GIL released via PyO3 `Python::detach` |
| E4 | Rust in a worker with the GIL held during the native call |
| E5 | Rust in a worker with the GIL released during the native call |

The Rust variants share one algorithm and differ only in dispatch/GIL behavior. No Rayon, Tokio, inner-kernel parallelism, explicit SIMD, or unsafe code was introduced. Each completed output stream is checked against a Python-reference bit checksum and ordering. Disposable SQLite/FTS5 index simulation is clearly distinguished from isolated embedding measurements.

Timed performance, GIL profiling, and allocation profiling are separate modes. GIL counters and `tracemalloc` perturb execution and are not reported as throughput benchmarks. RSS sampling can miss short peaks. The results contain seeded case order, per-run metadata, medians, p95, MAD, IQR, CPU, RSS, and checksums where applicable.

## Results

### Full-batch embeddings: real 814-chunk corpus

Three repetitions per variant, no index simulation. P95 is nearest-rank over a small sample and should be read descriptively.

| Variant | Median wall | p95 wall | Median CPU | Throughput | Aggregate RSS peak |
|---|---:|---:|---:|---:|---:|
| E0 Python synchronous | 743.63 ms | 797.41 ms | 727.96 ms | 1,095 chunks/s | 103.3 MiB |
| E1 Python worker | 703.79 ms | 819.17 ms | 676.77 ms | 1,157 chunks/s | 103.6 MiB |
| E2 Rust synchronous, GIL held | 304.43 ms | 306.72 ms | 280.62 ms | 2,674 chunks/s | 100.6 MiB |
| E3 Rust synchronous, GIL released | 312.06 ms | 358.86 ms | 267.48 ms | 2,609 chunks/s | 101.6 MiB |
| E4 Rust worker, GIL held | 333.97 ms | 369.97 ms | 328.63 ms | 2,437 chunks/s | 102.9 MiB |
| E5 Rust worker, GIL released | 358.50 ms | 369.19 ms | 335.06 ms | 2,271 chunks/s | 102.0 MiB |

The worker variants were slower on this small, whole-corpus call. That is the dispatch/queue cost showing through when parallelism is absent and the call is already short. GIL release is not itself a throughput optimization: E3 did not beat E2 here.

For the 5k replicated-real corpus, only two timed repetitions were collected: E0 4.460 s, E1 4.329 s, E2 2.010 s, E3 2.055 s, E4 1.941 s, and E5 1.912 s median wall time. This workload is a replication of real chunks, not a 5k-file real corpus. Ten-thousand input runs had one sample per variant; they are single observations, not a stable percentile estimate. No 50k full-batch run was performed.

### Event-loop responsiveness and GIL availability

The event-loop heartbeat ran during a disposable 814-item indexing simulation. There was one responsiveness run per variant; values are maxima/observed distributions, not reliable population p95s.

| Variant | Heartbeat delay median | p95 | Max observed | Python counter progress |
|---|---:|---:|---:|---:|
| E0 | 289.19 ms | 469.06 ms | 469.06 ms | 12.77 M ticks |
| E1 | 8.92 ms | 91.06 ms | 199.80 ms | 12.38 M ticks |
| E2 | 186.37 ms | 245.24 ms | 245.24 ms | 8.59 M ticks |
| E3 | 189.03 ms | 346.76 ms | 346.76 ms | 10.38 M ticks |
| E4 | 21.05 ms | 116.53 ms | 195.84 ms | 10.72 M ticks |
| E5 | 11.44 ms | 123.51 ms | 156.19 ms | 11.62 M ticks |

E3 released the GIL but ran synchronously on the event-loop thread: the loop remained blocked during the Rust call. E1/E4/E5 moved embedding off that thread and markedly reduced median heartbeat delay. Long tails remained because the experimental persistence/index path still performs synchronous SQLite/FTS5 work on the event-loop thread.

A separate compute-only busy-Python-thread probe (three repetitions) showed more Python counter progress when Rust detached from the GIL: E2 about 1.72 M ticks/s versus E3 about 2.34 M; E4 about 1.96 M versus E5 about 2.91 M. This is instrumented evidence of GIL availability, not a clean speed measurement. It does not prove the event loop can run when its own thread is synchronously blocked.

### Bounded work and microlots

On the 5k replicated-real workload, these are the **pre-correction** E5 timed results (two repetitions per cell); the microlot series was not rerun after adding the semaphore, so use it as historical evidence rather than a final throughput guarantee:

| E5 batch | Median wall | Worker RSS peak | Throughput |
|---:|---:|---:|---:|
| Whole batch | 1.912 s | 59.9 MiB | 2,621 chunks/s |
| 8 | 2.475 s | 39.3 MiB | 2,021 chunks/s |
| 16 | 2.311 s | 38.1 MiB | 2,164 chunks/s |
| 32 | 2.213 s | 38.4 MiB | 2,262 chunks/s |
| 64 | 2.170 s | 39.0 MiB | 2,306 chunks/s |
| 128 | 2.170 s | 40.5 MiB | 2,304 chunks/s |
| 256 | 2.055 s | 40.4 MiB | 2,439 chunks/s |
| 512 | 2.209 s | 41.5 MiB | 2,287 chunks/s |

Batch 256 was about 7.5% slower than a full batch and used about 32.5% less worker RSS in this historical timed comparison. E2's best observed setting was batch 128 (about 1.552 s and 3,223 chunks/s versus 2.010 s full-batch), but E2 still blocks the event-loop thread. This is why throughput-only selection is insufficient. For these single-consumer cells, queue capacity 2 plus one consumer naturally permits three outstanding batches, the same size as the corrected window; semaphore overhead itself was not isolated.

Separate memory-instrumented runs found lower Python allocation peaks when output was consumed per microlot. For E5/5k, `tracemalloc` peak was about 10.99 MiB for a full batch, 1.13 MiB for batch 32, 1.40 MiB for 128, and 2.95 MiB for 512. RSS includes the process, native memory, threads, and retained input strings; `tracemalloc` does not measure native allocations. Memory-mode wall times are not comparable to timed runs.

The source text list is still fully materialized and retained by the harness and parent. Independent verification found an important distinction: a bounded input queue alone did not bound the out-of-order `pending` result map when multiple workers ran. The corrected pipeline now uses a sliding in-flight window sized to `queue capacity + consumer count`, and releases a slot only after the batch has been consumed in input order and any optional isolated persistence completes. Thus queued, running, and reordered result batches have an explicit bound. A deliberate slow-first-batch test reproduced 32 pending results before the fix; after it, 32 one-item inputs with two workers and queue capacity two were capped at four unconsumed/pending batches, with an exact final checksum. It remains **bounded pipeline memory**, not end-to-end streaming from source.

The full initial matrix is preserved as the pre-correction measurement set. It is copied unchanged to [`results.pre-reorder-window-fix.json`](results.pre-reorder-window-fix.json); the corrected implementation's focused multi-worker saturation rerun is recorded separately in [`saturation.postfix.results.json`](saturation.postfix.results.json) and summarized in `results.json` under `post_fix_validation`. Do not attribute the initial multi-worker saturation measurements to the corrected reorder window. The 814-chunk and 5k embedding/microlot cells used a single consumer, whose natural queue-plus-consumer bound equals the new window, but the semaphore implementation itself was not remeasured in those cells.

### Saturation and cancellation

After the reorder-window correction, saturation was rerun on a 1k replicated-real workload with two repetitions per variant/worker count. Queue capacities were 2, 4, and 8 for one, two, and four workers respectively; the corrected in-flight windows were therefore 3, 6, and 12 batches. All 18 cases completed, bulk and query checksums were exact, and the largest observed pending-result map was 8 batches within the 12-batch window. The 95th percentile below is nearest-rank over two observations, so it equals the larger of the two and is descriptive only.

| Variant | Workers | Query median / p95 max | Bulk throughput median | Aggregate RSS median | Max pending / window |
|---|---:|---:|---:|---:|---:|
| E1 | 1 | 13.31 / 16.29 ms | 997 chunks/s | 99.9 MiB | 1 / 3 |
| E1 | 2 | 28.27 / 28.95 ms | 919 chunks/s | 100.7 MiB | 3 / 6 |
| E1 | 4 | 49.44 / 56.00 ms | 783 chunks/s | 101.6 MiB | 5 / 12 |
| E4 | 1 | 11.31 / 22.44 ms | 2,083 chunks/s | 98.3 MiB | 1 / 3 |
| E4 | 2 | 15.11 / 23.75 ms | 2,430 chunks/s | 98.7 MiB | 2 / 6 |
| E4 | 4 | 1.74 / 3.24 ms | 2,280 chunks/s | 99.7 MiB | 8 / 12 |
| E5 | 1 | 3.62 / 4.41 ms | 2,027 chunks/s | 98.4 MiB | 1 / 3 |
| E5 | 2 | 4.31 / 8.14 ms | 2,832 chunks/s | 98.9 MiB | 3 / 6 |
| E5 | 4 | 8.26 / 9.29 ms | 2,729 chunks/s | 99.9 MiB | 7 / 12 |

This host had load averages around 7.89/8.01/8.26 during the rerun. The measurements do not establish a stable worker-count optimum: E1 throughput fell as workers increased, while E4/E5 were noisy and their query latencies varied. The finite rerun proves the new window bound for these cases, not universal race freedom or capacity under arbitrary arrivals. More workers increase the allowed in-flight memory window as well as scheduling, GIL, and CPU contention; they are not a generic default.

Cancellation outcomes separate coroutine cancellation from actual worker completion:

| Path | Coroutine/event-loop cancellation response | Worker actually stopped | Residual work |
|---|---:|---:|---:|
| E0/E2/E3 synchronous | about 169–265 ms scheduling lag | not applicable; loop waited for call | 0 |
| E1 worker | 5.74 ms scheduling lag; 5.21 ms acknowledgement | 95.89 ms | one residual 64-item batch |
| E4 worker | 5.81 ms lag; 0.161 ms acknowledgement | 111.27 ms | one residual 64-item batch |
| E5 worker | 5.52 ms lag; 0.152 ms acknowledgement | 120.68 ms | one residual 64-item batch |

Cancelling an `asyncio` task does not forcibly stop a thread or a native function already running in it. The tested design stops cooperatively at a microlot boundary and waits for worker shutdown; no unsafe thread termination is used. Exact output checks passed after cancellation and on subsequent recovery runs.

## Correctness and verification

- The preserved pre-correction full matrix contains 510 distinct successful case keys, 510 successful unique cases, and no unmatched planned cases. One memory-guarded attempt succeeded on a later same-limit retry. The corrected supplemental saturation run completed 18/18 cases with no errors/skips.
- Exact checks passed for 486 embedding-mode outputs, 12 persisted disposable SQLite vector sets, 18 saturation bulk/query outputs, and 6 cancellation-completed outputs.
- Before the correction, 140 tests passed across the Phase 2B/2C/2D/2E experimental suites plus relevant production search tests. After the correction, all 25 Phase 2E tests passed, including the new deliberate slow-first-batch regression test; the 140-test suite was not rerun after the bounded correction, to keep the mandated verifier recheck focused on the reported blocker. The independent recheck passed the targeted regression (1 passed) and judged S5/S9 resolved; it did not recheck other specs. An initial verification command referenced a nonexistent aggregate filename and therefore ran no tests; it was corrected to the repository's actual test files, and the pre-correction full suite passed.
- The independent verifier also compared the unchanged Phase 2B–2D/search tests: 116 passed on the baseline and 116 on the pre-correction candidate; stdout differed only in elapsed-time text, with identical stderr and exit code.
- Fresh release workspace validation: `cargo test --locked --offline --workspace` (13 Rust tests), `cargo fmt --all -- --check`, `cargo clippy --locked --offline --workspace --all-targets -- -D warnings`, and release build passed. Ruff check/format passed.
- Independent scratch verification needed the pre-existing, untracked `scripts/performance/` reference helpers copied into `/tmp`; they were not added to this phase's commit. Its candidate archive contained 813 chunks while the dirty measured workspace had 814; the exact source of that pre-existing workspace delta was not established. The 814-corpus checksum remains recorded, and the mismatch limits clean-archive reproduction.
- These finite tests establish evidence for the tested inputs and schedules only. They do not prove universal race freedom or every possible cancellation/interleaving behavior.

## Answers and next steps

1. **Does releasing the GIL improve responsiveness?** It improves progress of other Python threads during native computation. It does not unblock a synchronous event-loop thread; E3 heartbeat delay remained about 189 ms median.
2. **Must computation move to a worker?** For event-loop responsiveness during CPU-heavy work, yes: offload the synchronous operation. Releasing the GIL remains useful so other Python threads progress while the worker is computing. The corrected worker pipeline also has a bounded reorder window.
3. **When are workers counterproductive?** Small/short calls, high dispatch overhead, saturated CPUs, excessive queue depth, and extra workers competing for CPU/GIL. E5 was slower than E2 on the 814-input isolated batch.
4. **Best batch size?** The measured compromise was around 256 for E5 on replicated 5k: lower RSS than full batch with modest throughput loss. Treat 128–256 as a candidate range, not a selected universal value.
5. **What happens under saturation?** The corrected queue plus sliding window bounds in-flight batches; queue wait and small-query tail latency can still grow. The post-fix 1k rerun did not show a consistent service improvement from adding workers.
6. **Can tasks be cancelled effectively?** The coroutine responds quickly when work is in a worker, but a running worker call is not killed. Cancellation is cooperative at batch boundaries; one residual batch remained.
7. **Can large loads use bounded memory?** Output and queued work can be bounded by microlots. Source strings are still retained in full, so end-to-end bounded-memory streaming remains unproven.
8. **Which architecture should continue?** Keep Python in production. Continue isolated Prototype B via one bounded worker, GIL-detached native calls, and a measured microlot candidate (128–256); retain Python fallback and reference behavior.
9. **What remains?** Production indexing has other sync/blocking work; SQLite/JSON/search were not redesigned. Larger-scale streaming needs source ingestion limits, cancellation must be integrated with actual application lifecycles, and concurrency evidence is finite and host-contended.

## Reproduce and inspect

The runner, deterministic seed/order, full historical measurements, corrected saturation supplement, checkpoints, hashes, failures, and limitations are recorded in [`results.json`](results.json). The initial unbounded-window result artifact is preserved separately. The implementation is in `experiments/rust_embeddings/bench/phase2e_concurrency.py`; focused tests are `experiments/rust_embeddings/tests/test_phase2e_concurrency.py` and `test_phase2e_native.py`. Use the pinned Nix dev shell and the project `.venv`; do not attribute old extension binaries to new code.
