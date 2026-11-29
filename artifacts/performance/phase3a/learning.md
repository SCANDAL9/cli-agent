# Phase 3A — Learning guide

## Start with the existing seam

The application already has an abstraction: `EmbeddingProvider` in `src/cli_agent/search.py` defines asynchronous `embed_query` and `embed_texts`. `HybridSearchEngine` accepts a provider in its constructor. This is the important architectural foundation: search asks for embeddings without knowing whether Python or Rust computes them.

| Concept | In this codebase |
|---|---|
| **Dependency Inversion** | `HybridSearchEngine` depends on `EmbeddingProvider`, not PyO3 or `phase2c_native`. High-level search policy is insulated from implementation details. |
| **Strategy Pattern** | Python, Rust, and shadow providers implement the same two operations; configuration chooses the strategy. |
| **Adapter Pattern** | `RustEmbeddingProvider` translates the Python provider contract into the native extension's function calls, input rules, errors, and result lists. |
| **Feature flag** | `AgentConfig.embedding_provider` and `CLI_AGENT_EMBEDDING_PROVIDER` select `python`, `rust`, or `shadow`. The default is `python`; there is no automatic Rust activation. |

## Files and responsibilities

- `src/cli_agent/config.py` — validates `[embeddings].provider` and lets `CLI_AGENT_EMBEDDING_PROVIDER` override TOML. Invalid values fail early rather than silently selecting a mode.
- `src/cli_agent/main.py::_configure_embedding_provider` — configures the existing lazy search factory before application search use. It imports the adapter only for explicit Rust/shadow selection.
- `src/cli_agent/main.py::_run_cli_with_cleanup` — closes provider-owned work before `asyncio.run` tears down the application event loop.
- `src/cli_agent/search.py::configure_embedding_provider_factory` — a narrow composition seam for the existing lazy singleton. `get_hybrid_search_engine` invokes the factory only when the engine is first needed. `HybridSearchEngine.aclose` forwards lifecycle ownership to providers that expose an async close method.
- `src/cli_agent/rust_embedding_provider.py` — optional adapter, compatibility dispatcher, bounded worker, shadow sampler, and structured local events.
- `experiments/rust_embeddings/crates/python-bindings-b/src/lib.rs` — adds GIL-released calls while preserving the experimental module and its existing algorithm.
- `experiments/rust_embeddings/phase3a/benchmark_application.py` — isolated application-path runner with random interleaving and the inherited RSS cap preflight. It is not imported by production.

## Lazy loading and graceful degradation

Importing the application does not import `phase2c_native`. Only explicit `rust`/`shadow` configuration creates the adapter; the extension itself is imported on the first compatible embedding call. Missing, dynamic-loader-incompatible, and API-incompatible extensions are classified and use Python. Unsupported Python input types and a single input above the 128 KiB cap also use Python. A bug raised during native calculation is **not** turned into a fallback in Rust mode: hiding that would make correctness failures hard to diagnose.

Graceful degradation is selective, not a blanket `try/except`. In shadow mode, Python computes the authoritative output; a bounded native comparison can report a mismatch or error without changing what search persists. The event records contain provider/mode, sizes, timings, reason codes, and vector digests—not source text.

## FFI, ABI, and owned data

The Python/Rust boundary is an FFI boundary. PyO3 converts Python text into owned Rust data while holding the GIL. The new methods then use PyO3's `Python::detach` for the native-only computation. Rust does not keep borrowed `&str` views into Python objects after detaching; the owned `String` or codepoint data remains valid independently of the Python runtime.

The extension was built as a `cp312-cp312` wheel, not `abi3`. That tag means this artifact is for CPython 3.12's ABI, not all Python versions. The wheel's `manylinux_2_34_x86_64` tag and successful local import verify only the tested Linux x86_64 lane; they do not establish macOS, Windows, other architectures, or other glibc baselines. The Nix shell's default Python was 3.14.8, so the build command explicitly selected `.venv/bin/python` (3.12.15). Omitting `--interpreter` can build the wrong wheel for the target environment.

## Worker lifecycle, GIL, and cancellation

One `RustEmbeddingProvider` owns one reusable `ThreadPoolExecutor(max_workers=1)`. An `asyncio.Semaphore` limits submitted calls to three total: one running plus two queued. Calls are split into at most 64 strings and at most 128 KiB of UTF-8 input per native batch. A too-large individual string is processed by Python rather than truncated.

GIL release and event-loop responsiveness are different:

1. Releasing the GIL allows another Python thread to execute while Rust calculates.
2. Calling Rust synchronously from the event-loop thread still blocks that event loop.
3. The provider therefore submits the native call to its one worker and awaits the result.

Cancellation of a coroutine cannot safely kill an executing native thread. If native work has started, the adapter must keep awaiting the same shielded future—even if the caller cancels repeatedly—before returning cancellation; if it is still queued, its concurrent future can be cancelled. An independent review found that swallowing a second `CancelledError` released tracking too early; a repeated-cancel regression now verifies that the caller stays pending and the active permit remains held until the native gate opens. `aclose` drains active native futures and shuts down the worker. These are tested schedules, not a proof that every possible concurrent schedule is race-free.

## Shadow checks and observability

Shadow mode limits comparison to one sampled call, up to 128 texts and 128 KiB. The extension's result is never used by the caller. Exact binary64 values are compared, and SHA-256 digests permit mismatch evidence without logging text or full vectors. Local Python logging carries structured `embedding_event` values; no telemetry service is configured.

## Build and local activation

The main application remains on `uv_build`; the native wheel is a separate experiment. From the repository root, a local build can be reproduced with:

```bash
wheel_dir=$(mktemp -d)
(
  cd experiments/rust_embeddings/phase2c
  nix develop .. -c maturin build \
    --release \
    --interpreter ../../../.venv/bin/python \
    --out "$wheel_dir"
)
uv pip install --no-deps --target "$wheel_dir/native" "$wheel_dir"/*.whl
PYTHONPATH="$wheel_dir/native:src" .venv/bin/python -c \
  'import phase2c_native; print(phase2c_native.__file__)'
```

The Phase 3A wheel was also installed with `uv pip --no-deps --target` into a temporary directory, then imported and exercised under CPython 3.12.15 while `rustc` was absent from `PATH`. A local session can select a mode without editing project defaults:

```bash
CLI_AGENT_EMBEDDING_PROVIDER=rust <usual-cli-agent-command>
CLI_AGENT_EMBEDDING_PROVIDER=shadow <usual-cli-agent-command>
CLI_AGENT_EMBEDDING_PROVIDER=python <usual-cli-agent-command>
```

Alternatively, set `[embeddings] provider = "rust"` in the user config. Use `python` to roll back immediately. The extension can be removed without changing the database; a missing extension also uses Python in Rust mode.

The root package was separately built from the current dirty working tree (not a clean checkout) with the existing Nix development shell and `uv build --wheel`; `uv_build` ran in uv's isolated build environment, and neither `pyproject.toml` nor the project's declared dependencies changed. The resulting `cli_agent-0.1.0-py3-none-any.whl` (197,638 bytes) installed into a temporary target and imported on CPython 3.12.15 with `rustc` absent from `PATH`. The imported config selected `python`, and `phase2c_native` was absent from `sys.modules`. This verifies wheel creation, installation, and package/config import without the extension; it does not claim a full CLI execution, which remains deferred under the existing RSS safety cap.

## What the measurements do and do not teach

The isolated provider fixture proves finite vector, JSON persistence, and search-result equality. It does not prove universal equivalence across all Python/Unicode versions or operating systems.

The application benchmark was stopped after its Python pilot reported a 776,696 KiB process high-water RSS, above the preserved 384 MiB cap. The measured pilot is not a baseline comparison, and no Rust end-to-end gain or responsiveness improvement is claimed. The runner was then hardened to sample process RSS from child start and refuse workload execution above the cap; that guard was not validated by rerunning the memory-heavy application import. Synchronous Tree-sitter parsing, SQLite writes, JSON decoding, cosine scoring, and ranking remain Python/application-path work; the worker moves only embedding calculation. Before another benchmark, first establish a clean, attributable startup-memory preflight that remains within the existing cap—do not raise the cap to force the run.
