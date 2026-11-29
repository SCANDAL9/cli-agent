# Architecture decision — keep Prototype B isolated

## Decision

Continue **Prototype B behind the conservative experimental dispatcher** as the leading candidate for the next research phase. Keep the frozen Python implementation as the production provider and behavioral oracle. This is a reversible research choice, **not approval to integrate, package, or replace production code**.

The user’s provisional preference for B is supported by the measured embedding and full-index results, but not by median latency alone: B is materially more complex than A, has a version-sensitive Unicode implementation, has higher worker RSS than Python on the completed 50k replicated-real case, and did not complete several 50k cases within the safety limit.

## Evidence that drives the choice

| Evidence | Python original | Python `hash_cache` | Prototype A batch | Prototype B batch |
|---|---:|---:|---:|---:|
| Real 814 embedding, Phase 2D wall median | 717.84 ms | 474.94 ms | 320.57 ms | **113.73 ms** |
| Real 814 embedding, Phase 2D CPU median | 680.58 ms | 460.82 ms | 310.38 ms | **112.53 ms** |
| Real 814 worker RSS peak median | 31.7 MiB | 31.7 MiB | 64.6 MiB | **30.4 MiB** |
| Replicated-real 10k embedding, wall median | 7,909 ms | 5,194 ms | no timed samples; 384 MiB cap | **1,494 ms** |
| Replicated-real 50k embedding | 45.15 s, n=1 | 30.31 s, n=1 | RSS-limited | **7.69 s, n=1** |
| Full-index 814, wall median | 2,479 ms | — | — | **2,004 ms** |
| Full-index 10k, wall median | 13,483 ms | — | — | **8,252 ms** |

All reference-comparable successful rows had exact vector/persisted-row checksums. The 50k outcome has only one sample, so it supports feasibility and scale direction, not a reliable p95 or production capacity guarantee. Synthetic 50k embeddings and 50k full indexing were blocked by the configured worker RSS ceiling; those are **unmeasured**, not losing performance results.

Phase 2C independently measured B batch at 102.003 ms versus 623.708 ms for Python on the real 814 embedding workload and 1.861 s versus 2.456 s for full indexing. Those values corroborate direction, not exact Phase 2D timings: the two runs differ in measurement context. Phase 2D’s own within-run controls are the basis for this decision.

## Factor-by-factor comparison

| Factor | Python original | Python `hash_cache` | Prototype A | Prototype B |
|---|---|---|---|---|
| Performance | Correct reference; highest embedding medians among completed 814 comparisons. | Improves many embedding workloads without a native boundary; at 814 it remained slower than A/B. | Improves the 814 embedding reference but loses to B and carries extra expansion/conversion cost. | Best measured embedding medians on tested cases; full-index improvement is smaller because parsing and SQLite remain in the pipeline. |
| CPU | Highest Python CPU in the embedding comparisons. | Lower CPU than original on measured cases, but still spends time in Python hashing and cache operations. | Lower than Python at 814, but less favorable memory/time than B. | Lowest measured embedding CPU in tested reference-comparable workloads; not a search optimization. |
| Memory | Phase 2C Python-traced peak 2.015 MiB for the 814 provider run; Phase 2D RSS at 50k was 242.0 MiB. | Similar RSS to original at 814 and 50k; cache behavior does not imply a lower process footprint. | Phase 2D RSS peak was 56.7–65.6 MiB at 814 and 215–271 MiB at 5k; it crossed 384 MiB at 10k. Phase 2C traced allocations were 23.56 MiB for the 814 batch. | Phase 2C traced allocations were 1.78 MiB for the 814 batch. Phase 2D RSS was close to Python at small sizes, higher by ~21 MiB at 10k repeated/ distinct and ~33 MiB at replicated 50k. Tracemalloc misses native allocations. |
| Complexity | Lowest; serves as executable specification. | Moderate; cache key/eviction/lifetime and allocation tradeoffs must be maintained. | Rust core plus Python token expansion and weighted-token marshalling; retains much of Python’s intermediate representation. | Highest; moves tokenization/lowercasing/expansion to Rust and adds pinned Unicode tables, contextual `Final_Sigma`, surrogate handling, and binding/fallback seams. |
| Dependencies | No Rust extension dependency. | No additional dependency; standard Python hashing and mapping structures. | Experimental Rust workspace, Cargo lock, PyO3/Maturin build surface. | Same experimental Rust workspace/build surface; relies on pinned Rust Unicode behavior plus generated compatibility tables. No new production/root dependency was added. |
| Compatibility | Full reference contract, including Python’s dynamic numeric protocols. | Tested exact outputs, but Phase 1B showed a full-search median regression while indexing improved. | Exact on tested vector contracts, but Python must still expand and marshal tokens. | Exact on tested inputs through the dispatcher; direct B alone is not universally equivalent. Strict fallback protects tested duck-typed cases. No finite suite proves future runtime equivalence. |
| Maintainability | Best fallback and oracle; lowest specialist knowledge. | Simple compared with Rust, but cache semantics and uneven workload benefit need continued tests. | Keeps Unicode policy in Python, but introduces Rust build/debug learning and FFI. | Requires Rust and Python expertise plus Unicode-version governance; every Python/tokenizer behavior change needs a differential update. |
| Compilation and artifacts | No compile step or native artifact. | No compile step or native artifact. | Cold build cost was not measured. Existing local release extension: 624,096 bytes. | Cold build cost was not measured. Existing local release extension: 687,720 bytes (~63.6 KB larger than A). This is one local Linux `.so`, not wheel size. |
| Portability | Highest; follows the project’s Python environment. | Same as original. | Requires a compatible Rust/Python extension build for each target. | Same target-specific build requirement; this Unicode table baseline is specifically tested against CPython 3.12.15/UCD15.0. |
| Regression risk | Lowest; frozen behavior is still available for comparison and fallback. | Medium: hashing/cache behavior interacts with workload frequency; Phase 1B search results warn against universal adoption. | Medium/high: an FFI path and high intermediate memory increase add failure modes. | Highest of these choices: Unicode/runtime, invalid inputs, memory, packaging/ABI, and Python/Rust semantic drift all need explicit regression tests. |

### Why not choose A?

A moves only hashing, accumulation, and normalization. Python still performs expansion and creates weighted-token structures; the batch FFI boundary carries those structures. In Phase 2D it was slower than B at 814 and its sampled RSS was roughly twice B’s; at 5k its RSS reached 215–271 MiB, and 10k was blocked before timing by the cap. Keep A as an independent baseline, not as the favored direction.

### Why not choose `hash_cache` as the main candidate?

It is the low-complexity Python alternative and improves embedding times on this run. But Phase 1B’s real 814 index/search table showed 2,033 ms indexing versus 2,323 ms reference, while full search was 263 ms versus 212 ms reference (about 24% slower). The cache’s embedding gain therefore did not translate uniformly to end-to-end behavior. Retain it as a required comparator and possible targeted Python optimization, not as the default provider.

## Reversibility and decision gates

1. Production remains untouched and continues to use the Python reference.
2. Prototype A and B remain separate experiments; the dispatcher falls back to Python outside its exact validated subset.
3. A later integration proposal must separately demonstrate cross-version Unicode policy, fresh release builds and platform wheels, exact persistence/search parity, stable performance on realistic workloads including resource-safe 50k tests, and event-loop behavior.
4. If Unicode or packaging maintenance outweighs repeatable end-to-end benefit, retain Python or selectively apply a Python optimization. No production migration follows automatically from this recommendation.

## Remaining unknowns

- Cold and incremental Cargo/Maturin compile times were not measured.
- A distributable wheel/extension size matrix was not built; local `.so` sizes do not predict cross-platform packages.
- Performance on operating systems, architectures, Python versions, Unicode versions, or corpora other than the recorded cases is unknown.
- 50k synthetic embeddings and 50k full indexing remain incomplete under the safety cap.
- No concurrency, GIL release, worker pool, or search optimization has been implemented or measured in Phase 2D.
