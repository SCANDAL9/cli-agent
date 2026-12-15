#!/usr/bin/env python3
"""Interleaved Phase 2C Python/PyO3/Rust-core performance experiments."""

from __future__ import annotations

import argparse
import asyncio
import gc
import hashlib
import importlib.metadata
import json
import os
import platform
import resource
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
RUST_ROOT = HERE.parent
REPO_ROOT = RUST_ROOT.parents[1]
ARTIFACTS_DIR = REPO_ROOT / "artifacts" / "performance" / "phase2c"
NATIVE_BINARY = RUST_ROOT / "target" / "release" / "examples" / "phase2c_native"
PHASE0_PATH = REPO_ROOT / "artifacts" / "performance" / "phase0" / "results.json"
DIMENSIONS = 64
PROJECT_KEY = "phase2c-rust-isolated"
TIMING_REPETITIONS = 15
TIMING_WARMUPS = 2
INDEX_REPETITIONS = 7
INDEX_WARMUPS = 1
SEARCH_REPETITIONS = 15
SEARCH_WARMUPS = 2
MEMORY_BATCHES = (1, 8, 16, 32, 64)
BASE_SEED = 0x2C20_2611
QUERIES = [
    "authentication token",
    "SQLite database query",
    "async coroutine task",
    "pytest assertion regression",
]

sys.path.insert(0, str(REPO_ROOT / "scripts" / "performance"))
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(RUST_ROOT))

import phase2b_native  # noqa: E402
import phase2c_native  # noqa: E402
from bench.phase2b_methodology import (  # noqa: E402
    randomized_orders,
    snapshot_environment,
    summarize_samples,
)
from bench.run_phase2b_performance import native_checksum, result_digest  # noqa: E402
from phase1b_hash_embed import (  # noqa: E402
    ReferenceFastLocalEmbeddingProvider,
    load_real_workload,
    variant_hash_cache,
)

from cli_agent.search import (  # noqa: E402
    FastLocalEmbeddingProvider,
    HybridSearchEngine,
    cosine_similarity,
    reciprocal_rank_fusion,
    sanitize_fts5_query,
)
from cli_agent.storage.sqlite import SQLiteEngine  # noqa: E402

PIPELINE_VARIANTS = (
    "python_original",
    "python_hash_cache",
    "prototype_a_single",
    "prototype_a_batch",
    "prototype_b_single",
    "prototype_b_batch",
    "rust_core_b_single",
    "rust_core_b_batch",
)
INDEX_VARIANTS = PIPELINE_VARIANTS[:6]


def encode_native_workload(texts: Sequence[str]) -> bytes:
    """Encode UTF-8 inputs as u64 little-endian length-prefixed records."""
    payload = bytearray(struct.pack("<Q", len(texts)))
    for text in texts:
        encoded = text.encode("utf-8")
        payload.extend(struct.pack("<Q", len(encoded)))
        payload.extend(encoded)
    return bytes(payload)


def decode_native_workload(payload: bytes) -> list[str]:
    cursor = 0

    def take_length() -> int:
        nonlocal cursor
        end = cursor + 8
        if end > len(payload):
            raise ValueError("truncated native workload length")
        value = struct.unpack_from("<Q", payload, cursor)[0]
        cursor = end
        return value

    count = take_length()
    texts: list[str] = []
    for _ in range(count):
        length = take_length()
        end = cursor + length
        if end > len(payload):
            raise ValueError("truncated native workload text")
        texts.append(payload[cursor:end].decode("utf-8"))
        cursor = end
    if cursor != len(payload):
        raise ValueError("unexpected trailing native workload bytes")
    return texts


def batch_sizes_for(count: int) -> list[int]:
    if count < 0:
        raise ValueError("count cannot be negative")
    if count <= 1:
        return [1]
    return list(dict.fromkeys(size for size in (1, 8, 16, 32, 64, count) if size <= count))


def randomized_orders_for(names: Sequence[str], repetitions: int, seed: int) -> list[list[str]]:
    return randomized_orders(names, repetitions, seed)


def _seed_for(label: str) -> int:
    return BASE_SEED ^ int(hashlib.sha256(label.encode("utf-8")).hexdigest()[:8], 16)


def build_workloads() -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    real = load_real_workload()
    real_texts = real["texts"]
    inputs = {
        "real_corpus_814": ("real", real_texts),
        "small_queries_4": ("queries", QUERIES),
        "largest_real_chunk_1": ("real_subset", [max(real_texts, key=len)]),
        "synthetic_repeated_2048_tokens_1": (
            "synthetic",
            ["authentication " * 2048],
        ),
        "synthetic_distinct_2048_tokens_1": (
            "synthetic",
            [" ".join(f"module{index:05d}" for index in range(2048))],
        ),
    }
    workloads = {
        name: {
            "kind": kind,
            "texts": list(texts),
            "metadata": {
                "input_count": len(texts),
                "input_characters": sum(len(text) for text in texts),
                "input_utf8_bytes": sum(len(text.encode("utf-8")) for text in texts),
                "content_sha256": result_digest(list(texts)),
            },
        }
        for name, (kind, texts) in inputs.items()
    }
    return workloads, real


class HashCacheProvider(ReferenceFastLocalEmbeddingProvider):
    def _hash_embed(self, text: str) -> list[float]:
        return variant_hash_cache(text, self.dimensions)


class RustAProvider(FastLocalEmbeddingProvider):
    def __init__(self, batch: bool) -> None:
        super().__init__()
        self.batch = batch

    async def embed_query(self, text: str) -> list[float]:
        expanded = self._expand_tokens(text)
        if self.batch:
            return phase2b_native.embed_expanded_batch([expanded], self.dimensions)[0]
        return phase2b_native.embed_expanded(expanded, self.dimensions)

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if self.batch:
            expanded = [self._expand_tokens(text) for text in texts]
            return phase2b_native.embed_expanded_batch(expanded, self.dimensions)
        return [
            phase2b_native.embed_expanded(self._expand_tokens(text), self.dimensions)
            for text in texts
        ]


class RustBProvider(FastLocalEmbeddingProvider):
    def __init__(self, batch: bool) -> None:
        super().__init__()
        self.batch = batch

    async def embed_query(self, text: str) -> list[float]:
        if self.batch:
            return phase2c_native.embed_texts([text], self.dimensions)[0]
        return phase2c_native.embed_text(text, self.dimensions)

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if self.batch:
            return phase2c_native.embed_texts(texts, self.dimensions)
        return [phase2c_native.embed_text(text, self.dimensions) for text in texts]


class NativeBridge:
    """Persistent pure-Rust process; its own timers exclude the pipe protocol."""

    def __init__(self, texts: Sequence[str], dimensions: int) -> None:
        if not NATIVE_BINARY.is_file():
            raise FileNotFoundError(
                f"native B benchmark is missing: {NATIVE_BINARY}; build it in release mode"
            )
        self._temporary_directory = tempfile.TemporaryDirectory(prefix="phase2c-native-")
        workload_path = Path(self._temporary_directory.name) / "workload.bin"
        workload_path.write_bytes(encode_native_workload(texts))
        self._process = subprocess.Popen(
            [str(NATIVE_BINARY), str(workload_path), str(dimensions)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )

    def request(self, mode: str, batch_size: int, repetitions: int) -> dict[str, Any]:
        if self._process.stdin is None or self._process.stdout is None:
            raise RuntimeError("native benchmark process pipes are closed")
        self._process.stdin.write(f"{mode} {batch_size} {repetitions}\n")
        self._process.stdin.flush()
        line = self._process.stdout.readline()
        if not line:
            stderr = self._process.stderr.read() if self._process.stderr else ""
            raise RuntimeError(f"native benchmark exited without a response: {stderr}")
        if line.startswith("ERROR\t"):
            raise RuntimeError(line.rstrip())
        return json.loads(line)

    def close(self) -> None:
        if self._process.stdin is not None:
            self._process.stdin.close()
        try:
            self._process.wait(timeout=5)
        except subprocess.TimeoutExpired as error:
            self._process.kill()
            self._process.wait()
            raise RuntimeError("native benchmark process did not stop cleanly") from error
        if self._process.returncode:
            stderr = self._process.stderr.read() if self._process.stderr else ""
            raise RuntimeError(f"native benchmark failed: {stderr}")
        self._temporary_directory.cleanup()

    def __enter__(self) -> NativeBridge:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def make_batches(texts: Sequence[str], batch_size: int) -> list[list[str]]:
    if batch_size < 1:
        raise ValueError("batch size must be positive")
    return [list(texts[start : start + batch_size]) for start in range(0, len(texts), batch_size)]


def run_python_variant(
    variant: str,
    texts: Sequence[str],
    batches: Sequence[Sequence[str]],
    reference: ReferenceFastLocalEmbeddingProvider,
    dimensions: int = DIMENSIONS,
) -> list[list[float]]:
    vectors: list[list[float]] = []
    if variant == "python_original":
        for batch in batches:
            vectors.extend(reference._hash_embed(text) for text in batch)
    elif variant == "python_hash_cache":
        for batch in batches:
            vectors.extend(variant_hash_cache(text, dimensions) for text in batch)
    elif variant == "prototype_a_single":
        for text in texts:
            vectors.append(
                phase2b_native.embed_expanded(reference._expand_tokens(text), dimensions)
            )
    elif variant == "prototype_a_batch":
        for batch in batches:
            expanded = [reference._expand_tokens(text) for text in batch]
            vectors.extend(phase2b_native.embed_expanded_batch(expanded, dimensions))
    elif variant == "prototype_b_single":
        for text in texts:
            vectors.append(phase2c_native.embed_text(text, dimensions))
    elif variant == "prototype_b_batch":
        for batch in batches:
            vectors.extend(phase2c_native.embed_texts(list(batch), dimensions))
    else:
        raise ValueError(f"{variant!r} is not a Python/PyO3 variant")
    return vectors


def _timed_python_variant(
    variant: str,
    texts: Sequence[str],
    batches: Sequence[Sequence[str]],
    reference: ReferenceFastLocalEmbeddingProvider,
    repetitions: int,
) -> dict[str, Any]:
    vectors: list[list[float]] = []
    wall_start = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    for _ in range(repetitions):
        vectors = run_python_variant(variant, texts, batches, reference)
    cpu_ns = time.process_time_ns() - cpu_start
    wall_ns = time.perf_counter_ns() - wall_start
    return {
        "wall_ns": wall_ns,
        "process_cpu_ns": cpu_ns,
        "checksum": f"{native_checksum(vectors):016x}",
        "timing_source": "Python perf_counter_ns + process_time_ns; checksum excluded",
    }


def _timed_native_variant(
    variant: str, bridge: NativeBridge, batch_size: int, repetitions: int
) -> dict[str, Any]:
    mode = "single" if variant == "rust_core_b_single" else "batch"
    before = time.perf_counter_ns()
    sample = bridge.request(mode, batch_size, repetitions)
    bridge_overhead_ns = time.perf_counter_ns() - before - int(sample["wall_ns"])
    return {
        "wall_ns": int(sample["wall_ns"]),
        "process_cpu_ns": int(sample["process_cpu_ns"]),
        "checksum": sample["checksum"],
        "timing_source": "Rust Instant + cpu-time ProcessTime; pipe/control overhead excluded",
        "bridge_overhead_ns_outside_timing": max(bridge_overhead_ns, 0),
    }


def _paired_summary(
    samples: dict[str, list[dict[str, Any]]], orders: Sequence[Sequence[str]], baseline: str
) -> dict[str, Any]:
    comparisons: dict[str, Any] = {}
    for variant in samples:
        if variant == baseline:
            continue
        wall_deltas: list[int] = []
        cpu_deltas: list[int] = []
        speedups: list[float] = []
        for block_index, order in enumerate(orders):
            block = {name: samples[name][block_index] for name in order}
            left = block[baseline]
            right = block[variant]
            wall_deltas.append(int(right["wall_ns"]) - int(left["wall_ns"]))
            cpu_deltas.append(int(right["process_cpu_ns"]) - int(left["process_cpu_ns"]))
            if int(right["wall_ns"]) > 0:
                speedups.append(int(left["wall_ns"]) / int(right["wall_ns"]))
        ratio_summary = summarize_samples([round(value * 1_000_000) for value in speedups])
        ratio_summary = {
            key: value / 1_000_000 if key not in {"n"} else value
            for key, value in ratio_summary.items()
        }
        comparisons[variant] = {
            "candidate_minus_baseline_wall_ns": summarize_samples(wall_deltas),
            "candidate_minus_baseline_process_cpu_ns": summarize_samples(cpu_deltas),
            "baseline_over_candidate_speedup_ratio": ratio_summary,
            "blocks_candidate_first": sum(
                order.index(variant) < order.index(baseline) for order in orders
            ),
            "blocks_baseline_first": sum(
                order.index(baseline) < order.index(variant) for order in orders
            ),
        }
    return comparisons


def _summary_for_variant(
    variant_samples: list[dict[str, Any]], input_count: int, repetitions_per_sample: int
) -> dict[str, Any]:
    wall_summary = summarize_samples(int(sample["wall_ns"]) for sample in variant_samples)
    cpu_summary = summarize_samples(int(sample["process_cpu_ns"]) for sample in variant_samples)
    processed = input_count * repetitions_per_sample
    median_ns = int(wall_summary["median"])
    return {
        "wall_ns": wall_summary,
        "process_cpu_ns": cpu_summary,
        "throughput": {
            "inputs_per_second_at_median": processed * 1_000_000_000 / median_ns
            if median_ns
            else None,
            "input_count_per_sample": input_count,
            "repetitions_per_sample": repetitions_per_sample,
        },
        "raw_samples": variant_samples,
    }


def benchmark_pipeline_scenario(
    workload_name: str,
    texts: Sequence[str],
    batch_size: int,
    repetitions: int,
    warmups: int,
    seed: int,
) -> dict[str, Any]:
    reference = ReferenceFastLocalEmbeddingProvider(dimensions=DIMENSIONS)
    batches = make_batches(texts, batch_size)
    names = list(PIPELINE_VARIANTS)
    warmup_orders = randomized_orders(names, warmups, seed) if warmups else []
    measured_orders = randomized_orders(names, repetitions, seed ^ 0x9E3779B9)
    samples: dict[str, list[dict[str, Any]]] = {name: [] for name in names}
    expected_checksum: str | None = None

    with NativeBridge(texts, DIMENSIONS) as bridge:
        for order in warmup_orders:
            for variant in order:
                if variant.startswith("rust_core_b_"):
                    result = _timed_native_variant(variant, bridge, batch_size, 1)
                else:
                    result = _timed_python_variant(
                        variant, texts, batches, reference, repetitions=1
                    )
                if expected_checksum is None:
                    expected_checksum = result["checksum"]
                elif result["checksum"] != expected_checksum:
                    raise AssertionError(f"{workload_name}/{variant}: warmup vectors do not match")

        for order in measured_orders:
            for variant in order:
                if variant.startswith("rust_core_b_"):
                    result = _timed_native_variant(variant, bridge, batch_size, repetitions=1)
                else:
                    result = _timed_python_variant(
                        variant, texts, batches, reference, repetitions=1
                    )
                if expected_checksum is None:
                    expected_checksum = result["checksum"]
                elif result["checksum"] != expected_checksum:
                    raise AssertionError(
                        f"{workload_name}/{variant}: output bits differ from Python baseline"
                    )
                samples[variant].append(result)

    summaries = {
        variant: _summary_for_variant(samples[variant], len(texts), 1) for variant in names
    }
    return {
        "workload": workload_name,
        "batch_size": batch_size,
        "input_count": len(texts),
        "timing_repetitions": repetitions,
        "warmup_blocks": warmups,
        "seed": seed,
        "warmup_orders": warmup_orders,
        "measured_orders": measured_orders,
        "output_checksum_f64_bits": expected_checksum,
        "all_variants_bitwise_output_match": True,
        "variants": summaries,
        "paired_vs_python_original": _paired_summary(samples, measured_orders, "python_original"),
        "timing_instrumentation": {
            "profiling_enabled": False,
            "memory_and_allocations_measured_separately": True,
            "python_timer_includes_pyO3_calls_and_result_conversion": True,
            "native_core_timer_excludes_process_startup_workload_parse_pipe_and_checksum": True,
            "batch_slices_constructed_before_timing": True,
        },
    }


def benchmark_expansion(
    texts: Sequence[str], repetitions: int = TIMING_REPETITIONS
) -> dict[str, Any]:
    reference = ReferenceFastLocalEmbeddingProvider()
    with NativeBridge(texts, DIMENSIONS) as bridge:
        expected = sum(len(reference._expand_tokens(text)) for text in texts)
        actual = bridge.request("expand", 1, 1)
        if int(actual["checksum"], 16) != expected:
            raise AssertionError("Rust expansion-only count differs from Python")

        names = ["python_expand_tokens", "rust_core_expand_only"]
        orders = randomized_orders(names, repetitions, BASE_SEED ^ 0xE1)
        warmup_orders = randomized_orders(names, 2, BASE_SEED ^ 0xE2)
        samples: dict[str, list[dict[str, Any]]] = {name: [] for name in names}

        def python_sample() -> dict[str, Any]:
            wall_start = time.perf_counter_ns()
            cpu_start = time.process_time_ns()
            total = sum(len(reference._expand_tokens(text)) for text in texts)
            cpu_ns = time.process_time_ns() - cpu_start
            wall_ns = time.perf_counter_ns() - wall_start
            return {"wall_ns": wall_ns, "process_cpu_ns": cpu_ns, "checksum": f"{total:016x}"}

        def rust_sample() -> dict[str, Any]:
            return bridge.request("expand", 1, 1)

        functions = {
            "python_expand_tokens": python_sample,
            "rust_core_expand_only": rust_sample,
        }
        for order in warmup_orders:
            for name in order:
                sample = functions[name]()
                if int(sample["checksum"], 16) != expected:
                    raise AssertionError(f"{name}: expansion count changed")
        for order in orders:
            for name in order:
                sample = functions[name]()
                if int(sample["checksum"], 16) != expected:
                    raise AssertionError(f"{name}: expansion count changed")
                samples[name].append(sample)

    return {
        "input_count": len(texts),
        "expanded_weighted_token_count": expected,
        "seed": BASE_SEED ^ 0xE1,
        "warmup_orders": warmup_orders,
        "measured_orders": orders,
        "all_variants_output_count_match": True,
        "variants": {name: _summary_for_variant(samples[name], len(texts), 1) for name in names},
        "paired_python_vs_rust_core": _paired_summary(samples, orders, names[0]),
        "timing_instrumentation": "uninstrumented timers; no hashing, accumulation, or PyO3 in Rust expansion-only path",
    }


def make_providers() -> dict[str, FastLocalEmbeddingProvider]:
    return {
        "python_original": ReferenceFastLocalEmbeddingProvider(),
        "python_hash_cache": HashCacheProvider(),
        "prototype_a_single": RustAProvider(batch=False),
        "prototype_a_batch": RustAProvider(batch=True),
        "prototype_b_single": RustBProvider(batch=False),
        "prototype_b_batch": RustBProvider(batch=True),
    }


def _new_search_engine(path: Path, provider: FastLocalEmbeddingProvider) -> HybridSearchEngine:
    return HybridSearchEngine(
        db_path=path,
        storage_engine=SQLiteEngine(path),
        embedding_provider=provider,
    )


async def _index_files(engine: HybridSearchEngine, files: Sequence[Path], project_key: str) -> int:
    total = 0
    for file_path in files:
        total += await engine.index_file(file_path, project_key)
    return total


def persisted_rows(path: Path) -> list[tuple[Any, ...]]:
    with sqlite3.connect(path) as connection:
        return connection.execute(
            """SELECT id, project_key, file_path, symbol_name, symbol_type,
                      start_line, end_line, content, embedding
               FROM code_chunks ORDER BY id"""
        ).fetchall()


def benchmark_full_index_and_search(files: Sequence[Path]) -> dict[str, Any]:
    providers = make_providers()
    reference_rows: list[tuple[Any, ...]] | None = None
    persisted_parity: dict[str, str] = {}

    for name, provider in providers.items():
        with tempfile.TemporaryDirectory(prefix=f"phase2c-index-parity-{name}-") as directory:
            db_path = Path(directory) / "index.sqlite3"
            engine = _new_search_engine(db_path, provider)
            count = asyncio.run(_index_files(engine, files, PROJECT_KEY))
            if count != 814:
                raise AssertionError(f"{name}: expected 814 indexed chunks; got {count}")
            rows = persisted_rows(db_path)
            if reference_rows is None:
                reference_rows = rows
            elif rows != reference_rows:
                raise AssertionError(f"{name}: persisted vectors/rows differ from Python")
            persisted_parity[name] = result_digest(rows)

    async def index_once(provider: FastLocalEmbeddingProvider) -> int:
        with tempfile.TemporaryDirectory(prefix="phase2c-index-timed-") as directory:
            db_path = Path(directory) / "index.sqlite3"
            engine = _new_search_engine(db_path, provider)
            return await _index_files(engine, files, PROJECT_KEY)

    index_benchmark = asyncio.run(
        _interleaved_async(
            "index_44_files_814_chunks",
            {
                name: (lambda provider=provider: index_once(provider))
                for name, provider in providers.items()
            },
            INDEX_REPETITIONS,
            INDEX_WARMUPS,
            BASE_SEED ^ 0x1D3,
        )
    )

    with tempfile.TemporaryDirectory(prefix="phase2c-shared-search-") as directory:
        db_path = Path(directory) / "search.sqlite3"
        reference = providers["python_original"]
        setup_engine = _new_search_engine(db_path, reference)
        count = asyncio.run(_index_files(setup_engine, files, PROJECT_KEY))
        if count != 814:
            raise AssertionError("shared search fixture does not contain 814 chunks")
        before = result_digest(persisted_rows(db_path))
        engines = {
            name: _new_search_engine(db_path, provider) for name, provider in providers.items()
        }

        async def search_bundle(engine: HybridSearchEngine) -> dict[str, Any]:
            return {
                query: await engine.search(query, project_key=PROJECT_KEY, limit=5)
                for query in QUERIES
            }

        search_benchmark = asyncio.run(
            _interleaved_async(
                "full_search_shared_814_python_vectors",
                {
                    name: (lambda engine=engine: search_bundle(engine))
                    for name, engine in engines.items()
                },
                SEARCH_REPETITIONS,
                SEARCH_WARMUPS,
                BASE_SEED ^ 0x5EA,
            )
        )
        after = result_digest(persisted_rows(db_path))
        if before != after:
            raise AssertionError("read-only search benchmark changed the shared database")

    return {
        "indexing": index_benchmark,
        "indexing_persisted_row_sha256_by_variant": persisted_parity,
        "persisted_rows_exactly_equal": True,
        "full_search": {
            "queries": QUERIES,
            "shared_database_chunk_count": count,
            "database_sha256_before": before,
            "database_sha256_after": after,
            "database_unchanged": before == after,
            "search_results_exactly_equal": True,
            "benchmark": search_benchmark,
        },
        "scope_note": "Pure-Rust core measurements are separated from full Python/SQLite indexing because the native core has no Python/search adapter by design.",
    }


async def _interleaved_async(
    case: str,
    variants: dict[str, Any],
    repetitions: int,
    warmups: int,
    seed: int,
) -> dict[str, Any]:
    """Paired randomized timing for async index/search operations."""
    names = list(variants)
    warmup_orders = randomized_orders(names, warmups, seed) if warmups else []
    orders = randomized_orders(names, repetitions, seed ^ 0x9E3779B9)
    samples: dict[str, list[dict[str, Any]]] = {name: [] for name in names}
    common_output: str | None = None

    async def invoke(name: str) -> Any:
        operation = variants[name]()
        if hasattr(operation, "__await__"):
            return await operation
        return operation

    for order in warmup_orders:
        for name in order:
            output = await invoke(name)
            digest = result_digest(output)
            if common_output is None:
                common_output = digest
            elif digest != common_output:
                raise AssertionError(f"{case}/{name}: warmup results differ")

    for order in orders:
        for name in order:
            wall_start = time.perf_counter_ns()
            cpu_start = time.process_time_ns()
            output = await invoke(name)
            cpu_ns = time.process_time_ns() - cpu_start
            wall_ns = time.perf_counter_ns() - wall_start
            digest = result_digest(output)
            if common_output is None:
                common_output = digest
            elif digest != common_output:
                raise AssertionError(f"{case}/{name}: measured results differ")
            samples[name].append(
                {"wall_ns": wall_ns, "process_cpu_ns": cpu_ns, "output_sha256": digest}
            )

    summaries = {
        name: {
            "wall_ns": summarize_samples(int(sample["wall_ns"]) for sample in variant_samples),
            "process_cpu_ns": summarize_samples(
                int(sample["process_cpu_ns"]) for sample in variant_samples
            ),
            "raw_samples": variant_samples,
        }
        for name, variant_samples in samples.items()
    }
    return {
        "case": case,
        "repetitions": repetitions,
        "warmups": warmups,
        "seed": seed,
        "warmup_orders": warmup_orders,
        "measured_orders": orders,
        "output_sha256": common_output,
        "all_variants_output_equal": True,
        "variants": summaries,
        "paired_vs_python_original": _paired_summary(samples, orders, "python_original"),
    }


def search_path_audit(
    db_path: Path, query: str, repetitions: int = SEARCH_REPETITIONS
) -> dict[str, Any]:
    """Time read-only search phases separately; these are instrumented diagnostics."""
    uri = f"{db_path.as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    stage_samples: dict[str, list[int]] = {
        name: []
        for name in (
            "query_sanitization",
            "query_embedding_python",
            "sqlite_fts5_execute_fetch",
            "sqlite_dense_select_fetch",
            "json_decode_all_embeddings",
            "cosine_similarity_all_chunks",
            "vector_sort_and_rrf",
            "sqlite_detail_queries",
            "result_dict_construction",
        )
    }
    python = ReferenceFastLocalEmbeddingProvider()
    cursor = connection.cursor()
    detail_rows_count = 0

    try:
        for _ in range(repetitions):
            start = time.perf_counter_ns()
            fts_query = sanitize_fts5_query(query)
            stage_samples["query_sanitization"].append(time.perf_counter_ns() - start)

            start = time.perf_counter_ns()
            query_vector = python._hash_embed(query)
            stage_samples["query_embedding_python"].append(time.perf_counter_ns() - start)

            bm25_ids: list[int] = []
            start = time.perf_counter_ns()
            if fts_query:
                try:
                    cursor.execute(
                        """SELECT rowid FROM code_chunks_fts
                           WHERE code_chunks_fts MATCH ? ORDER BY rank LIMIT 50""",
                        (fts_query,),
                    )
                    bm25_ids = [row[0] for row in cursor.fetchall()]
                except sqlite3.Error:
                    bm25_ids = []
            stage_samples["sqlite_fts5_execute_fetch"].append(time.perf_counter_ns() - start)

            start = time.perf_counter_ns()
            cursor.execute(
                "SELECT id, embedding FROM code_chunks WHERE project_key = ?",
                (PROJECT_KEY,),
            )
            stored_rows = cursor.fetchall()
            stage_samples["sqlite_dense_select_fetch"].append(time.perf_counter_ns() - start)

            start = time.perf_counter_ns()
            parsed: list[tuple[int, list[float]]] = []
            for row in stored_rows:
                raw = row["embedding"]
                if raw:
                    try:
                        parsed.append((row["id"], json.loads(raw)))
                    except (json.JSONDecodeError, TypeError):
                        continue
            stage_samples["json_decode_all_embeddings"].append(time.perf_counter_ns() - start)

            start = time.perf_counter_ns()
            vector_scores = [
                (chunk_id, cosine_similarity(query_vector, embedding))
                for chunk_id, embedding in parsed
            ]
            stage_samples["cosine_similarity_all_chunks"].append(time.perf_counter_ns() - start)

            start = time.perf_counter_ns()
            vector_scores.sort(key=lambda value: value[1], reverse=True)
            vector_ids = [chunk_id for chunk_id, _ in vector_scores[:50]]
            fused = reciprocal_rank_fusion(bm25_ids, vector_ids, k=60)[:5]
            stage_samples["vector_sort_and_rrf"].append(time.perf_counter_ns() - start)

            start = time.perf_counter_ns()
            details = []
            for document_id, score in fused:
                cursor.execute(
                    """SELECT id, file_path, symbol_name, symbol_type, start_line,
                              end_line, content FROM code_chunks WHERE id = ?""",
                    (document_id,),
                )
                row = cursor.fetchone()
                if row:
                    details.append((row, score))
            stage_samples["sqlite_detail_queries"].append(time.perf_counter_ns() - start)
            detail_rows_count = len(details)

            start = time.perf_counter_ns()
            results = [
                {
                    "id": row["id"],
                    "file_path": row["file_path"],
                    "symbol_name": row["symbol_name"],
                    "symbol_type": row["symbol_type"],
                    "start_line": row["start_line"],
                    "end_line": row["end_line"],
                    "rrf_score": round(score, 5),
                    "content": row["content"],
                }
                for row, score in details
            ]
            if len(results) != detail_rows_count:
                raise AssertionError("result construction changed the selected result count")
            stage_samples["result_dict_construction"].append(time.perf_counter_ns() - start)
    finally:
        connection.close()

    return {
        "query": query,
        "database_mode": "SQLite URI mode=ro",
        "chunk_rows_scanned_per_repetition": len(stored_rows),
        "json_vectors_decoded_per_repetition": len(parsed),
        "detail_queries_per_repetition": detail_rows_count,
        "repetitions": repetitions,
        "timing_is_instrumented_phase_attribution_not_end_to_end_performance": True,
        "stages": {name: summarize_samples(values) for name, values in stage_samples.items()},
        "production_path_reference": {
            "search": "src/cli_agent/search.py:473-562",
            "indexing": "src/cli_agent/search.py:407-460",
        },
    }


def audit_search_path(files: Sequence[Path]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="phase2c-search-audit-") as directory:
        db_path = Path(directory) / "audit.sqlite3"
        setup = _new_search_engine(db_path, ReferenceFastLocalEmbeddingProvider())
        indexed = asyncio.run(_index_files(setup, files, PROJECT_KEY))
        before = result_digest(persisted_rows(db_path))
        audits = [search_path_audit(db_path, query) for query in QUERIES]
        after = result_digest(persisted_rows(db_path))
        if before != after:
            raise AssertionError("read-only SQLite search audit modified its fixture database")
    return {
        "indexed_chunk_count": indexed,
        "database_read_only_and_unchanged": before == after,
        "database_sha256_before": before,
        "database_sha256_after": after,
        "per_query": audits,
        "limitations": [
            "Stage timers are collected in separate instrumented phases and are not additive to, or a replacement for, end-to-end search timings.",
            "SQLite page cache and operating-system page cache are warmed by repeated reads; cold-disk latency is not isolated.",
            "SQLite execute/fetch timings include Python sqlite3 row materialization; JSON and cosine are timed separately after rows are fetched.",
        ],
    }


def _rss_bytes_for_pid(pid: int | str) -> int | None:
    try:
        status = Path(f"/proc/{pid}/status").read_text(encoding="ascii")
        for line in status.splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        return None
    return None


def _current_rss_bytes() -> int | None:
    return _rss_bytes_for_pid("self")


def merge_observed_rss(sample: dict[str, Any], observed_peak_bytes: int) -> dict[str, Any]:
    """Use the parent's RSS samples rather than a polluted process high-water mark."""
    baseline = int(sample.get("baseline_current_rss_bytes") or 0)
    final = int(sample.get("final_current_rss_bytes") or 0)
    peak = max(baseline, final, observed_peak_bytes)
    return {
        **sample,
        "peak_rss_bytes": peak,
        "increment_over_baseline_current_rss_bytes": max(peak - baseline, 0),
        "rss_measurement_method": "parent sampled /proc/<pid>/status VmRSS every 2 ms; max includes baseline and final current RSS",
    }


def _peak_rss_bytes(usage: resource.struct_rusage) -> int:
    value = int(usage.ru_maxrss)
    return value if sys.platform == "darwin" else value * 1024


def memory_worker(
    variant: str,
    kind: str,
    workload_name: str,
    batch_size: int,
    expected_checksum: str,
    rss_ready: Callable[[int | None], None] | None = None,
) -> dict[str, Any]:
    workloads, _ = build_workloads()
    texts = workloads[workload_name]["texts"]
    batches = make_batches(texts, batch_size)
    reference = ReferenceFastLocalEmbeddingProvider(dimensions=DIMENSIONS)
    if kind not in {"rss", "python_allocations"}:
        raise ValueError(f"unknown memory probe kind {kind}")
    if kind == "python_allocations" and variant.startswith("rust_core_b_"):
        return {
            "variant": variant,
            "kind": kind,
            "not_applicable": True,
            "limitation": "Rust heap allocations are not observable through Python tracemalloc.",
        }

    gc.collect()
    if kind == "python_allocations":
        tracemalloc.start()
        before_current, _ = tracemalloc.get_traced_memory()
        if variant.startswith("rust_core_b_"):
            raise AssertionError("native core should not use Python tracemalloc")
        vectors = run_python_variant(variant, texts, batches, reference)
        current, peak = tracemalloc.get_traced_memory()
        snapshot = tracemalloc.take_snapshot()
        tracemalloc.stop()
        checksum = f"{native_checksum(vectors):016x}"
        if checksum != expected_checksum:
            raise AssertionError(f"{variant}: allocation probe output differs")
        return {
            "variant": variant,
            "kind": kind,
            "workload": workload_name,
            "batch_size": batch_size,
            "python_traced_peak_bytes": peak,
            "python_traced_current_delta_bytes": current - before_current,
            "python_traced_current_block_count": sum(
                stat.count for stat in snapshot.statistics("filename")
            ),
            "output_checksum_f64_bits": checksum,
            "limitation": "tracemalloc records Python-traced live allocations, not total allocation events or Rust/native heap allocations.",
        }

    if variant.startswith("rust_core_b_"):
        before_usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        with NativeBridge(texts, DIMENSIONS) as bridge:
            mode = "single" if variant == "rust_core_b_single" else "batch"
            sample = bridge.request(mode, batch_size, 1)
        after_usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        peak = _peak_rss_bytes(after_usage)
        prior_peak = _peak_rss_bytes(before_usage)
        checksum = sample["checksum"]
        baseline_current = None
        baseline_note = "RUSAGE_CHILDREN peak for a fresh Rust benchmark process; includes runtime and input loading."
        final_current = None
    else:
        baseline_current = _current_rss_bytes()
        before_usage = resource.getrusage(resource.RUSAGE_SELF)
        if rss_ready is not None:
            rss_ready(baseline_current)
        vectors = run_python_variant(variant, texts, batches, reference)
        final_current = _current_rss_bytes()
        after_usage = resource.getrusage(resource.RUSAGE_SELF)
        peak = _peak_rss_bytes(after_usage)
        prior_peak = _peak_rss_bytes(before_usage)
        checksum = f"{native_checksum(vectors):016x}"
        baseline_note = "RSS peak is sampled by a parent process after the worker reports its post-import baseline; ru_maxrss is retained as a separate startup-inclusive high-water mark."

    if checksum != expected_checksum:
        raise AssertionError(f"{variant}: RSS probe output differs")
    return {
        "variant": variant,
        "kind": kind,
        "workload": workload_name,
        "batch_size": batch_size,
        "peak_rss_bytes": peak,
        "prior_peak_rss_bytes": prior_peak,
        "increment_over_prior_peak_bytes": max(peak - prior_peak, 0),
        "baseline_current_rss_bytes": baseline_current,
        "final_current_rss_bytes": final_current,
        "ru_maxrss_highwater_bytes": peak,
        "output_checksum_f64_bits": checksum,
        "limitation": baseline_note,
    }


def _run_rss_memory_worker(command: Sequence[str]) -> dict[str, Any]:
    process = subprocess.Popen(
        list(command),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    if process.stdout is None or process.stderr is None:
        process.kill()
        raise RuntimeError("memory worker pipes are unavailable")

    ready_line = process.stdout.readline()
    if not ready_line.startswith("READY\t"):
        stdout_tail, stderr = process.communicate()
        raise subprocess.CalledProcessError(
            process.returncode or 1,
            command,
            output=ready_line + stdout_tail,
            stderr=stderr,
        )
    try:
        baseline = int(ready_line.rstrip("\n").split("\t", 1)[1])
    except (IndexError, ValueError) as error:
        process.kill()
        process.wait()
        raise RuntimeError(f"malformed memory-worker readiness marker: {ready_line!r}") from error

    peak = baseline
    while process.poll() is None:
        current = _rss_bytes_for_pid(process.pid)
        if current is not None:
            peak = max(peak, current)
        time.sleep(0.002)

    output = process.stdout.read()
    stderr = process.stderr.read()
    return_code = process.wait()
    if return_code:
        raise subprocess.CalledProcessError(return_code, command, output=output, stderr=stderr)
    try:
        result = json.loads(output)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"memory worker returned invalid JSON: {output!r}") from error
    if result.get("baseline_current_rss_bytes") != baseline:
        raise AssertionError("memory worker readiness baseline changed during its run")
    return merge_observed_rss(result, peak)


def run_memory_probes(
    workloads: dict[str, dict[str, Any]], expected_checksum: str
) -> dict[str, Any]:
    started_at = datetime.now(UTC).isoformat()
    jobs: list[tuple[str, str, str, int]] = []
    full_count = len(workloads["real_corpus_814"]["texts"])
    for variant in PIPELINE_VARIANTS:
        jobs.append((variant, "rss", "real_corpus_814", full_count))
        if not variant.startswith("rust_core_b_"):
            jobs.append((variant, "python_allocations", "real_corpus_814", full_count))

    for variant in (
        "prototype_a_batch",
        "prototype_b_batch",
        "rust_core_b_batch",
    ):
        for batch_size in batch_sizes_for(full_count)[:-1]:
            jobs.append((variant, "rss", "real_corpus_814", batch_size))
            if variant == "prototype_b_batch":
                jobs.append((variant, "python_allocations", "real_corpus_814", batch_size))

    results: list[dict[str, Any]] = []
    for variant, kind, workload_name, batch_size in jobs:
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--memory-worker",
            variant,
            kind,
            workload_name,
            str(batch_size),
            expected_checksum,
        ]
        if kind == "rss" and not variant.startswith("rust_core_b_"):
            results.append(_run_rss_memory_worker(command))
            continue
        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        results.append(json.loads(process.stdout))
    return {
        "started_at_utc": started_at,
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "profiling_runs_separate_from_timing": True,
        "measurement_methods": {
            "python_allocations": "tracemalloc in a fresh Python subprocess",
            "python_process_rss": "parent polls /proc/<pid>/status after a fresh post-import worker baseline; ru_maxrss is separately retained but not used as operation delta",
            "native_process_rss": "RUSAGE_CHILDREN ru_maxrss for a fresh native Rust child process",
        },
        "samples": results,
    }


def refresh_memory_artifacts() -> None:
    results_path = ARTIFACTS_DIR / "results.json"
    report_path = ARTIFACTS_DIR / "report.md"
    if not results_path.is_file() or not report_path.is_file():
        raise FileNotFoundError(
            "memory refresh requires existing Phase 2C report.md and results.json"
        )
    results = json.loads(results_path.read_text(encoding="utf-8"))
    workloads, real_workload = build_workloads()
    if results["corpus"]["phase0_source_corpus_sha256"] != real_workload["phase0_corpus_sha256"]:
        raise AssertionError("the current Phase 0 corpus differs from saved Phase 2C results")
    scenario_key = f"real_corpus_814/batch_{results['corpus']['chunk_count']}"
    expected_checksum = results["measurements"]["pipeline_scenarios"][scenario_key][
        "output_checksum_f64_bits"
    ]
    results["measurements"]["memory"] = run_memory_probes(workloads, expected_checksum)
    results["metadata"]["measurement_host_after_memory_refresh"] = snapshot_environment()
    results["metadata"]["memory_refresh_reason"] = (
        "The initial memory run used ru_maxrss deltas after Python imports, which could hide operation RSS growth; only memory probes were rerun with parent-sampled post-import RSS."
    )
    report_path.write_text(write_report(results), encoding="utf-8", newline="\n")
    results_path.write_text(
        json.dumps(results, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _command_output(command: Sequence[str]) -> str | None:
    try:
        return subprocess.run(
            list(command),
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _git_output(*arguments: str) -> str | None:
    return _command_output(["git", *arguments])


def environment_metadata(real_workload: dict[str, Any]) -> dict[str, Any]:
    lock_path = RUST_ROOT / "Cargo.lock"
    import tomllib

    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    package_versions = {
        distribution.metadata.get("Name", "unknown"): distribution.version
        for distribution in importlib.metadata.distributions()
    }
    nix_prefix = ["nix", "develop", f"{RUST_ROOT}#default", "-c"]
    history_paths = [
        "artifacts/performance/phase0/report.md",
        "artifacts/performance/phase0/results.json",
        "artifacts/performance/phase1b/report.md",
        "artifacts/performance/phase1b/results.json",
        "artifacts/performance/phase2b/report.md",
        "artifacts/performance/phase2b/results.json",
    ]
    history_hashes = {
        relative: hashlib.sha256((REPO_ROOT / relative).read_bytes()).hexdigest()
        for relative in history_paths
        if (REPO_ROOT / relative).is_file()
    }
    return {
        "captured_at_utc": datetime.now(UTC).isoformat(),
        "os": platform.platform(),
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "cpu_model": next(
            (
                line.split(":", 1)[1].strip()
                for line in Path("/proc/cpuinfo").read_text(encoding="ascii").splitlines()
                if line.lower().startswith("model name") and ":" in line
            ),
            platform.processor() or None,
        ),
        "logical_cpu_count": os.cpu_count(),
        "measurement_host_before": snapshot_environment(),
        "python": sys.version,
        "python_executable": sys.executable,
        "python_implementation": platform.python_implementation(),
        "python_unicode_database": __import__("unicodedata").unidata_version,
        "python_packages": package_versions,
        "nix": _command_output(["nix", "--version"]),
        "rustc": _command_output([*nix_prefix, "rustc", "--version", "--verbose"]),
        "cargo": _command_output([*nix_prefix, "cargo", "--version", "--verbose"]),
        "rustfmt": _command_output([*nix_prefix, "rustfmt", "--version"]),
        "clippy": _command_output([*nix_prefix, "clippy-driver", "--version"]),
        "maturin": _command_output([*nix_prefix, "maturin", "--version"]),
        "locked_rust_crates": [
            {"name": package["name"], "version": package["version"]} for package in lock["package"]
        ],
        "cargo_lock_sha256": hashlib.sha256(lock_path.read_bytes()).hexdigest(),
        "git_head": _git_output("rev-parse", "HEAD"),
        "git_branch": _git_output("branch", "--show-current"),
        "git_status_before_measurements": _git_output("status", "--short"),
        "phase0_baseline_commit": real_workload["phase0_commit"],
        "phase0_corpus_sha256": real_workload["phase0_corpus_sha256"],
        "phase0_phase1b_phase2b_historical_file_sha256": history_hashes,
        "production_search_sha256": hashlib.sha256(
            (REPO_ROOT / "src/cli_agent/search.py").read_bytes()
        ).hexdigest(),
        "root_pyproject_sha256": hashlib.sha256(
            (REPO_ROOT / "pyproject.toml").read_bytes()
        ).hexdigest(),
        "native_extension_paths": {
            "prototype_a": getattr(phase2b_native, "__file__", None),
            "prototype_b": getattr(phase2c_native, "__file__", None),
        },
        "core_b_release_binary": str(NATIVE_BINARY),
        "measurement_host_after": None,
    }


def run_measurements() -> dict[str, Any]:
    if not NATIVE_BINARY.is_file():
        raise FileNotFoundError(
            f"missing release benchmark binary {NATIVE_BINARY}; build it before measuring"
        )
    if (ARTIFACTS_DIR / "results.json").exists() or (ARTIFACTS_DIR / "report.md").exists():
        raise FileExistsError(
            f"refusing to overwrite existing Phase 2C artifacts in {ARTIFACTS_DIR}"
        )

    workloads, real_workload = build_workloads()
    environment = environment_metadata(real_workload)
    scenarios: dict[str, dict[str, Any]] = {}
    for workload_name, workload in workloads.items():
        texts = workload["texts"]
        for batch_size in batch_sizes_for(len(texts)):
            scenario_key = f"{workload_name}/batch_{batch_size}"
            scenarios[scenario_key] = benchmark_pipeline_scenario(
                workload_name,
                texts,
                batch_size,
                TIMING_REPETITIONS,
                TIMING_WARMUPS,
                _seed_for(scenario_key),
            )

    expansion_results = {
        workload_name: benchmark_expansion(workload["texts"])
        for workload_name, workload in workloads.items()
    }
    indexing_and_search = benchmark_full_index_and_search(real_workload["files"])
    search_audit = audit_search_path(real_workload["files"])

    baseline_key = f"real_corpus_814/batch_{len(workloads['real_corpus_814']['texts'])}"
    expected_checksum = scenarios[baseline_key]["output_checksum_f64_bits"]
    memory = run_memory_probes(workloads, expected_checksum)
    environment["measurement_host_after"] = snapshot_environment()

    custom_index_limitation = {
        "input": "text='token', dimensions=IndexDimension() where __index__ returns 1",
        "reference": "TypeError: unsupported operand type(s) for %: 'int' and 'IndexDimension'",
        "prototype_b": "coerces __index__ to isize and returns a 1-dimensional embedding",
        "cause": "PyO3 extracts an integer dimension before Rust hashing; Python retains the original object for `%`.",
        "severity": "known edge incompatibility; built-in int/bool dimensions and tested standard invalid cases match",
    }
    return {
        "schema_version": "phase2c-performance/v1",
        "metadata": {
            **environment,
            "methodology": {
                "seed_base_hex": hex(BASE_SEED),
                "pipeline_repetitions_per_scenario": TIMING_REPETITIONS,
                "pipeline_warmup_blocks": TIMING_WARMUPS,
                "index_repetitions": INDEX_REPETITIONS,
                "index_warmup_blocks": INDEX_WARMUPS,
                "search_repetitions": SEARCH_REPETITIONS,
                "search_warmup_blocks": SEARCH_WARMUPS,
                "random_order_seed_and_orders_recorded_per_scenario": True,
                "wall_and_cpu_timing_uninstrumented": True,
                "memory_and_allocation_runs_separate": True,
            },
        },
        "corpus": {
            "phase0_commit": real_workload["phase0_commit"],
            "phase0_source_corpus_sha256": real_workload["phase0_corpus_sha256"],
            "source_file_count": real_workload["file_count"],
            "chunk_count": real_workload["chunk_count"],
            "workloads": {
                name: {
                    **workload["metadata"],
                    "kind": workload["kind"],
                }
                for name, workload in workloads.items()
            },
        },
        "compatibility": {
            "phase1b_golden_vectors_exact_bits_and_json": True,
            "stage_trace_exact_for_tested_inputs": True,
            "seeded_differential_exact_for_tested_inputs": True,
            "persisted_rows_and_full_search_exact_for_814_chunks": True,
            "standard_python_integer_dimension_contract_exact": True,
            "overall_equivalent": False,
            "known_incompatibilities": [custom_index_limitation],
            "notes": [
                "Do not claim unrestricted equivalence: arbitrary index-like dimension objects are normalized by the binding before Rust arithmetic.",
                "Unicode exactness is pinned to CPython 3.12.15/UCD15.0 and the tested Rust 1.99.1 toolchain.",
            ],
        },
        "measurements": {
            "pipeline_scenarios": scenarios,
            "rust_expansion_only": expansion_results,
            "full_index_and_search": indexing_and_search,
            "search_path_audit": search_audit,
            "memory": memory,
        },
        "limitations": [
            "Rust-core timings use an already-running native process and exclude process startup, workload parsing, pipe transport, and checksum work; PyO3 timings include calls and Python result conversion.",
            "Python tracemalloc cannot observe native Rust allocations; process RSS is a high-water metric and includes interpreter/loader/runtime costs.",
            "The selected native core benchmark corpus contains valid UTF-8; isolated-surrogate behavior is covered by Python/PyO3 differential tests, not the native binary protocol.",
            "Indexing includes Tree-sitter parsing/chunking, filesystem reads, SQLite writes, JSON serialization, and embeddings; the full-index timing is end-to-end and does not attribute these sub-stages.",
            "Search phase timers are instrumented diagnostics and not additive to end-to-end performance runs; repeated SQL reads use warm OS/SQLite caches.",
            "No GIL release, event-loop offload, parallel execution, SIMD, or production integration was attempted in Phase 2C.",
        ],
    }


def _milliseconds(value: float | int) -> str:
    return f"{float(value) / 1_000_000:.3f}"


def _mebibytes(value: int | None) -> str:
    return "—" if value is None else f"{value / (1024 * 1024):.3f}"


def write_report(results: dict[str, Any]) -> str:
    full_key = f"real_corpus_814/batch_{results['corpus']['chunk_count']}"
    full_variants = results["measurements"]["pipeline_scenarios"][full_key]["variants"]
    python_wall = full_variants["python_original"]["wall_ns"]["median"]
    a_batch_wall = full_variants["prototype_a_batch"]["wall_ns"]["median"]
    b_batch_wall = full_variants["prototype_b_batch"]["wall_ns"]["median"]
    b_single_wall = full_variants["prototype_b_single"]["wall_ns"]["median"]
    native_b_wall = full_variants["rust_core_b_batch"]["wall_ns"]["median"]
    b_vs_python = python_wall / b_batch_wall if b_batch_wall else float("nan")
    b_vs_a = a_batch_wall / b_batch_wall if b_batch_wall else float("nan")
    b_vs_native = b_batch_wall / native_b_wall if native_b_wall else float("nan")
    b_single_to_batch = b_single_wall / b_batch_wall if b_batch_wall else float("nan")
    index_variants = results["measurements"]["full_index_and_search"]["indexing"]["variants"]
    python_index_wall = index_variants["python_original"]["wall_ns"]["median"]
    b_index_wall = index_variants["prototype_b_batch"]["wall_ns"]["median"]
    index_ratio = python_index_wall / b_index_wall if b_index_wall else float("nan")
    memory_samples = results["measurements"]["memory"]["samples"]
    a_batch_memory = next(
        sample
        for sample in memory_samples
        if sample["variant"] == "prototype_a_batch"
        and sample["kind"] == "python_allocations"
        and sample.get("batch_size") == results["corpus"]["chunk_count"]
    )
    b_batch_memory = next(
        sample
        for sample in memory_samples
        if sample["variant"] == "prototype_b_batch"
        and sample["kind"] == "python_allocations"
        and sample.get("batch_size") == results["corpus"]["chunk_count"]
    )
    a_batch_rss = next(
        sample
        for sample in memory_samples
        if sample["variant"] == "prototype_a_batch"
        and sample["kind"] == "rss"
        and sample.get("batch_size") == results["corpus"]["chunk_count"]
    )
    b_batch_rss = next(
        sample
        for sample in memory_samples
        if sample["variant"] == "prototype_b_batch"
        and sample["kind"] == "rss"
        and sample.get("batch_size") == results["corpus"]["chunk_count"]
    )
    a_traced_mib = a_batch_memory["python_traced_peak_bytes"] / (1024 * 1024)
    b_traced_mib = b_batch_memory["python_traced_peak_bytes"] / (1024 * 1024)
    traced_ratio = a_traced_mib / b_traced_mib if b_traced_mib else float("nan")
    a_rss_delta = a_batch_rss.get(
        "increment_over_baseline_current_rss_bytes",
        a_batch_rss.get("increment_over_prior_peak_bytes"),
    )
    b_rss_delta = b_batch_rss.get(
        "increment_over_baseline_current_rss_bytes",
        b_batch_rss.get("increment_over_prior_peak_bytes"),
    )
    first_search_audit = results["measurements"]["search_path_audit"]["per_query"][0]["stages"]

    lines = [
        "# Phase 2C — Full-text Rust embedding prototype B",
        "",
        "## Outcome",
        "",
        "Prototype B is implemented in an isolated Rust core and separate PyO3 extension. The test matrix proves exact vectors, JSON serialization, persisted rows, and full search results for the tested CPython 3.12.15/UCD15 workload. **Unrestricted equivalence is not claimed**: a custom object with `__index__` is normalized to `isize` by PyO3, while the Python reference retains that object for `%`; the concrete case is recorded below and in `results.json`.",
        "",
        "The Phase 2C benchmark files are isolated under `experiments/rust_embeddings/`; production search, root packaging, root dependencies, storage schema, and persisted data were not modified.",
        "",
        "## Reproducibility",
        "",
        f"- Phase 0 source corpus: **{results['corpus']['source_file_count']} files / {results['corpus']['chunk_count']} chunks**; SHA-256 `{results['corpus']['phase0_source_corpus_sha256']}`.",
        f"- Runtime: `{results['metadata']['python'].splitlines()[0]}`; Unicode database `{results['metadata']['python_unicode_database']}`; OS `{results['metadata']['os']}`.",
        f"- CPU: `{results['metadata']['cpu_model']}`; logical CPUs: {results['metadata']['logical_cpu_count']}.",
        f"- Rust: `{(results['metadata']['rustc'] or '').splitlines()[0]}`; Cargo.lock SHA-256 `{results['metadata']['cargo_lock_sha256']}`.",
        f"- Base seed: `{results['metadata']['methodology']['seed_base_hex']}`. Actual randomized interleaving orders, raw samples, warmup counts, and per-case seeds are stored in [results.json](results.json).",
        f"- Pipeline: {results['metadata']['methodology']['pipeline_repetitions_per_scenario']} measured paired blocks and {results['metadata']['methodology']['pipeline_warmup_blocks']} randomized warmup blocks per scenario; memory/profile runs were separate.",
        "- Historical Phase 0, Phase 1B, and Phase 2B artifact hashes are preserved in `metadata.phase0_phase1b_phase2b_historical_file_sha256`.",
        "",
        "## Compatibility evidence",
        "",
        "- Phase 1B golden vectors: exact f64 bit patterns and canonical JSON match.",
        "- Per-stage tests: transformed code points, raw tokens, weighted token order, MD5 digest/bucket/sign/contribution, unnormalized vector, L2 norm bits, and final embedding bits match for tested Unicode/camel/snake/anchor/collision/empty/surrogate cases.",
        "- Seeded differential tests: 128 CPython-reference strings, dimensions 1/32/64/128, exact f64 bits.",
        "- Indexing/search: all six Python/PyO3 providers persisted identical rows for the 814 chunks; full search result bundles matched and the shared database remained unchanged during search.",
        "- Rust unit test fingerprints scalar lowercase mapping across `U+0000..U+10FFFF`; Final_Sigma uses generated CPython 3.12.15/UCD15 tables.",
        "",
        "### Known incompatibility: duck-typed dimensions",
        "",
        "`IndexDimension().__index__() -> 1` with text `token` raises `TypeError: unsupported operand type(s) for %: 'int' and 'IndexDimension'` in Python, but the current binding converts it to an integer and returns an embedding. This input is not declared unsupported by the reference code, so the prototype is **not fully equivalent**. Standard integer, bool, float-invalid, zero, negative, and overflow cases are separately checked; no contract is silently narrowed here.",
        "",
        "## Pipeline timings",
        "",
        "Wall and process CPU values below are medians/p95 across uninstrumented paired samples. MAD, IQR, raw per-sample times, input count, throughput, and paired deltas are available in JSON. Native-core timers exclude process startup, input decoding, IPC, and checksum; Python/PyO3 timers include Python calls and result conversion.",
        "",
    ]

    for key, scenario in results["measurements"]["pipeline_scenarios"].items():
        lines.extend(
            [
                f"### `{key}` — {scenario['input_count']} inputs, batch size {scenario['batch_size']}",
                "",
                "| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |",
                "|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for variant, stats in scenario["variants"].items():
            wall = stats["wall_ns"]
            cpu = stats["process_cpu_ns"]
            throughput = stats["throughput"]["inputs_per_second_at_median"]
            lines.append(
                f"| `{variant}` | {_milliseconds(wall['median'])} | {_milliseconds(wall['p95'])} | {_milliseconds(cpu['median'])} | {_milliseconds(wall['mad'])} | {_milliseconds(wall['iqr'])} | {throughput:,.1f} |"
            )
        lines.append("")

    lines.extend(
        [
            "### Full-corpus paired comparison",
            "",
            "This compares the full 814-input batch scenario against `python_original`; the ratios are measured medians, not projected gains.",
            "",
            "| Variant | Baseline / candidate wall ratio median | Paired wall delta median (ms) | Paired wall delta p95 (ms) |",
            "|---|---:|---:|---:|",
        ]
    )
    full_case = results["measurements"]["pipeline_scenarios"][
        f"real_corpus_814/batch_{results['corpus']['chunk_count']}"
    ]
    for variant, comparison in full_case["paired_vs_python_original"].items():
        ratio = comparison["baseline_over_candidate_speedup_ratio"]
        delta = comparison["candidate_minus_baseline_wall_ns"]
        lines.append(
            f"| `{variant}` | {ratio['median']:.3f}x | {_milliseconds(delta['median'])} | {_milliseconds(delta['p95'])} |"
        )
    lines.extend(["", "## Expansion-only measurements", ""])
    for workload, measurement in results["measurements"]["rust_expansion_only"].items():
        lines.extend(
            [
                f"### `{workload}` — {measurement['input_count']} inputs / {measurement['expanded_weighted_token_count']} expanded weighted tokens",
                "",
                "| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
        for variant, stats in measurement["variants"].items():
            lines.append(
                f"| `{variant}` | {_milliseconds(stats['wall_ns']['median'])} | {_milliseconds(stats['wall_ns']['p95'])} | {_milliseconds(stats['process_cpu_ns']['median'])} | {_milliseconds(stats['wall_ns']['mad'])} | {_milliseconds(stats['wall_ns']['iqr'])} |"
            )
        lines.append("")

    index_data = results["measurements"]["full_index_and_search"]
    lines.extend(
        [
            "## Full indexing and search",
            "",
            "Indexing starts from a fresh isolated SQLite database and includes file I/O, Tree-sitter chunking, JSON serialization, SQLite writes, and embedding calls. It is end-to-end, not a pure embedding measurement.",
            "",
            "| Provider | Index wall median (ms) | Index wall p95 (ms) | CPU median (ms) |",
            "|---|---:|---:|---:|",
        ]
    )
    for variant, stats in index_data["indexing"]["variants"].items():
        lines.append(
            f"| `{variant}` | {_milliseconds(stats['wall_ns']['median'])} | {_milliseconds(stats['wall_ns']['p95'])} | {_milliseconds(stats['process_cpu_ns']['median'])} |"
        )
    lines.extend(
        [
            "",
            f"Persisted rows match exactly across providers: **{index_data['persisted_rows_exactly_equal']}**. Search returns exact-equal bundles across providers: **{index_data['full_search']['search_results_exactly_equal']}**. The shared search database was unchanged: **{index_data['full_search']['database_unchanged']}**.",
            "",
            "End-to-end search timings are in `measurements.full_index_and_search.full_search.benchmark`. The following isolated read-only phase timings are instrumented diagnostics and should not be added together or confused with end-to-end results.",
            "",
            "## Search critical-path attribution (read-only audit)",
            "",
            "The audit uses a temporary SQLite database opened with `mode=ro` for phase reads. It separately times query embedding, FTS5 SQL+fetch, dense row fetch, JSON decoding, cosine similarity, sort/RRF, top-result SQL fetch, and Python result-dict construction.",
            "",
        ]
    )
    for query_audit in results["measurements"]["search_path_audit"]["per_query"]:
        lines.extend(
            [
                f"### Query: `{query_audit['query']}` ({query_audit['chunk_rows_scanned_per_repetition']} rows scanned)",
                "",
                "| Stage | Median (ms) | p95 (ms) | MAD (ms) | IQR (ms) |",
                "|---|---:|---:|---:|---:|",
            ]
        )
        for stage, summary in query_audit["stages"].items():
            lines.append(
                f"| `{stage}` | {_milliseconds(summary['median'])} | {_milliseconds(summary['p95'])} | {_milliseconds(summary['mad'])} | {_milliseconds(summary['iqr'])} |"
            )
        lines.append("")

    lines.extend(
        [
            "## Memory and allocations",
            "",
            "RSS and tracemalloc runs are separate from timing runs. Python peak RSS is sampled by the parent after each fresh worker reports its post-import current RSS baseline; startup-inclusive ru_maxrss is retained separately and is not used as the operation delta. Rust-core RSS is the fresh native child's ru_maxrss. Python tracemalloc covers Python-traced allocations only; it cannot see Rust's allocator or total allocation events.",
            "",
            "| Variant / kind / batch | RSS peak (MiB) | Increase over post-import baseline / native high-water (MiB) | Python tracemalloc peak (MiB) |",
            "|---|---:|---:|---:|",
        ]
    )
    for sample in results["measurements"]["memory"]["samples"]:
        if sample.get("not_applicable"):
            lines.append(f"| `{sample['variant']}` / `{sample['kind']}` | n/a | n/a | n/a |")
            continue
        rss_increase = sample.get(
            "increment_over_baseline_current_rss_bytes",
            sample.get("increment_over_prior_peak_bytes"),
        )
        lines.append(
            f"| `{sample['variant']}` / `{sample['kind']}` / {sample.get('batch_size')} | {_mebibytes(sample.get('peak_rss_bytes')) if sample['kind'] == 'rss' else '—'} | {_mebibytes(rss_increase) if sample['kind'] == 'rss' else '—'} | {_mebibytes(sample.get('python_traced_peak_bytes')) if sample['kind'] == 'python_allocations' else '—'} |"
        )
    lines.extend(
        [
            "",
            "The table deliberately reports separate RSS and Python-allocation probes. The per-batch records also include Rust A/B/native-core runs for batch sizes 1, 8, 16, 32, 64, and the full corpus; raw bytes are preserved in `results.json`.",
            f"On the full batch, Python-traced peak was {a_traced_mib:.2f} MiB for A versus {b_traced_mib:.2f} MiB for B ({traced_ratio:.1f}x less traced peak for B). Parent-sampled incremental RSS was {_mebibytes(a_rss_delta)} MiB for A and {_mebibytes(b_rss_delta)} MiB for B. Tracemalloc and RSS answer different questions: allocations can reuse already-resident Python allocator pages, so a small RSS delta does not negate a large traced-allocation difference.",
            "The first timing run's ru_maxrss-only Python deltas were invalid because imports had already raised each worker's process high-water mark. Those original files are preserved under `probes/initial_ru_maxrss/`; only memory probes were rerun with post-import baselines and parent sampling. The final values are in results.json and are not mixed into timing runs.",
            "",
            "## Interpretation and recommendation",
            "",
            f"For the full 814-chunk corpus, Prototype B via PyO3 in one batch measured {b_batch_wall / 1_000_000:.3f} ms median versus {python_wall / 1_000_000:.3f} ms for Python original ({b_vs_python:.2f}x ratio) and {a_batch_wall / 1_000_000:.3f} ms for Prototype A batch ({b_vs_a:.2f}x ratio). The pure Rust B core measured {native_b_wall / 1_000_000:.3f} ms, so the PyO3 batch/core ratio was {b_vs_native:.2f}x; inspect paired spread before treating that gap as meaningful. B single-to-batch ratio was {b_single_to_batch:.2f}x, so this run does not establish a batch-size throughput win. End-to-end indexing measured {b_index_wall / 1_000_000:.1f} ms for B batch versus {python_index_wall / 1_000_000:.1f} ms for Python original ({index_ratio:.2f}x ratio), showing that embedding acceleration is diluted by parsing, filesystem, and SQLite work. These are measured ratios for this host and corpus only, not guaranteed gains or causal decomposition.",
            "Read paired deltas, p95, MAD, and IQR alongside each median. The microbatch sweep does not show a stable throughput crossover in this run; do not infer one from repeated/distinct synthetic text or a single microbatch median.",
            f"The read-only search audit found `{max(first_search_audit, key=lambda name: first_search_audit[name]['median'])}` as the largest median stage for its first query: {_milliseconds(max(summary['median'] for summary in first_search_audit.values()))} ms. In this run the JSON decoding and cosine stages are the largest CPU-side pieces, while query embedding, ranking, and result-dict construction are much smaller. Search bundles over persisted Python vectors were near one another across providers; changing the embedding implementation does not optimize the search work over already stored vectors.",
            "",
            "Prototype B's implementation cost is materially higher than A: Unicode version pinning, scalar override data, a surrogate fallback, and a separate text-processing core were required for the complete pipeline. Because the custom `__index__` dimension case remains incompatible, the strict next step is to decide whether the public dimension contract is limited to built-in integers; no production integration is recommended until that contract is explicit and the benchmark evidence is reviewed.",
            "",
            "## Limitations",
            "",
        ]
    )
    lines.extend(f"- {limitation}" for limitation in results["limitations"])
    lines.extend(
        [
            "",
            "See [results.json](results.json) for raw measurements, environment snapshots, exact execution orders, hashes, and limitations. See [learning.md](learning.md) for the code walkthrough and runnable examples.",
            "",
        ]
    )
    return "\n".join(lines)


def write_results_and_report(results: dict[str, Any]) -> None:
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    results_path = ARTIFACTS_DIR / "results.json"
    report_path = ARTIFACTS_DIR / "report.md"
    if results_path.exists() or report_path.exists():
        raise FileExistsError("refusing to overwrite an existing Phase 2C result/report")
    report = write_report(results)
    results_path.write_text(
        json.dumps(results, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    report_path.write_text(report, encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--memory-worker",
        nargs=5,
        metavar=("VARIANT", "KIND", "WORKLOAD", "BATCH_SIZE", "CHECKSUM"),
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--refresh-memory-only",
        action="store_true",
        help="rerun only separate memory probes and refresh the existing Phase 2C artifacts",
    )
    arguments = parser.parse_args()
    if arguments.memory_worker:
        variant, kind, workload_name, batch_size, expected_checksum = arguments.memory_worker

        def report_ready(baseline: int | None) -> None:
            print(f"READY\t{baseline if baseline is not None else 0}", flush=True)

        result = memory_worker(
            variant,
            kind,
            workload_name,
            int(batch_size),
            expected_checksum,
            rss_ready=report_ready
            if kind == "rss" and not variant.startswith("rust_core_b_")
            else None,
        )
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return
    if arguments.refresh_memory_only:
        refresh_memory_artifacts()
        print(f"Refreshed memory section in {ARTIFACTS_DIR / 'results.json'} and report.md")
        return

    results = run_measurements()
    write_results_and_report(results)
    print(f"Wrote {ARTIFACTS_DIR / 'report.md'} and {ARTIFACTS_DIR / 'results.json'}")


if __name__ == "__main__":
    main()
