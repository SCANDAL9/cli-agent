# Phase 2C learning guide: moving the text pipeline to Rust

Prototype B moves text preprocessing into an isolated Rust core while leaving storage and search in Python. It demonstrates fewer Python-created token objects and fewer PyO3 calls, but it does **not** establish unrestricted equivalence: a custom dimensions object implementing `__index__` still differs from Python's original `%` behavior.

## Quick path

Run these commands from the repository root:

```bash
cd experiments/rust_embeddings
nix develop .#default -c cargo test --workspace
nix develop .#default -c cargo build --release --workspace --examples
cd phase2c
nix develop ..#default -c sh -c 'export VIRTUAL_ENV="$PWD/../../../.venv"; export PATH="$VIRTUAL_ENV/bin:$PATH"; maturin develop --release'
cd ../../..
PYTHONPATH=src:.venv/lib/python3.12/site-packages .venv/bin/python - <<'PY'
import phase2c_native

one = phase2c_native.embed_text("myHTTPServer loginToken", 64)
batch = phase2c_native.embed_texts(["myHTTPServer loginToken"], 64)
assert one == batch[0]
assert len(one) == 64
print(one[:4])
PY
```

`cargo test` exercises the native core without Python. Maturin builds the separate extension in release mode and installs it into the existing experimental virtual environment. The example imports only Prototype B; it does not alter the production package.

## Prototype A and B at a glance

| Concern | Prototype A | Prototype B |
|---|---|---|
| Input to native code | Python-created `list[tuple[str, float]]` | Original Python text |
| Tokenization and expansion | Python | Rust core |
| Hash, buckets, accumulation, normalization | Shared Rust accumulator | Same Rust accumulator |
| Main intermediate representation | Materialized weighted token strings, weights, and nested Python containers | Borrowed slices of the transformed UTF-8 text; weighted tokens are visited as they are found |
| Python/Rust boundary | Converts weighted-token structures | Converts text input and the returned vector; batch API amortizes the call |
| Unicode corner cases | Python owns all text processing | Version-pinned CPython-compatible lowercase data; safe surrogate fallback |

The shared accumulator is in `experiments/rust_embeddings/crates/embedding-core/src/lib.rs`. B's independent text-processing core is in `crates/text-embedding-core/src/lib.rs`; its PyO3 adapter is in `crates/python-bindings-b/src/lib.rs`.

## `String`, `&str`, UTF-8, and Python strings

- `String` owns a growable UTF-8 byte buffer. It is appropriate when Rust must keep or modify text.
- `&str` is a borrowed view of valid UTF-8 bytes. It owns nothing and cannot outlive the text it references. B's valid-text fast path passes a borrowed `&str` from PyO3 into the core and does not retain it.
- A Rust `char` is one Unicode scalar value, not one byte and not one grapheme cluster. Iterating `str::char_indices()` yields a scalar plus its UTF-8 byte offset. The offsets can then safely slice the original string.
- Python `str` can contain isolated surrogate code points, but Rust `str` cannot: surrogates are not Unicode scalar values. The binding therefore first tries PyO3's UTF-8 view. Only when that fails does it ask CPython to encode UTF-32 little-endian with `surrogatepass`, copy the code points into `Vec<u32>`, and call the core's code-point fallback. Surrogates stay delimiters and do not join neighboring ASCII tokens.

Example: in `"café"`, the final `é` is two UTF-8 bytes but one Rust `char`. In `"login\ud800Auth"`, the unpaired surrogate cannot be part of `&str`; the fallback preserves it and the ASCII tokenizer sees a separator.

## Regex semantics and the exact text order

The Python reference does not use Unicode `\w` or `\b`. It applies an explicit ASCII camel-case boundary pattern, calls `str.lower()`, then extracts `[a-zA-Z0-9]+`. B preserves that order:

1. Split ASCII lowercase-or-digit followed by ASCII uppercase, inserting a space.
2. Apply CPython 3.12.15-compatible lowercase.
3. Scan only ASCII letters and digits; every other byte/code point separates tokens.
4. Emit a raw token, then its `stem:` token immediately when the raw token length is at least five.
5. Emit each present concept anchor once, after all raw/stem tokens, in fixed cluster order.

Visually similar regexes can have different character classes. For example, a Rust regex using `\w` by default recognizes Unicode word characters; that would not match the Python source's literal ASCII ranges. The core therefore uses simple explicit ASCII predicates rather than adding a regex crate. Combining marks and non-Latin letters do not become token characters; they separate ASCII runs just as they do in the reference.

Lowercasing is the difficult part. Python 3.12.15 uses Unicode 15.0 tables and contextual Final_Sigma rules; the configured Rust toolchain uses newer Unicode data. B pins CPython's `Cased` and `Case_Ignorable` properties, includes the tested scalar lowercase compatibility data, and fingerprints the full code-point mapping. See [`UNICODE_COMPATIBILITY.md`](../../../experiments/rust_embeddings/UNICODE_COMPATIBILITY.md) for the evidence, generator constraints, and source links. If the Python baseline changes, regenerate and re-test those tables instead of assuming Rust's current tables are equivalent.

## Iterators, slices, and streaming expansion

An iterator produces values as a consumer asks for them. A slice such as `&text[start..end]` borrows a contiguous range; it does not allocate another token string. B scans bytes, recognizes ASCII token boundaries, and passes each token slice to the shared accumulator immediately.

This is the central design difference from A. A must cross the Python/Rust boundary with materialized token/weight pairs. B computes a raw token's weight and optional four-byte stem using a small stack buffer, then hashes and accumulates both before continuing. The eight anchor-presence flags are a fixed-size `[bool; 8]`; anchors are emitted after scanning. Normal embedding calls do not build a `Vec<String>` of tokens. The `_trace_embed_text` API intentionally materializes intermediate stages for tests and is not used for performance timing.

Useful signatures to read:

```rust
pub fn embed_text(text: &str, dimensions: isize) -> Result<Vec<f64>, EmbeddingError>
pub fn embed_texts(texts: &[&str], dimensions: isize) -> Result<Vec<Vec<f64>>, EmbeddingError>
```

The borrowed input lifetime is short: the result contains numeric vectors, not references to the source text. `Result` makes allocation or dimension errors explicit rather than panicking on external input.

## Lifetimes, copies, and allocations

The lifetimes describe how long a borrow remains valid. PyO3's `Bound<'py, PyString>` is tied to the Python interpreter lifetime `'py`; the core's `&str` is used only during the call. No text pointer is stored after returning to Python.

Copies/allocations that remain in the normal B path:

| Operation | Allocation or copy | Why it exists |
|---|---|---|
| Camel split | `String` only if a boundary must be inserted; otherwise `Cow::Borrowed` | The transformed text differs only for camel boundaries |
| Unicode lowercase | Owned transformed string when lowercase changes text | The original Python value cannot be mutated |
| Tokenization | No owned token string on the valid UTF-8 path | Tokens are slices into the transformed string |
| Embedding vector | `Vec<f64>` sized to `dimensions` | It is the returned numeric result |
| Batch results | `Vec<Vec<f64>>` plus Python-side lists/floats on return | The public API returns one independent vector per input |
| Isolated-surrogate fallback | Temporary UTF-32 bytes and `Vec<u32>` | Rust UTF-8 `str` cannot represent a surrogate |

The core calls `try_reserve`/`try_reserve_exact` before fallible allocations and maps failures into `EmbeddingError`; the binding maps them to Python exceptions. A and B share one accumulator so hashing, big-endian MD5 interpretation, accumulation order, and CPython-compatible normalization are not duplicated.

## Locality of cache and work per input

Sequential byte scanning touches adjacent bytes, which is cache-friendly. A avoids token-buffer allocation during the Rust hashing step but receives a Python-built object graph (lists, tuples, strings, floats). B eliminates most of that intermediate graph, but still returns a dimension-sized vector for each text. Returning a large batch also means all output vectors exist together; processing a batch is not automatically constant-memory. The caller can bound that output residency by using microbatches.

`Vec` grows when capacity is insufficient. The accumulator knows its final dimension up front and reserves it once. The batch result vector reserves one slot at a time because arbitrary Python iterables may not expose a trustworthy length; a future capacity optimization would need evidence and should not alter iterable/error behavior.

## Individual calls, batches, and microbatches

- **Individual:** easiest error attribution and lowest temporary batch storage, but one Python/Rust call per text.
- **Full batch:** one call for many texts; avoids repeated dispatch but retains all returned vectors until the call completes.
- **Microbatch:** limits result residency while amortizing calls. This harness tests sizes 8, 16, 32, and 64 as well as individual and full-corpus calls.

The Phase 2C `results.json` is the authority for the measured tradeoff. The full-corpus run found B substantially faster than the Python and A hashing pipelines, while B single and batch timings were close; the Rust-core and PyO3 B batch results were also close. The exact medians, paired deltas, p95, MAD, IQR, and run order are in the report and raw JSON. That is evidence against claiming an automatic batch win: the batching benefit depends on boundary overhead and result-conversion cost, not on the word “batch” in the API.

Indexing was much less accelerated than the isolated embedding kernel because parsing, reads, JSON serialization, and SQLite writes still run in Python/native dependencies. Search uses persisted vectors and did not become faster just because embedding creation changed. The read-only phase audit separates SQLite fetch, JSON decoding, cosine, ranking, and result construction; its instrumentation is diagnostic and not additive to end-to-end search timing.

## Reproduce and inspect

```bash
PYTHONPATH=src:.venv/lib/python3.12/site-packages \
  .venv/bin/pytest -q --no-cov \
  experiments/rust_embeddings/tests/test_phase2c_text_pipeline.py \
  experiments/rust_embeddings/tests/test_phase2c_performance.py

.venv/bin/python experiments/rust_embeddings/bench/run_phase2c_performance.py
```

The first command checks vectors, serialized JSON, stage traces, invalid inputs, persisted rows, and search result parity. The benchmark writes `report.md` and `results.json` only when they do not already exist. `--refresh-memory-only` is reserved for rerunning isolated memory probes while preserving the timing samples.

## Files to study

| File | What to look for |
|---|---|
| `crates/embedding-core/src/lib.rs` | Shared ordered hash accumulator, MD5 bytes, `Result`, and CPython's compensated sum |
| `crates/text-embedding-core/src/lib.rs` | Borrowed text slices, `Cow`, token/stem emission, fixed anchor state, trace-only materialization |
| `crates/text-embedding-core/src/unicode_compat.rs` | Pinned lowercasing, contextual sigma, and UCD-version guard |
| `crates/text-embedding-core/src/unicode_tables.rs` | Generated Cased and Case_Ignorable intervals |
| `crates/python-bindings-b/src/lib.rs` | PyO3 lifetimes, valid UTF-8 borrow, surrogate fallback, Python error mapping, batch API |
| `tests/test_phase2c_text_pipeline.py` | Stage-by-stage differential tests and the documented custom-dimension incompatibility |
| `bench/run_phase2c_performance.py` | Randomized paired benchmarks, separate allocation/RSS probes, and read-only search audit |

## Compatibility boundary

The differential tests and real-corpus indexing/search fixture match exactly for tested standard Python integer dimensions, including f64 bits and serialized rows. One unsupported duck-typed dimension case remains known and pinned: `IndexDimension().__index__() -> 1` returns an embedding in B but raises `TypeError` in the Python reference for a non-empty token stream. Results therefore correctly set `overall_equivalent` to `false`; this prototype is educational and experimental, not ready to integrate.
