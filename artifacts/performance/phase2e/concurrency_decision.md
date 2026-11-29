# Phase 2E concurrency decision

## Decision

**Do not integrate Rust into production yet.** Keep Python as the production implementation and behavioral oracle. Continue Prototype B as an isolated candidate using this provisional execution shape:

1. A single bounded worker initially.
2. A bounded queue (capacity 2 is the conservative starting point) plus a sliding in-flight window of `queue capacity + worker count`.
3. Rust B called outside the event-loop thread.
4. PyO3 `Python::detach` around native-only work.
5. Incremental consumption in microlots; evaluate 128–256 items as a starting range, not a fixed contract.
6. Python fallback and exact differential checks remain mandatory.

This is a reversible research recommendation, not an integration authorization or a claim that it meets a production SLO.

## Why this shape

E3 separates two often-confused effects: it releases the GIL, letting other Python threads progress, but keeps the synchronous native call on the calling thread. The event loop still cannot schedule its own tasks during that call. E5 combines GIL detachment with worker dispatch, so the caller's loop can continue while Rust computes and the GIL is available to other Python threads.

There is a cost: on the real 814-chunk isolated full-batch run, E5 took 358.50 ms median versus E2's 304.43 ms. When the work is already fast and the caller does not need to remain responsive, the dispatch and result handoff are pure overhead. The worker is selected to protect responsiveness, not because it always improves wall time.

On a replicated 5k input, E5 batch 256 was about 7.5% slower than a whole-batch E5 run while using about 32.5% less worker RSS in the timed comparison. Its measured performance was a useful tradeoff, but two repeats and a loaded host are not enough to establish a general optimum. E2 batch 128 was faster, but it cannot keep the event-loop thread responsive.

## Tradeoffs and guardrails

| Concern | Evidence | Guardrail for any later integration study |
|---|---|---|
| Event-loop responsiveness | Worker variants reduce median heartbeat delay; sync GIL-detached E3 does not. | Offload synchronous CPU work; test the real call site and persistence path. |
| GIL availability | Detached variants allow more Python counter progress during native compute. | Never infer event-loop responsiveness from GIL release alone. |
| Throughput | Worker overhead hurts small work; 2/4 workers were inconsistent. | Start with one worker, add concurrency only against an explicit workload/SLO. |
| Memory | Microlots reduce output/worker peaks; a corrected sliding window also bounds out-of-order results; the harness still retains full input text. | Keep queued, running, and reordered batches inside the configured window; stream source ingestion before claiming end-to-end bounded memory. |
| Cancellation | Coroutine cancellation was quick, but a running call finished its current microlot. | Define cancellation checkpoints and wait for worker completion; do not kill threads. |
| Persistence | Synchronous SQLite/FTS5 on the event-loop thread leaves heartbeat tails. | Audit persistence separately; do not attribute all latency to embeddings. |
| Correctness | Exact checks passed for tested vectors, ordering, SQLite sets, cancellation, and repeats. | Finite tests do not establish universal race freedom; keep Python fallback/reference. |
| Portability | Existing Nix pin and release build worked; PyO3 and native artifacts add build/runtime obligations. | Test supported platforms and Python ABI before any production packaging proposal. |

## When workers are counterproductive

- Short queries where executor scheduling and FFI conversion cost approaches the useful compute time.
- Workloads whose caller does not need to stay responsive and that already run as one batch.
- CPU saturation, excessive worker counts, unbounded queues, or workloads with significant Python work under the GIL.
- Operations where the event loop remains blocked by unrelated synchronous I/O, such as the SQLite simulation here.

After correcting the reorder window, the supplemental 1k saturation rerun measured E5 small-query medians of 3.62, 4.31, and 8.26 ms with one, two, and four workers; bulk throughput medians were about 2,027, 2,832, and 2,729 chunks/s. With only two repetitions on a heavily loaded host, these figures do not establish an optimum. They do confirm that four workers admit a larger bounded in-flight window (12 versus 3 at one worker), so the memory/backpressure budget grows with worker count.

## Cancellation and overload policy

Coroutine cancellation is not native-operation cancellation. A worker already inside the native call cannot be forcibly stopped safely. The harness sets a cooperative stop and the operation exits after its current microlot. During saturation, bounded queues keep backlog finite but increase queue wait and submit latency. Any production design must define what happens to accepted work, partially completed batches, errors, shutdown, and retries before choosing a pool size.

## Open questions before integration

1. Can real application indexing produce source text incrementally without retaining all chunks?
2. How much event-loop tail comes from parsing, embedding, SQLite/FTS5 persistence, and result assembly in an end-to-end production-shaped run?
3. What are the actual workload size distribution, query latency objective, cancellation expectations, and acceptable memory envelope?
4. Does 128–256 remain a good microlot range under more repetitions, a quieter host, and real async request concurrency?
5. How should shutdown drain or abandon queued work without corrupting application state?

Until these questions are answered and the next phase is explicitly approved, Python remains the only production backend. Do not add internal Rust parallelism based on this evidence.
