# Phase 2D — Concepts to understand before the next phase

This guide explains why the Phase 2D result is **“Prototype B for more isolated research; Python in production.”** Start with compatibility, then measurements, then Unicode and system boundaries. None of the examples below changes production behavior.

## 1. Python’s dynamic numeric protocol and a safe fast path

Python arithmetic is behavior dispatch, not just a machine integer conversion. An object with `__index__` can be accepted by some APIs yet preserve its own type for a later `%` or comparison. `bool` is an `int` subclass, and subclasses can override behavior. Converting to Rust `isize` at the binding boundary can therefore change the exception or result.

Prototype B’s direct binding has this conceptual shape:

```python
if isinstance(dimensions, int):  # Too broad for an exact compatibility boundary.
    call_rust(dimensions)
```

Because `isinstance(True, int)` is true and subclasses count, this is not a safe equivalence proof. The experimental dispatcher instead makes the fast path deliberately narrow:

```python
if type(text) is str and type(dimensions) is int and 1 <= dimensions <= 256:
    return rust_embed(text, dimensions)
return frozen_python_reference(text, dimensions)
```

Exact-type checks do **not** redefine the Python API: they select which implementation is trusted for this call. Fallback preserves the reference’s behavior for the unvalidated domain. The tested range is finite evidence, not proof about arbitrary Python objects or future runtimes.

## 2. Prototype A versus B: where the boundary sits

Prototype A accepts a Python list of already expanded weighted tokens. Python pays for tokenization, expansion, strings/tuples, and conversion before Rust hashes. Prototype B accepts original strings and performs those stages inside the Rust pipeline. B therefore removes many Python objects and boundary transfers, but it also ports language semantics—especially Unicode casing—that A never owns.

For one vector, work grows with the text length, number of emitted/expanded tokens, hashing work, and vector dimension. For a corpus, batching reduces repeated crossing overhead, but the batch itself can increase live memory. “More in Rust” is not automatically more memory-efficient: Phase 2D saw B’s worker RSS above Python at 10k and replicated 50k, while A’s pre-expanded batch hit the cap earlier.

## 3. Unicode is versioned behavior

`str.lower()` is not merely a fixed ASCII mapping. The full tokenizer depends on case conversion, contextual `Final_Sigma`, code-point classification, and handling of isolated surrogate code points. Python strings can contain surrogate code points; Rust `str` is valid UTF-8 and cannot represent them directly. Prototype B’s exceptional binding/core path therefore handles Python’s surrogate case separately.

The Phase 2C table generator is `experiments/rust_embeddings/tools/generate_unicode_tables.py`. It intentionally refuses to run unless the interpreter is **CPython 3.12.15 / UCD 15.0.0**, then reads CPython’s private C API predicates through `ctypes`. It emitted 437 `Case_Ignorable` and 157 `Cased` ranges. Rust 1.99.1’s standard library used Unicode 17.0.0, which is why B pins the contextual properties rather than assuming the host’s current tables match Python.

Reproduce the generator output without changing the repository:

```bash
.venv/bin/python experiments/rust_embeddings/tools/generate_unicode_tables.py /tmp/unicode_tables.rs
sha256sum /tmp/unicode_tables.rs
```

Expected unformatted generator SHA-256: `0488c3426fb828ea820dac40f69ddcde8c169c6b1b2723ddab49ef8034a158e0`. The checked-in file is cargo-formatted, so its file hash differs; a Phase 2D check parsed and compared every ordered tuple and found the data equal. After a Python/Rust/Unicode update, do not just compare file hashes: regenerate under the intended baseline, format in the locked Rust environment, compare semantic ranges and mapping fingerprints, and run all staged Unicode differential tests (including contextual sigma, newly assigned characters, combining marks, non-Latin alphabets, and surrogates).

This private-API generator is a maintenance liability: a Python patch release can invalidate its exact-version guard even when the Unicode database version is unchanged. A future decision may need an explicit support policy or a generator based on a versioned Unicode data file; that would require separate approval and validation.

## 4. How to read the scale evidence

| Measure | What it answers | What it does not answer |
|---|---|---|
| Wall time | User-visible elapsed time for the timed operation | CPU cost by itself; OS scheduling and I/O can contribute |
| Process CPU time | CPU consumed by the benchmark process | Native child CPU unless the runner’s process boundary includes it |
| Throughput | Inputs completed per measured interval | Tail latency or behavior under concurrent callers |
| Median | Center of the sample | Tail behavior; on n=1 it is one observation |
| p95 nearest-rank | A sample tail marker | A stable tail estimate from only 1–3 observations |
| MAD / IQR | Robust spread around the center / middle 50% | A confidence interval or proof that small differences are real |
| RSS | Resident pages for Python + native code + loaded libraries | Python allocation count or exact peak between 50 ms polls |
| `tracemalloc` | Python-traced allocated bytes | Rust allocator usage, native buffers, or total RSS |

In the 814 batch Phase 2C probe, B had 1.78 MiB Python-traced peak versus A’s 23.56 MiB, but those figures do not mean B’s whole process uses 13× less memory. Phase 2D’s process RSS showed B around 30 MiB at 814 and roughly 275 MiB for the one successful 50k replicated-real sample. These are different views and different measurement runs.

The workload records dimensions, input length distribution, token frequency/repetition, Unicode distribution, and input hashes. Repeated-token inputs stress reuse opportunities; distinct-token inputs stress many unique hashes. Replicated-real inputs preserve real text lengths/order but duplicate entries, so they are not equivalent to a real 50k repository.

The 50k cap outcomes are lessons too: Prototype A’s 10k pre-expanded batch crossed a 384 MiB worker limit before timing, while B completed some 50k embedding workloads but not the synthetic or full-index cases. A bounded experiment may truthfully end `partial`; do not turn a resource guard into a fabricated latency number.

## 5. Why a faster embedder does not make search equally faster

Indexing combines parsing/chunking, embedding, serialization, database writes, and filesystem behavior. Replacing the embedder speeds only its share of total work. Amdahl’s law expresses this ceiling:

```text
overall speedup = 1 / ((1 - f) + f / s)
```

Here `f` is the fraction of end-to-end time spent in the optimized component and `s` is that component’s speedup. Phase 2D does not claim an exact `f`: the full-index timer includes multiple stages and we did not add instrumentation to production code. Phase 2C’s indexed/search measurements are a useful historical reference, not a decomposition that can be summed into a new answer.

The search audit reads persisted vectors. Its Phase 2C instrumented medians put JSON decoding around 36.3–37.5 ms/query and cosine around 25.2–26.4 ms over 814 rows, while query embedding was roughly 0.11–0.12 ms. That makes vector decoding/scanning a separate candidate from embedding. Instrumented stage timers can perturb work and are not safely additive to a wall-time benchmark.

## 6. GIL is not the event loop

- **GIL:** permits only one thread at a time to run Python bytecode in a conventional CPython build.
- **Event loop:** runs callbacks/tasks on its thread. If that thread calls synchronous native code, the loop is blocked until that call returns—even if native code releases the GIL.
- **Worker:** moves work to another thread, but a worker holding the GIL may still prevent the loop thread from executing Python promptly.
- **Backpressure:** bounds queued work so input rate cannot grow memory without limit.
- **Cancellation:** cancelling the awaiting coroutine does not automatically terminate an in-progress native call or thread; a design must say whether work completes and its result is discarded, supports cooperative cancellation points, or is not cancellable.

The future six-way matrix is: Python synchronous; Python worker; Rust synchronous with GIL held/released; Rust worker with GIL held/released. For each, measure heartbeat drift and missed ticks alongside request latency, throughput, CPU, queue depth/wait, bounded-queue behavior, worker saturation, cancellation completion and RSS. Keep worker counts and queues bounded. No such experiment was run in Phase 2D.

## 7. Future search alternatives need exact-output controls

The planned comparisons are Python current behavior, a bounded decoded-vector cache, NumPy, Rust JSON decoding plus cosine, a contiguous vector representation, isolated versioned binary storage, and vector indexes. Keep one immutable DB snapshot and query list; compare exact result IDs/order/scores and tie-breaking. For approximate indexes, report recall against the current exact ranking. Measure JSON decode, cosine, SQL and end-to-end latency separately, plus memory and index/storage size. Cache invalidation and binary-format migration/rollback are product contracts, not mere micro-optimizations.

## 8. Reproduce the current checks

```bash
.venv/bin/python -m pytest experiments/rust_embeddings/tests -q -o addopts=''
.venv/bin/python experiments/rust_embeddings/bench/phase2d_scalability.py \
  --section embedding --sizes 814 --cases real_corpus_814 \
  --output /tmp/phase2d-results.json
```

For resumed work, pass `--resume` with the same output file. The harness records hashes and writes atomically. The current active shell did not expose `rustc`; a fresh build should be done only in an already configured approved Nix development shell, not by installing tools globally.
