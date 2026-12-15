# Learning guide: Python, Rust, asyncio, and concurrency

This guide connects the experiment to the current application. The production implementation remains Python; all Rust dispatch variants described here are experimental.

## The moving parts

### Process and thread

A **process** owns an address space and OS resources. A **thread** is an execution path within that process; threads share process memory but each has its own stack and scheduling state. The benchmark monitor reports aggregate parent/worker RSS because looking at only the parent would miss the cost of executor threads/processes. This harness uses threads, not child worker processes.

### The GIL and CPython thread states

In the tested CPython 3.12 build, the Global Interpreter Lock (GIL) coordinates access to Python objects and interpreter state. A Python thread must be attached to the interpreter with a thread state and acquire the GIL before manipulating ordinary Python objects. The GIL means two Python threads do not execute Python bytecode in parallel in this build, though they can overlap while one is waiting on I/O or releases the lock.

PyO3 0.30.1 exposes `Python::detach` for a native region that no longer accesses Python objects. Prototype B first converts Python text to owned Rust `String` values while attached, then runs the native computation in a detached closure. It reacquires Python access to build Python result objects. This enables another Python thread to run during native work; it does not move the caller off its current OS thread.

### Asyncio event loop

An asyncio event loop runs coroutine steps cooperatively on its thread. A coroutine yields at `await`; the loop then schedules other ready work. Calling CPU-heavy synchronous code directly from that thread prevents it from reaching the next `await`. The production search/embedding path is synchronous at the embedding call boundary; the harness models this explicitly as E0/E2/E3. The event-loop heartbeat shows that E3's GIL release does not help the loop when the loop thread itself is inside the synchronous call.

In production, `src/cli_agent/search.py:147–170` implements `_hash_embed` and the local provider's `async embed_query`/`embed_texts` wrappers; those wrappers call Python CPU work without an internal yielding `await`. `HybridSearchEngine.index_file` awaits `embed_texts` at `search.py:407–416`, and `HybridSearchEngine.search` awaits `embed_query` at `search.py:473–505`, but awaiting an async function does not guarantee it yields. SQLite calls also execute synchronously in those paths. The command invokes search at `src/cli_agent/main.py:2026–2028`. The experimental E0/E2/E3 paths make the call-thread distinction visible without changing those production modules.

**Asynchrony**, **concurrency**, and **parallelism** are different:

- Asynchrony is non-blocking control flow: a coroutine yields while waiting.
- Concurrency is managing multiple tasks whose progress can interleave.
- Parallelism is executing work simultaneously on multiple CPU cores.

`asyncio.to_thread`/an executor creates a concurrency boundary for blocking work; it does not guarantee CPU parallelism for Python bytecode. A native Rust function can compute in parallel with Python only if it releases the GIL, and this phase intentionally did not parallelize the Rust kernel itself.

### Ownership, `Send`, and `Sync`

Rust ownership answers who is responsible for a value and when it is destroyed. `String` owns UTF-8 bytes; `&str` is a borrowed view that cannot outlive its owner. The detached closure needs values it can use without Python, so the binding gives it owned Rust strings and a batch. This involves a Python-to-Rust copy. Keeping borrowed views into Python objects across detachment would violate interpreter/lifetime constraints.

`Send` means a value can safely move to another thread; `Sync` means shared references can safely be used across threads. Worker execution relies on thread-safe ownership rather than sharing mutable Python objects. The binding keeps Python objects on the attached side and sends owned Rust data into the native closure. These traits are compile-time guarantees for specific types, not proof that the whole program is race-free.

### Worker pools, queues, and scheduling

A worker pool reuses a bounded number of threads instead of creating one thread per request. It adds dispatch, queueing, wakeups, synchronization, context switches, and memory. When CPU is saturated, additional workers compete for cores and can increase tail latency even when they improve some aggregate throughput.

Backpressure prevents producers from creating unlimited pending work. A bounded input queue alone is insufficient when multiple consumers finish out of order: fast workers can repeatedly dequeue new batches while a slow early batch prevents ordered consumption, accumulating completed vectors in a reorder map. The corrected harness uses a sliding semaphore window of `queue_capacity + consumer_count`. A slot is acquired before submission and returned only after the batch is checksummed/consumed in input order and any optional isolated persistence completes. This bounds the combined queued, running, and reordered batches. Queue wait remains measured separately from call latency. If arrival rate exceeds service rate, the bounded window fills and submitters wait; overload is controlled, not eliminated.

### Cancellation and cooperative stop

Cancelling a coroutine changes its asyncio task state and delivers cancellation at a suspension point. It cannot safely kill an OS thread in the middle of native code. The experiment checks a cooperative stop signal at microlot boundaries, then waits for the executor worker to exit. Therefore there can be residual work after cancellation. Smaller microlots can reduce cancellation latency and in-flight memory, but increase dispatch overhead.

### Streaming and bounded memory

Streaming means consuming data incrementally instead of materializing every input and every output simultaneously. The bounded queue, sliding in-flight window, and incremental checksum prevent an unbounded output/reordering backlog. However, the Phase 2E harness still loads all source strings into a Python list before processing. Its memory guarantee is therefore limited to pipeline work and output retention, not full source ingestion. The next proof would need a chunk iterator that reads and yields source text incrementally and a memory measurement across the complete path.

## Reading the variants

| Variant | Main lesson |
|---|---|
| E0 Python on loop | Simple, but CPU-heavy work stalls loop scheduling. |
| E1 Python worker | Loop can yield, but Python bytecode still competes for the GIL and does not execute in parallel. |
| E2 Rust sync/GIL held | Faster core, but blocks the loop and Python threads while called there. |
| E3 Rust sync/GIL detached | Other Python threads progress, but the synchronous caller's event-loop thread is still blocked. |
| E4 Rust worker/GIL held | Loop can run between Python scheduling points, but the worker's long-held GIL delays Python callbacks. |
| E5 Rust worker/GIL detached | The best responsiveness shape in this experiment; dispatch overhead and synchronous persistence still matter. |

## Interpreting the data responsibly

The 814 real chunks are a small, bounded workload; 1k/5k are replicated-real, not new source corpora. The 10k runs have one timing sample. In the 5k microlot comparison, n=2 is exploratory. p95 with tiny samples is only a descriptive nearest-rank statistic. `tracemalloc` sees Python allocations, not Rust allocator memory; RSS sees more of the process but is sampled every 50 ms and can miss brief peaks. GIL-counter probes and memory instrumentation perturb execution and must not be confused with ordinary throughput runs.

The event-loop heartbeat and the Python busy-thread counter answer different questions: one measures whether the loop thread can schedule its own coroutine; the other shows whether another Python thread receives execution time during native compute. A good result in one does not imply a good result in the other.

## Reproducible exploration

From the repository root:

```sh
nix develop ./experiments/rust_embeddings
.venv/bin/python -m pytest -q --no-cov \
  experiments/rust_embeddings/tests/test_phase2e_native.py \
  experiments/rust_embeddings/tests/test_phase2e_concurrency.py
```

The phase runner accepts section/workload controls and writes atomic checkpoints; inspect its `--help` before running a benchmark. Keep the checked-in safety limits unchanged. Results and exact invocation metadata are in `results.json`.
