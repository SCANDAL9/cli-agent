# Phase 2F — Streaming, reproducibility, and readiness report

## Decision

**Readiness: apta con condiciones for a later, limited integration experiment; not ready for production activation.** Prototype B remains isolated. Python remains the only production implementation.

The evidence supports three conclusions: (1) streaming bounds the embedding pipeline’s live input/output window, (2) a Rust worker improves measured responsiveness while embeddings run, and (3) neither streaming Python nor Prototype B materially reduced end-to-end SQLite indexing time in the 814-chunk corpus. Synchronous parsing and database work still run on the event-loop thread. The 50k workload was correctly skipped by the unchanged safety gate.

## 1. Reproducibility and preserved evidence

### 814 versus 813 chunks

The historical Phase 0 and Phase 2F corpus contained **814 chunks from 44 Python files**. It was produced from the current dirty local source tree, not clean HEAD:

| Source snapshot | Source manifest SHA-256 | Files / bytes | Chunks | Chunk-text SHA-256 |
|---|---|---:|---:|---|
| Historical measured worktree | f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc | 44 / 719,318 | 814 | b6ce979dddaf7535b670459538f43ee529af31fd401393e9068f238f2bad2710 |
| Clean commit 72c2e43aef99b7abc24455c20b9493b95de4f5cc | 3b57f694784f2e7d80e8b3438274d31a69790c5aa1f7498ae39be0eacb5a2dc9 | 44 / 718,405 | 813 | 7ff35e4fac6b892104b250c2ac9d080945de2734640afe6509b173ec7747e8ac |

The measured src/cli_agent tree differs by 913 bytes across local files. Dirty src/cli_agent/lsp.py has SHA-256 5d32c74cc4b178b5899c5ba0e670431cc5bb91009a65813b5b5b82b5e529790e; clean HEAD has c9079adf13fa0d091bef0b357d33cbd9d353c16f1cbecff692c8986499da930e. The local LSP diff adds a nested _spawn_client async function. An identity-level comparison of generated chunks found this as the sole added/removed symbol key: HeadlessLSPManager._spawn_client in lsp.py. Other local edits (including main.py) alter existing chunk text and source hashes, so the historical corpus is not just a one-file snapshot. The Phase 2F source generator produced 813 chunks from clean HEAD and 814 from the dirty worktree. The recorded production traversal-order hash is ac172a29120569dc87dd5ea80ce6fd163b07629f083b7daf4e56eaa3aeb86756 for both replays on this filesystem. This is a corpus-input difference, not a nondeterministic parser result.

A clean source archive of that baseline plus only the four Phase 2F harness/test files and the Phase2D dispatcher passed all **21 Phase 2F tests** without scripts/performance/ or the legacy Phase 1B files. This verifies that the new harness’s tests do not require those accidental inputs. It does **not** make the historical 814 snapshot reproducible from clean HEAD: that exact modified LSP source has not been promoted to a tracked, versioned Phase 2F fixture. The clean-tree result is 813; the historic baseline remains preserved at 814 rather than being silently rewritten.

### Required inputs and environment

The measurement is tied to commit 72c2e43aef99b7abc24455c20b9493b95de4f5cc plus a relevant working diff of 8,282 bytes across src/cli_agent and experiments/rust_embeddings (SHA-256 e45670364bdea529430b2c63454f29a36b06566cae2a3d5064ed497053876405). The complete environment, source manifest, randomized case plan, extension identity, safety caps, and legacy input hashes are recorded in results.json.

Key effective versions: Nix 2.34.9; NixOS 26.11, Linux 6.18.57 x86_64 / glibc 2.44; CPython 3.12.15 (Unicode database 15.0.0); Rust 1.99.1; Cargo 1.99.0; Maturin 1.15.0; Tree-sitter 0.26.0 / tree-sitter-python 0.25.0; SQLite 3.53.1; pytest 9.2.0; pytest-asyncio 1.4.1; Ruff 0.17.3. Hardware: Intel 13th Gen Core i3-1305U, 6 logical CPUs, observed governor “powersave”, CPU affinity 0–5.

Lock/source identifiers: experiments/rust_embeddings/flake.lock SHA-256 06b1a2b60b8154cb7eeadf111ae661278e4f50b98be63a19f3f90c1c5a0ec3e2; experiments/rust_embeddings/Cargo.lock 8e199afc5671f8cc7d4c5570e7a7fa06a377493adb45314011f67acb012a24a7; root uv.lock 867bf58b4c99ac3461db1cbd464c38791487fc828b36477db807ebad2261e25d. Prototype B used a freshly built phase2e_native CPython 3.12 x86_64 extension (SHA-256 c97b63cc1029ce44ced62281b3898a02ef638882d5909dee9b78c9da74b29a38).

Historical pre-Phase-2F test harnesses are not fully checkout-clean reproducible. The following unversioned inputs were present and hash-checked for the full legacy suite:
- scripts/performance/phase0_benchmark.py — 98dc26b6abcfaaf68342e51a6ebf81479d3d4962814cf7156bea2377bbd2ac9b
- scripts/performance/phase1b_hash_embed.py — 7d06c01a441f9e60ffe8e9ba54cce09b3ce54d3d6712d4c5b7111d76029400c2
- scripts/performance/test_phase1b_hash_embed.py — 3c85282dd7fe94bb1ab07e9f475301a0980f2f1c2cc9813414824046b47d3446
- scripts/performance/fixtures/phase1b_golden_vectors.json — 6089803e3a487b61490fc9ea666265625a4d77a473475f0ff66c629a5c0b3415
- artifacts/performance/phase0/results.json — 1528acbf644c655d242a09018db0f2f8a16d411059e2e664af48011c907ae5e6
- artifacts/performance/phase0/report.md — e3f99420d620555a7987fefb2105dcc7a24b69b1858d5d69d001b1a8a79aed01
- artifacts/performance/phase1b/results.json — 412043205a5f2a241ca38b35cb4ad586f1bac78790b1b407e2d6c1a56c7d5a23
- artifacts/performance/phase1b/report.md — 28e7ee8cb13b0714fc53fb089ccfcba095ffeae9a76c45cbabf17fe381ccc482

These legacy files were used as inputs, not moved into production or modified by Phase 2F. A future clean reproduction should choose and version its corpus snapshot and legacy test fixtures explicitly; it must not discover them from an arbitrary dirty working tree.

### Clean replay recipe and limits

After the Phase 2F files are committed, a clean replay can use the chosen source commit, locked Nix/Cargo/Python dependencies, build a fresh release extension into a temporary directory, expose that directory through PYTHONPATH, and run the experimental tests plus the Phase 2F runner. For the historically measured 814-chunk corpus, the recipe must additionally retrieve the exact source snapshot identified above; otherwise clean HEAD correctly generates 813 chunks. The full historical pre-Phase-2F suite also needs the eight untracked files listed above. No baseline artifacts should be rewritten to hide this requirement.

The source-only clean archive replay used CPython from the already provisioned, lock-matched virtual environment and a fresh extension output directory; it was not a second machine or a cold dependency download. That is source reproducibility evidence, not proof of a hermetic build across hosts.

## 2. Verification

| Check | Result |
|---|---|
| Complete experimental suite after the semaphore/window correction and final harness fixes | 155 passed |
| Relevant production search suite (tests/unit/test_search.py) | 7 passed |
| Clean-source Phase 2F harness tests, without legacy scripts/performance | 21 passed |
| Rust workspace unit tests | 13 passed |
| cargo fmt --all -- --check | passed |
| cargo clippy --workspace --all-targets --locked --offline -- -D warnings | passed |
| Fresh release workspace build | passed, 57 s using an empty external CARGO_TARGET_DIR |
| Incremental release rebuild (same target) | passed, 0.9 s |
| Fresh release extension wheel/import checks | passed; built/imported from temporary output, not installed |
| Differential / persistence checks | exact bit-stream match; rows, FTS, and search result checksums match |

An initial cargo test invocation from the repository root failed because the isolated workspace has its Cargo.toml under experiments/rust_embeddings. Re-running from the correct workspace succeeded. This was a command-location error, not a Rust test failure.

The final Phase 2F benchmark completed 110 timed cases, 3 separately instrumented allocation/RSS profiles, 2 responsiveness probes, 9 disposable-storage cases, and 1 native cancellation case. Wall time was 287.1 s; process CPU was 270.9 s. Seed 790636049 determined a shuffled/interleaved order, saved in results.json. Five repetitions were used for 814-chunk microbatch comparisons, three for source/storage shape, and two or three for larger synthetic sizes. With only 2–5 samples, nearest-rank p95 is the maximum observation, not a stable tail-latency estimate.

A prior corrected-metrics run exposed that the experimental SQLite sink did not mirror production WAL settings and that sorted paths did not preserve production rglob order. It is preserved as results_pre_storage_correction.json and checkpoint (SHA-256 a0dcf0620198e59e4a6767b8ce2a53aa9b81102d245de1524a32ae4e2a1caaac) and is excluded from final persistence/order conclusions. The first full attempt exposed invalid heartbeat and oversized-record accounting; it remains preserved as results_initial_attempt.json and checkpoint (SHA-256 74dac0d24167f19c67417903cb343de04b66b82f4bc953d23ca57589a1b08b1c), excluded from conclusions. The final rerun uses production path order and matching WAL settings. Final results.json and checkpoint are byte-identical with SHA-256 d3634cae8d0a73f8179026101b8a9a4fb5b6b580f4021a4828647cc526eef616.

## 3. Actual indexing path and memory boundary

Production CodeChunker.chunk_python_file in src/cli_agent/search.py:229–313 reads one file, decodes and splits all lines, parses its bytes with Tree-sitter, retains a syntax tree and covered-line set while recursively visiting it, and materializes a list of CodeChunk objects. Each chunk content is sliced from the file lines into a new string. HybridSearchEngine.index_file at search.py:407–460 builds a second contents list, awaits embeddings, attaches the vectors to the chunk objects, and synchronously deletes/inserts SQLite rows, JSON-serializes embeddings, updates FTS5, then commits per file. index_directory at :462–471 walks files lazily and awaits each file sequentially: production does not materialize every repository file’s chunks at once.

The experimental streaming source at experiments/rust_embeddings/bench/phase2f_streaming.py:186–315 follows the same unsorted Path.rglob traversal order as production, then reads and parses one whole file and yields its AST chunks in production order. It does not retain a global path list; the canonical source hash sorts names separately, while the actual traversal-order digest is recorded. It retains the current file bytes, decoded lines, Tree-sitter tree, covered-line set and one-chunk lookahead. It avoids the all-repository list, but its memory is not independent of the largest source file/AST. The embedding pipeline at :439 onward creates lazy microbatches, obtains a permit before pulling more records, and keeps at most queue capacity 2 plus one consumer batch (3 in-flight). It holds a permit through embedding and consuming/persisting the output, then releases it. Thus a slow sink propagates backpressure to file/chunk generation. One over-budget record raises OversizedRecordError before embedding; it is not split or truncated. The record itself and the current file parse already exist when its UTF-8 size is known.

Rust FFI still copies batch text into owned Rust strings; output vectors are converted back into Python float/list objects. Results are hashed or persisted and released by batch rather than retained for all N inputs. At 5k synthetic repeated records (instrumented replay):
- tracemalloc peak: 31.82 MB materialized, 2.27 MB Python incremental, 1.44 MB Prototype B worker.
- sampled process RSS peak: 116.53 MB, 116.53 MB, 117.65 MB respectively. This includes the interpreter, extension and worker thread, and a 10 ms sampler can miss short spikes; it does not demonstrate an RSS reduction.
- Bounded-window estimate: 393,078 bytes for the Python profile and 455,457 bytes for B, with B’s worker-side input copy included. These are accounting estimates, not full heap totals; they exclude Tree-sitter native memory, per-record metadata, allocator fragmentation, queue overhead and SQLite page cache.

The materialized comparison deliberately keeps all synthetic records. It is not a fair description of production’s repository-wide lifetime: production currently materializes one file’s chunk list at a time. The streaming memory result is strongest for many-file/high-cardinality workloads, but the 44-file production path already has a per-file retention boundary. The dominant safe claim is that the experimental stream remains bounded as record count grows, subject to current-file parser memory and bounded batch outputs.

## 4. Microbatch and scalability results

### Real 814-chunk corpus

Each row below has n=5. Timings are milliseconds; throughput is median records/second. Columns list median / nearest-rank p95 / MAD / IQR.

| Items | Python incremental (ms; records/s) | Prototype B worker (ms; records/s) |
|---:|---|---|
| 32 | 1379.5 / 1425.4 / 45.9 / 78.8; 590 | 1014.4 / 1080.7 / 31.1 / 58.6; 802 |
| 64 | 1390.2 / 1455.2 / 56.8 / 75.4; 586 | 973.6 / 1045.7 / 44.9 / 67.0; 836 |
| 128 | 1300.3 / 1370.7 / 26.1 / 31.3; 626 | 1004.1 / 1133.7 / 21.7 / 43.0; 811 |
| 256 | 1398.7 / 1429.8 / 15.3 / 24.2; 582 | 1067.3 / 1086.5 / 19.2 / 76.0; 763 |
| 512 | 1431.0 / 1561.8 / 28.7 / 30.8; 569 | 996.4 / 1082.0 / 55.4 / 86.4; 817 |

All completed cases matched the exact reference vector-bit checksum (reference stream SHA-256 681a08ec0b6036d5eb86febdef58722fbca7f5832c58eb551c0f9b6da13d45ff). At 64 items, process CPU medians were 1344 ms Python and 971 ms B; all CPU statistics are recorded in results.json. B was faster in these samples at all five sizes, but the median differences across 32–512 items are not enough to declare a universal optimum. A 64- or 128-item starting range is defensible for a future test, but the byte budget and largest record must also be respected.

Byte-capped comparisons (item cap 256, n=5): at 128 KiB, Python was 1331.9 ms median / 1402.3 ms p95, B 965.0 / 1017.9 ms; at 512 KiB, Python was 1335.5 / 1507.4 ms, B 1000.3 / 1054.5 ms. Dispersion overlaps and these results do not establish a winner. A 32 KiB cap correctly rejected all five runs for each variant because the largest corpus chunk is 56,538 UTF-8 bytes. This is a configured-budget rejection, not a failed embedding. Any production limit needs an explicit oversized-item policy; this experiment never truncates or silently splits the record.

### Incremental synthetic workloads

Workloads were generated lazily with deterministic lengths, token repetition and Unicode suffixes; checksums were streamed and compared against Python. The values below are medians / nearest-rank p95 in seconds, with sample count and median throughput in records/s.

| Count | Materialized Python | Incremental Python | Prototype B worker |
|---:|---|---|---|
| 1k | 0.824 / 0.885, n=3, 1213/s | 0.833 / 0.901, n=3, 1200/s | 0.581 / 0.620, n=3, 1722/s |
| 5k | 4.359 / 4.444, n=2, 1148/s | 4.364 / 4.426, n=2, 1146/s | 3.150 / 3.167, n=2, 1587/s |
| 10k | 8.537 / 8.554, n=2, 1171/s | 8.465 / 8.509, n=2, 1181/s | 6.226 / 6.373, n=2, 1607/s |

These are exploratory observations with 2–3 samples, not general service guarantees. The 50k set was not run. Preflight estimated 512,725,781 bytes for a conservative materialized 50k case, exceeding the existing 402,653,184-byte RSS cap. Available memory at the time was about 1.34 GB; this did not justify raising the cap. The result is intentionally partial (three gated 50k skips), with no safety event or forced run.

## 5. Persistence and responsiveness

Storage experiments used disposable SQLite databases, unchanged code_chunks/FTS5 content schema and JSON vectors, the production SQLite WAL/foreign-key/30-second busy-timeout settings, a thread-confined SQLite connection, and per-source-file transactions. The production reference calls HybridSearchEngine.index_file; the incremental sink commits a file when its final chunk is consumed. All tested variants persisted 814 rows and 814 FTS entries. Persisted-content SHA-256 was fbbd67d7937b40f7b2424088645e09c0593469c0f5932952af3d9cae00fc47e7; fixed-query search-result SHA-256 was d86a39f436bbeaaeaba20d0d9f69c53fa3a6d83342339809341f9dfcace92856 for each. Results were therefore equivalent for the sampled corpus and queries; this is not a universal compatibility proof.

Three randomized/interleaved storage repetitions per variant:

| Pipeline | Wall median / p95 | Process CPU median | Event-loop heartbeat median / p95 | Small-query scheduling median / p95 |
|---|---:|---:|---:|---:|
| Production-style materialized Python | 2.893 / 2.895 s | 2.042 s | 1246 / 2429 ms | 2389 / 2389 ms |
| Experimental incremental Python | 2.787 / 2.881 s | 2.319 s | 117 / 305 ms | 103 / 254 ms |
| Prototype B incremental worker | 2.804 / 2.833 s | 2.382 s | 28 / 86.5 ms | 16 / 49.3 ms |

The wall p95 uses only three cases and therefore equals its maximum; event-loop p95 is the median of per-run p95 samples and the legacy reference often yielded only one or two samples per multi-second block. Treat these as evidence of blocking differences, not stable SLOs.

The pure indexing stream also showed responsiveness improvement in median scheduling: Python incremental heartbeat median 68.1 ms (p95 190.3 ms), compared with B worker 7.0 ms (p95 74.4 ms); small-query scheduling median was 67.9 ms versus 6.4 ms (p95 207.1 vs 147.0 ms). B ran the native embedding call on one worker with the GIL released. It did not move Tree-sitter parsing, source extraction, JSON encoding, or SQLite out of the event loop.

The incremental source metrics reported medians of about 633 ms Python extraction-next time and 278 ms parse time; for B they were about 826 ms and 316 ms. Parse time is nested within extraction-next time, so these figures overlap and must not be added. Source reads/decode, query and database timings also vary across these few runs. Per-operation SQLite medians were similar across Python/B: JSON vector encoding about 65–66 μs/row, row insert about 14 μs, FTS5 insert about 28 μs, and per-file commit about 5.7 ms. Parsing/extraction and embedding work remain substantial; SQLite is synchronous and does block the loop, but the data do not show it as the sole or dominant throughput bottleneck.

Cancellation measurement used one worker, queue capacity two, a 512-record batch (568,100 UTF-8 input bytes). Cancellation was requested during the native call. The worker completed 139.7 ms after the request; caller cancellation returned after 140.2 ms, with no pending batches and all semaphore permits released. The native kernel was not forcibly interrupted; the result was discarded after the worker ended.

## 6. Lifecycle, failure, and limits

The 21 focused tests cover order and exact checksums; item/byte caps; oversized-item rejection before dispatch; source/AST equivalence; bounded queue/window; Python fallback without the extension; producer, worker and consumer failures; task cancellation and queue cleanup; cancellation during synchronous source/persistence; native-worker completion before cancellation returns; SQLite rollback, per-file restart, and released permits. The full suite passed after the semaphore-window correction. These are deterministic tested schedules, not proof against all races.

Cancellation is cooperative. A request arriving while synchronous file reading/parsing or SQLite commit runs waits until control reaches an await. An already-running native call is joined and its output discarded; queued work can be cancelled before dispatch. The open file transaction is rolled back on error before commit; earlier committed files remain. A failure after a successful per-file commit must be recovered by idempotent re-indexing, not rollback of committed data. No unsafe thread termination was used.

## 7. Answers to the requested questions

1. **Can the experiment be reproduced from a clean checkout?** The Phase 2F tests can: a clean-source replay passed 21/21 without legacy untracked scripts. The full historical suite and exact 814 corpus cannot: legacy helpers/fixtures are unversioned, and clean HEAD produces 813. The exact 814 source snapshot is identified by hash but not embedded in a clean checkout.
2. **Did the post-correction full suite pass?** Yes: 155 experimental tests, 7 relevant production search tests, 21 clean-source Phase 2F tests, 13 Rust tests, fmt, Clippy and release build passed. The Phase 2F run itself is partial only because safety-gated 50k measurements were skipped.
3. **Does streaming bound input/output memory?** Yes for live microbatch records and returned vectors: three in-flight batches, up to the configured item/byte caps, checksummed or persisted and released. The bound excludes current-file parser memory, metadata, native allocators, SQLite cache, and one oversized item required for rejection.
4. **Which microbatch size is appropriate?** No unique optimum is supported by five samples and overlapping dispersion. 64/128 items and at least 128 KiB fit the measured max chunk; choose based on actual latency/memory limits in a later production workload. 32 KiB is invalid for the largest measured chunk.
5. **Were 50k scenarios completed?** No. Three cases were skipped because the conservative 50k materialized estimate exceeded the 384 MiB process cap (512.7 MB estimated against a 402.7 MB cap). No cap was raised.
6. **What still blocks the event loop?** Synchronous Tree-sitter parse/chunk extraction, record creation, JSON serialization, SQLite row/FTS writes and commits, plus the hybrid-search FTS/vector decode/cosine/ranking path. A worker only moves embedding calculation.
7. **Are cancellation and recovery correct?** Permits, queues, and SQLite rollback/restart passed the named deterministic tests. Cancellation does not stop running native work or preempt synchronous parse/SQLite. No universal race-freedom claim is made.
8. **What does Python streaming add?** It reduces instrumented 5k Python allocations from 31.82 MB materialized to 2.27 MB incremental while preserving checksum; persistence-inclusive medians were 2.787 s incremental Python versus 2.893 s reference, but three runs are too few to attribute a reliable throughput gain.
9. **What additional benefit does Prototype B add?** In the isolated embedding stream it had lower observed latency and better heartbeat/query scheduling than Python incremental. With persistence included, B measured 2.804 s vs 2.787 s for Python incremental and 2.893 s for reference; this does not demonstrate a statistically reliable end-to-end throughput win. Its clearest measured benefit is responsiveness while the kernel runs.
10. **Is Prototype B ready for partial integration?** Conditionally, for a reversible opt-in experiment only after clean input/build provenance, deployment targets, compatibility policy and bounded-worker lifecycle are decided. It is not ready as a production default.
11. **What remains pending?** Track the 814 source snapshot and legacy fixtures; decide the canonical corpus baseline; define target Python/OS/architecture and wheel ABI matrix; design default-off flag and fallback diagnostics; decide embedding-version policy; decide executor limits/shutdown and production SLOs; rerun 50k only if the unchanged safety gate permits.

## 8. Artifacts and caveats

- results.json — corrected full-run metrics and provenance; status partial for the intentional 50k skips.
- results.checkpoint.json — final atomic checkpoint, identical bytes to results.json.
- results_pre_storage_correction.json and checkpoint — preserved run with mismatched WAL/order, excluded from final storage/order conclusions.
- results_initial_attempt.json and its checkpoint — preserved invalid heartbeat/oversized-accounting run, not evidence.
- learning.md — concept guide tied to the experimental code.
- integration_readiness.md — reversible proposal and remaining production decisions.

No production source, primary packaging, dependency manifest, search engine, schema, or stored database was changed for this phase.
