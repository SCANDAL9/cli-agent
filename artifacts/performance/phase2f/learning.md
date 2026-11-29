# Phase 2F — Learning Notes

This guide explains the experimental implementation, not a production change. Python remains the production implementation. The Rust extension is built under `experiments/rust_embeddings/` and is never loaded by production code.

## 1. Lazy iteration and streaming

`iter_python_paths()` in `experiments/rust_embeddings/bench/phase2f_streaming.py` follows the same `Path.rglob("*.py")` traversal order as production. It does **not** sort or retain all paths and does not read all file bodies. `file_hash_manifest()` sorts path names separately so the source-tree checksum is canonical; the stream records its actual traversal-order checksum. `iter_source_records()` opens one file at a time, parses its bytes with Tree-sitter, yields chunks in AST traversal order, and then advances to the next file. The path list and per-file chunk metadata are small global structures; source text and embeddings are not retained for the entire repository.

Python generators suspend at `yield`. A consumer can therefore finish one chunk or microbatch before the producer constructs the next one. This is the key difference from `list(generator)`: the latter eagerly retains every yielded item.

The tree-sitter parser still needs a whole source file. During that file, Python retains its bytes, decoded lines, parse tree, covered-line set, and the current chunk. Thus the experiment streams *between files and chunks*, but parser memory is bounded by the largest file, not by the microbatch byte cap.

Try the small example:

```python
from phase2f_streaming import StreamRecord, iter_microbatches

records = (StreamRecord(str(i), text) for i, text in enumerate(["alpha", "東京", "beta"]))
for batch in iter_microbatches(records, max_items=2, max_input_bytes=16):
    print([record.record_id for record in batch.records], batch.input_utf8_bytes)
```

## 2. Microbatching and memory bounds

`MicrobatchIterator` applies two independent limits: `max_items` bounds count, while `max_input_bytes` bounds the sum of UTF-8 payload bytes in a batch. The text is measured with `surrogatepass` so Python fallback inputs can still be sized. A single record larger than the byte budget raises `OversizedRecordError`; it is not split, truncated, or silently skipped.

The stream pipeline retains a bounded input window of `queue_capacity + consumer_count` batches. With queue capacity 2 and one consumer, at most three batches are admitted, including the active batch. It records:

- admitted input UTF-8 bytes (plus one microbatch lookahead record);
- a conservative worker-side input-copy estimate while a worker call is active;
- actual `sys.getsizeof` totals for live Python output lists and float objects;
- a combined logical retained-byte estimate from those components.

These byte fields are **not a full heap measurement**. They exclude `StreamRecord` metadata/dict overhead, queue internals, Python allocator fragmentation, Tree-sitter's native tree, SQLite page cache, and extension allocator details. `tracemalloc` and process RSS are measured in separate replays to cover different views. A worker thread is in the same process, so process RSS/high-water includes it; it is not a separate child process.

With `N` chunks and window size `W`, the embedding pipeline's retained record/output working set is approximately `O(W × batch_size)` rather than `O(N)`. Whole-file parsing adds `O(max_file_size + max_file_tree)`, and the deterministic path list adds `O(number_of_files)`. The materialized reference deliberately retains all `N` records to make the contrast measurable.

## 3. Backpressure, semaphores, and ordering

`run_embedding_stream()` acquires a semaphore permit **before** pulling the next microbatch. A permit is held while a batch is queued, embedded, checksummed, and consumed/persisted; it is released only after the consumer finishes. This propagates a slow consumer's pressure back to the source instead of merely limiting the visible queue.

The queue is bounded separately. Queue capacity limits waiting batches; the semaphore window also counts the one active consumer batch. If the consumer or synchronous SQLite sink slows down, the producer stops pulling source records once all permits are in use.

There is one ordered consumer. That preserves file and result order and makes incremental checksums comparable, but it also creates **head-of-line blocking**: a slow batch delays later batches even if they are ready. More consumers might reduce that delay but could complicate ordering, SQLite transaction scope, memory limits, and CPU contention; Phase 2F intentionally does not add them.

## 4. Errors, cancellation, and structured concurrency

The producer and consumer are children of one `asyncio.TaskGroup`. If either fails, the task group cancels its sibling, waits for child cleanup, drains queued batches, and calls the sink's `abort()` hook. A worker exception is propagated, not converted into a successful empty result. `ExceptionGroup` is expected when a child task fails under `TaskGroup`.

`asyncio` cancellation is cooperative. It is observed at an `await`, not while Python is synchronously reading/parsing a file or executing a SQLite call. A cancellation requested during such a synchronous segment is delayed until control returns to the event loop. If a worker future is already running, `asyncio.shield()` prevents cancellation from discarding ownership of the future; the pipeline waits for the operation to finish and discards its result before returning cancellation. It does not terminate a thread or stop a native call mid-kernel.

This makes resource cleanup predictable for the schedules tested, but does not prove universal race freedom. Cancellation response time depends on the current synchronous segment and the remaining native batch. A queued coroutine cancellation and actual worker termination are different events.

## 5. Transactions and recovery

`IsolatedSQLiteSink` is confined to the event-loop thread; its SQLite connection is never passed to the Rust worker. It uses the production column layout and JSON vector encoding in a disposable database, with the production SQLite WAL mode, foreign-key setting, and 30-second busy timeout. Rows and FTS5 entries are inserted synchronously, and a source-file group commits when its last chunk is consumed. An exception before that boundary rolls back the open file transaction; earlier committed files remain durable. Restart tests reprocess the failed file and verify the rows and FTS query.

The experimental sink's `abort()` only rolls back the currently open transaction. This matches per-file atomicity, not an all-repository transaction. A future production retry policy would need to decide whether it restarts the whole indexing run or resumes only from a durable file checkpoint.

## 6. PyO3 ownership, GIL release, and RAII

The Phase 2E binding (`experiments/rust_embeddings/crates/python-bindings-concurrency/src/lib.rs`) first validates Python strings while holding the GIL. To release the GIL safely, it copies them into owned Rust `String`s, drops the borrowed Python handles, and moves the owned data into `Python::detach`. The native calculation uses only Rust-owned data; when it returns, the GIL is reacquired and `Vec<Vec<f64>>` is converted into Python lists.

Rust ownership and `Drop` provide deterministic cleanup: owned strings, vectors, and temporary buffers are dropped at the end of their scope, including error returns. RAII does not make copying free. For batch inputs, UTF-8 bytes are copied across the boundary; returned `f64` values are materialized as Python float objects. Larger batches amortize call overhead but increase peak live input/output memory and can delay cancellation until completion.

Releasing the GIL does not make a synchronous call asynchronous. It lets other Python threads run. The event loop remains blocked if the call is made directly on its thread; Phase 2F submits it to one `ThreadPoolExecutor` worker, and the extension also releases the GIL during its Rust kernel.

## 7. Reproducible builds and ABI

`experiments/rust_embeddings/flake.nix` and `flake.lock` pin the Nix development toolchain; `Cargo.lock` pins Rust dependency resolution. `maturin` builds a wheel from the isolated crate. A reproducible source build still depends on the selected operating system, CPU architecture, Rust target, Python interpreter, native linker, and compatible Python ABI.

The current PyO3 crates use `extension-module` but do not declare the stable `abi3` feature. Therefore, do not assume one binary wheel works across Python minor versions. The extension must be built and tested for each intended platform/Python combination. The existing experiment validates only the current NixOS/Linux x86_64 environment and its current CPython. It does not establish macOS, Windows, ARM, musl, or alternate CPython compatibility.

The Rust text pipeline also has version-sensitive Unicode behavior. The project records its Python and Unicode compatibility constraints in `experiments/rust_embeddings/UNICODE_COMPATIBILITY.md`; an integration must pin and differentially test those semantics rather than relying on visual similarity between regexes or lowercase functions.

## 8. Reproduction commands

Run these from the repository root. `nix develop` selects the Nix environment but **does not change the command's working directory**, so every Cargo invocation must name the isolated workspace manifest explicitly:

```sh
nix develop ./experiments/rust_embeddings -c cargo test --manifest-path experiments/rust_embeddings/Cargo.toml --workspace --locked --offline
nix develop ./experiments/rust_embeddings -c cargo fmt --manifest-path experiments/rust_embeddings/Cargo.toml --all -- --check
nix develop ./experiments/rust_embeddings -c cargo clippy --manifest-path experiments/rust_embeddings/Cargo.toml --workspace --all-targets --locked --offline -- -D warnings
nix develop ./experiments/rust_embeddings -c cargo build --manifest-path experiments/rust_embeddings/Cargo.toml --workspace --release --locked --offline
nix develop ./experiments/rust_embeddings -c .venv/bin/python -m pytest -q --no-cov -p no:cacheprovider experiments/rust_embeddings/tests/test_phase2f_streaming.py
```

Use a fresh external `CARGO_TARGET_DIR` for a clean-build measurement and a second build against the same target directory for the incremental measurement. The final report records the exact command, environment, hashes, corpus manifest, and any required untracked historical inputs. A clean `HEAD` has 813 chunks; the historical 814-chunk measurement corresponds to a separate dirty source snapshot. The stream now follows production `rglob` order; canonical source hashes sort path names independently.


## 9. What the Phase 2F measurements actually show

The 5k synthetic allocation replay reports tracemalloc peaks of 31.82 MB for the deliberately materialized Python reference, 2.27 MB for the incremental Python stream, and 1.44 MB for Prototype B. The sampled process RSS peaks were about 116.5–117.7 MB and do not establish an RSS reduction: the process baseline dominates, RSS is sampled every 10 ms, and native/allocator details are not visible to tracemalloc.

The 814-chunk Rust-worker stream reduced median heartbeat delay from 68.1 ms to 7.0 ms in this run. That is not the same as an end-to-end speedup: parsing and synchronous persistence remain on the event-loop thread. In the persistence comparison the median full-run wall times were 2.893 s for the production-style Python reference, 2.787 s for incremental Python, and 2.804 s for B with a worker. Read a responsiveness benefit separately from a throughput benefit.

The measurement has five samples for real-corpus microbatches, three for the storage and source-shape comparisons, and two or three for larger synthetic cases. Nearest-rank p95 is the maximum when sample counts are this small. Use the detailed results.json for every median, p95, MAD, IQR, throughput, byte-window, CPU, RSS and correctness checksum; do not declare one microbatch size a proven optimum.

## 10. Provenance and replay

A clean source archive at commit 72c2e43aef99b7abc24455c20b9493b95de4f5cc generated 813 chunks (manifest SHA-256 3b57f694784f2e7d80e8b3438274d31a69790c5aa1f7498ae39be0eacb5a2dc9; length-framed chunk text SHA-256 7ff35e4fac6b892104b250c2ac9d080945de2734640afe6509b173ec7747e8ac). The historical 814 corpus came from a dirty LSP source snapshot (the local lsp.py SHA-256 is 5d32c74cc4b178b5899c5ba0e670431cc5bb91009a65813b5b5b82b5e529790e); that unversioned source difference adds a nested function chunk. All 21 Phase 2F tests passed on the clean source archive without legacy scripts/performance. The production traversal-order digest was ac172a29120569dc87dd5ea80ce6fd163b07629f083b7daf4e56eaa3aeb86756. The older full experimental suite still needs its eight hash-listed untracked helpers/reports/fixtures from report.md.

The reproducible development pins are experiments/rust_embeddings/flake.lock and Cargo.lock plus root uv.lock. A fresh release build in an external Cargo target took 57 seconds; repeating with the same target took 0.9 seconds. The Phase2E cp312 Linux x86_64 wheel was 270,254 bytes and its shared extension 664,240 bytes. Only this platform/Python ABI lane was tested; no cross-platform compatibility follows from the build.

