#!/usr/bin/env python3
"""Measure the isolated Phase 2B Rust/Python embedding prototype."""

from __future__ import annotations

import argparse
import asyncio
import gc
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import resource
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
RUST_ROOT = HERE.parent
REPO_ROOT = RUST_ROOT.parents[1]
OUTPUT_DIR = REPO_ROOT / "artifacts" / "performance" / "phase2b"
RESULTS_PATH = OUTPUT_DIR / "results.json"
REPORT_PATH = OUTPUT_DIR / "report.md"
MEMORY_REPETITIONS = 3
TIMING_REPETITIONS = 30
TIMING_WARMUPS = 3
INDEX_REPETITIONS = 7
INDEX_WARMUPS = 1
SEARCH_REPETITIONS = 15
SEARCH_WARMUPS = 2
EVENT_LOOP_REPETITIONS = 9
EVENT_LOOP_WARMUPS = 1
DIMENSIONS = 64
PROJECT_KEY = "phase2b-rust-isolated"
SEEDS = {
    "pipeline": 0x2B20_2601,
    "expansion": 0x2B20_2602,
    "kernel": 0x2B20_2603,
    "index": 0x2B20_2604,
    "search": 0x2B20_2605,
    "event_loop": 0x2B20_2606,
}
QUERIES = [
    "authentication token",
    "SQLite database query",
    "async coroutine task",
    "pytest assertion regression",
]
VARIANT_NAMES = (
    "python_original",
    "python_hash_cache",
    "pyo3_single",
    "pyo3_batch",
)

sys.path.insert(0, str(REPO_ROOT / "scripts" / "performance"))
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(RUST_ROOT))

import phase2b_native  # noqa: E402
from bench.phase2b_methodology import (  # noqa: E402
    benchmark_interleaved,
    randomized_orders,
    snapshot_environment,
    summarize_samples,
)
from phase1b_hash_embed import (  # noqa: E402
    ReferenceFastLocalEmbeddingProvider,
    load_real_workload,
    variant_hash_cache,
)

from cli_agent.search import FastLocalEmbeddingProvider, HybridSearchEngine  # noqa: E402
from cli_agent.storage.sqlite import SQLiteEngine  # noqa: E402


class HashCacheProvider(ReferenceFastLocalEmbeddingProvider):
    """Expose the unchanged Phase 1B hash-cache variant to this runner."""

    def _hash_embed(self, text: str) -> list[float]:
        return variant_hash_cache(text, self.dimensions)


class RustSingleProvider(FastLocalEmbeddingProvider):
    """Python token expansion plus one PyO3 call for each text."""

    async def embed_query(self, text: str) -> list[float]:
        return phase2b_native.embed_expanded(self._expand_tokens(text), self.dimensions)

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [
            phase2b_native.embed_expanded(self._expand_tokens(text), self.dimensions)
            for text in texts
        ]


class RustBatchProvider(FastLocalEmbeddingProvider):
    """Python token expansion plus one PyO3 call for a list of texts."""

    async def embed_query(self, text: str) -> list[float]:
        return phase2b_native.embed_expanded_batch([self._expand_tokens(text)], self.dimensions)[0]

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        expanded = [self._expand_tokens(text) for text in texts]
        return phase2b_native.embed_expanded_batch(expanded, self.dimensions)


class PrecomputedQueryProvider(ReferenceFastLocalEmbeddingProvider):
    """Remove query embedding while preserving the full search/storage path."""

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        super().__init__()
        self.vectors = vectors

    async def embed_query(self, text: str) -> list[float]:
        return self.vectors[text]


def result_digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def python_embed_expanded(
    weighted_tokens: Sequence[tuple[str, float]], dimensions: int
) -> list[float]:
    """Run the frozen Python kernel on tokens already expanded in Python."""
    vector = [0.0] * dimensions
    if not weighted_tokens:
        return vector

    for token, weight in weighted_tokens:
        hashed = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16)
        index = hashed % dimensions
        sign = 1.0 if ((hashed >> 8) & 1) == 0 else -1.0
        vector[index] += weight if sign > 0 else weight * 0.85

    norm = math.sqrt(sum(value * value for value in vector))
    if norm > 0:
        vector = [value / norm for value in vector]
    return vector


def write_native_workload(
    path: Path, expanded_batch: Sequence[Sequence[tuple[str, float]]]
) -> None:
    """Serialize pre-expanded tokens for the native-only example, outside timing."""
    with path.open("w", encoding="utf-8", newline="\n") as output:
        output.write(f"{len(expanded_batch)}\n")
        for weighted_tokens in expanded_batch:
            output.write(f"{len(weighted_tokens)}\n")
            for token, weight in weighted_tokens:
                if any(character in token for character in "\t\r\n"):
                    raise ValueError("native workload tokens cannot contain TSV delimiters")
                output.write(f"{token}\t{weight!r}\n")


def native_checksum(vectors: Sequence[Sequence[float]]) -> int:
    """Match embedding-core's ordered f64 bit-pattern checksum."""
    checksum = 0xCBF29CE484222325
    for vector in vectors:
        for value in vector:
            bits = struct.unpack(">Q", struct.pack(">d", value))[0]
            checksum = ((checksum << 1) | (checksum >> 63)) & 0xFFFFFFFFFFFFFFFF
            checksum ^= bits
    return checksum


def build_workloads(real_texts: list[str]) -> dict[str, dict[str, Any]]:
    repeated = "authentication " * 2048
    distinct = " ".join(f"module{index:05d}" for index in range(2048))
    inputs = {
        "real_corpus_814": real_texts,
        "small_queries_4": QUERIES,
        "synthetic_repeated_2048_tokens": [repeated],
        "synthetic_distinct_2048_tokens": [distinct],
    }
    reference = ReferenceFastLocalEmbeddingProvider()
    workloads: dict[str, dict[str, Any]] = {}
    for name, texts in inputs.items():
        expanded = [reference._expand_tokens(text) for text in texts]
        total_weighted = sum(len(tokens) for tokens in expanded)
        unique_weighted = sum(len(set(tokens)) for tokens in expanded)
        workloads[name] = {
            "kind": "real" if name == "real_corpus_814" else "synthetic_or_query",
            "texts": texts,
            "expanded": expanded,
            "metadata": {
                "input_count": len(texts),
                "input_characters": sum(len(text) for text in texts),
                "weighted_token_count": total_weighted,
                "weighted_unique_tokens_per_call_total": unique_weighted,
                "avoidable_hashes_if_cached_per_call": total_weighted - unique_weighted,
                "content_sha256": result_digest(texts),
                "weighted_tokens_sha256": result_digest(expanded),
            },
        }
    return workloads


def make_providers() -> dict[str, FastLocalEmbeddingProvider]:
    return {
        "python_original": ReferenceFastLocalEmbeddingProvider(),
        "python_hash_cache": HashCacheProvider(),
        "pyo3_single": RustSingleProvider(),
        "pyo3_batch": RustBatchProvider(),
    }


def _seed_for(case: str, purpose: str) -> int:
    suffix = int(hashlib.sha256(case.encode("utf-8")).hexdigest()[:8], 16)
    return SEEDS[purpose] ^ suffix


def _summary_with_seconds(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        **summary,
        "median_seconds": summary["median"] / 1_000_000_000,
        "p95_seconds": summary["p95"] / 1_000_000_000,
    }


def _throughput(count: int, elapsed_ns: int) -> float | None:
    return count * 1_000_000_000 / elapsed_ns if elapsed_ns > 0 else None


def attach_throughput(
    benchmark: dict[str, Any], input_count: int, weighted_token_count: int
) -> None:
    for variant in benchmark["variants"].values():
        wall = variant["wall_ns"]
        variant["derived_throughput"] = {
            "inputs_per_second_at_median": _throughput(input_count, wall["median"]),
            "inputs_per_second_at_p95": _throughput(input_count, wall["p95"]),
            "weighted_tokens_per_second_at_median": _throughput(
                weighted_token_count, wall["median"]
            ),
        }


def benchmark_workload(name: str, workload: dict[str, Any]) -> dict[str, Any]:
    texts = workload["texts"]
    expanded = workload["expanded"]
    providers = make_providers()
    reference = providers["python_original"]
    expected_vectors = asyncio.run(reference.embed_texts(texts))
    expected_digest = result_digest(expected_vectors)
    expected_native_checksum = f"{native_checksum(expected_vectors):016x}"
    del expected_vectors
    gc.collect()

    pipeline = asyncio.run(
        benchmark_interleaved(
            f"embedding_pipeline:{name}",
            {
                variant: (lambda provider=provider, texts=texts: provider.embed_texts(texts))
                for variant, provider in providers.items()
            },
            TIMING_REPETITIONS,
            TIMING_WARMUPS,
            _seed_for(name, "pipeline"),
        )
    )
    if pipeline["expected_output_sha256"] != expected_digest:
        raise AssertionError(f"{name}: pipeline digest differs from the frozen Python output")
    attach_throughput(
        pipeline,
        workload["metadata"]["input_count"],
        workload["metadata"]["weighted_token_count"],
    )

    expansion_only = asyncio.run(
        benchmark_interleaved(
            f"python_expansion_only:{name}",
            {
                "python_expand_tokens": lambda: [
                    ReferenceFastLocalEmbeddingProvider._expand_tokens(text) for text in texts
                ]
            },
            TIMING_REPETITIONS,
            TIMING_WARMUPS,
            _seed_for(name, "expansion"),
            require_equal_outputs=False,
        )
    )
    kernel_only = asyncio.run(
        benchmark_interleaved(
            f"expanded_kernel_and_pyo3:{name}",
            {
                "python_kernel_preexpanded": lambda: [
                    python_embed_expanded(tokens, DIMENSIONS) for tokens in expanded
                ],
                "pyo3_single_preexpanded": lambda: [
                    phase2b_native.embed_expanded(tokens, DIMENSIONS) for tokens in expanded
                ],
                "pyo3_batch_preexpanded": lambda: phase2b_native.embed_expanded_batch(
                    expanded, DIMENSIONS
                ),
            },
            TIMING_REPETITIONS,
            TIMING_WARMUPS,
            _seed_for(name, "kernel"),
        )
    )
    if kernel_only["expected_output_sha256"] != expected_digest:
        raise AssertionError(f"{name}: pre-expanded kernel output differs from Python reference")
    attach_throughput(
        kernel_only,
        workload["metadata"]["input_count"],
        workload["metadata"]["weighted_token_count"],
    )

    with tempfile.TemporaryDirectory(prefix=f"phase2b-native-{name}-") as directory:
        input_path = Path(directory) / "expanded_tokens.tsv"
        write_native_workload(input_path, expanded)
        native_binary = RUST_ROOT / "target" / "release" / "examples" / "native_bench"
        if not native_binary.is_file():
            raise FileNotFoundError(
                f"release native_bench binary is missing: {native_binary}; build it first"
            )
        native_completed = subprocess.run(
            [
                str(native_binary),
                str(input_path),
                str(DIMENSIONS),
                str(TIMING_WARMUPS),
                str(TIMING_REPETITIONS),
            ],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=900,
        )
    native = parse_native_output(native_completed.stdout)
    if native["metadata"]["checksum"] != expected_native_checksum:
        raise AssertionError(
            f"{name}: native core checksum {native['metadata']['checksum']} != "
            f"Python checksum {expected_native_checksum}"
        )
    native["derived_throughput"] = {
        "documents_per_second_at_median": _throughput(
            workload["metadata"]["input_count"], native["wall_ns"]["median"]
        ),
        "weighted_tokens_per_second_at_median": _throughput(
            workload["metadata"]["weighted_token_count"], native["wall_ns"]["median"]
        ),
    }

    return {
        "workload": workload["metadata"],
        "exact_vector_output_sha256": expected_digest,
        "exact_native_bit_checksum": expected_native_checksum,
        "python_expansion_only": expansion_only,
        "preexpanded_python_and_pyo3_kernel": kernel_only,
        "native_core_preloaded_data": native,
        "complete_embedding_pipeline": pipeline,
    }


def parse_native_output(output: str) -> dict[str, Any]:
    metadata: dict[str, Any] | None = None
    samples: list[dict[str, Any]] = []
    for line in output.splitlines():
        fields = line.split("\t")
        if fields[0] == "META":
            metadata = dict(field.split("=", 1) for field in fields[1:])
        elif fields[0] == "SAMPLE":
            samples.append(
                {
                    "sample_index": int(fields[1]),
                    "wall_ns": int(fields[2]),
                    "process_cpu_ns": int(fields[3]),
                    "checksum": fields[4],
                }
            )
    if metadata is None or not samples:
        raise ValueError(f"native benchmark emitted incomplete output: {output!r}")
    if any(sample["checksum"] != metadata["checksum"] for sample in samples):
        raise AssertionError("native checksum changed between measured passes")
    metadata["documents"] = int(metadata["documents"])
    metadata["dimensions"] = int(metadata["dimensions"])
    metadata["peak_rss_bytes"] = int(metadata["peak_rss_bytes"])
    return {
        "metadata": metadata,
        "wall_ns": _summary_with_seconds(summarize_samples(s["wall_ns"] for s in samples)),
        "process_cpu_ns": _summary_with_seconds(
            summarize_samples(s["process_cpu_ns"] for s in samples)
        ),
        "raw_samples": samples,
        "timing_instrumentation": "Rust Instant + cpu-time ProcessTime; input parsing and checksum validation outside each timed pass",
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


def logical_database_digest(path: Path) -> str:
    return result_digest(persisted_rows(path))


def benchmark_full_index_and_search(files: list[Path]) -> dict[str, Any]:
    providers = make_providers()
    parity_digests: dict[str, str] = {}
    reference_digest: str | None = None

    for name, provider in providers.items():
        with tempfile.TemporaryDirectory(prefix=f"phase2b-index-parity-{name}-") as directory:
            db_path = Path(directory) / "index.sqlite3"
            engine = _new_search_engine(db_path, provider)
            count = asyncio.run(_index_files(engine, files, PROJECT_KEY))
            if count != 814:
                raise AssertionError(f"{name}: expected 814 persisted chunks, got {count}")
            digest = logical_database_digest(db_path)
            parity_digests[name] = digest
            if reference_digest is None:
                reference_digest = digest
            elif digest != reference_digest:
                raise AssertionError(f"{name}: persisted rows differ from Python reference")

    async def index_once(provider: FastLocalEmbeddingProvider) -> int:
        with tempfile.TemporaryDirectory(prefix="phase2b-index-timed-") as directory:
            db_path = Path(directory) / "index.sqlite3"
            engine = _new_search_engine(db_path, provider)
            return await _index_files(engine, files, PROJECT_KEY)

    index_bench = asyncio.run(
        benchmark_interleaved(
            "full_index:44_files_814_chunks_fresh_isolated_sqlite",
            {
                name: (lambda provider=provider: index_once(provider))
                for name, provider in providers.items()
            },
            INDEX_REPETITIONS,
            INDEX_WARMUPS,
            SEEDS["index"],
        )
    )
    if index_bench["expected_output_sha256"] != result_digest(814):
        raise AssertionError("full-index benchmark returned a different chunk count")
    attach_throughput(index_bench, 814, 0)

    search_case: dict[str, Any]
    with tempfile.TemporaryDirectory(prefix="phase2b-shared-golden-search-") as directory:
        db_path = Path(directory) / "golden.sqlite3"
        reference = ReferenceFastLocalEmbeddingProvider()
        setup_engine = _new_search_engine(db_path, reference)
        setup_count = asyncio.run(_index_files(setup_engine, files, PROJECT_KEY))
        if setup_count != 814:
            raise AssertionError(f"shared search DB has {setup_count} chunks, expected 814")
        before_digest = logical_database_digest(db_path)
        query_vectors = {query: reference._hash_embed(query) for query in QUERIES}
        search_providers: dict[str, FastLocalEmbeddingProvider] = {
            **providers,
            "precomputed_query_control": PrecomputedQueryProvider(query_vectors),
        }

        search_engines = {
            name: _new_search_engine(db_path, provider)
            for name, provider in search_providers.items()
        }

        async def search_bundle(engine: HybridSearchEngine) -> dict[str, Any]:
            return {
                query: await engine.search(query, project_key=PROJECT_KEY, limit=5)
                for query in QUERIES
            }

        searches = asyncio.run(
            benchmark_interleaved(
                "full_search:shared_814_python_golden_vectors",
                {
                    name: (lambda engine=engine: search_bundle(engine))
                    for name, engine in search_engines.items()
                },
                SEARCH_REPETITIONS,
                SEARCH_WARMUPS,
                SEEDS["search"],
            )
        )
        attach_throughput(searches, len(QUERIES), 0)
        after_digest = logical_database_digest(db_path)
        if after_digest != before_digest:
            raise AssertionError("full search mutated the shared golden-vector database")
        search_case = {
            "queries": QUERIES,
            "shared_database_chunk_count": setup_count,
            "shared_database_logical_sha256_before": before_digest,
            "shared_database_logical_sha256_after": after_digest,
            "database_unchanged": before_digest == after_digest,
            "persisted_rows_match_across_index_providers": parity_digests,
            "search_benchmark": searches,
        }

    return {
        "indexing": index_bench,
        "index_persisted_row_parity_sha256": parity_digests,
        "full_search": search_case,
    }


def _read_rss_bytes() -> int | None:
    try:
        for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        return None
    return None


def _read_peak_rss_bytes() -> int | None:
    try:
        value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (AttributeError, OSError, ValueError):
        return None
    return value if sys.platform == "darwin" else value * 1024


def memory_worker(variant: str, kind: str, expected: str) -> dict[str, Any]:
    workload = load_real_workload()
    texts = workload["texts"]
    providers = make_providers()
    if variant not in providers:
        raise ValueError(f"unknown memory variant {variant}")
    provider = providers[variant]
    gc.collect()

    if kind == "python_allocations":
        tracemalloc.start()
        traced_before, _ = tracemalloc.get_traced_memory()
        vectors = asyncio.run(provider.embed_texts(texts))
        current, peak = tracemalloc.get_traced_memory()
        snapshot = tracemalloc.take_snapshot()
        tracemalloc.stop()
        if result_digest(vectors) != expected:
            raise AssertionError(f"{variant}: allocation probe returned different embeddings")
        current_blocks = sum(stat.count for stat in snapshot.statistics("filename"))
        return {
            "variant": variant,
            "kind": kind,
            "python_traced_peak_bytes": peak,
            "python_traced_current_delta_bytes": current - traced_before,
            "python_traced_current_block_count": current_blocks,
            "output_sha256": expected,
            "limitation": "tracemalloc observes Python-traced live allocations, not total allocation events or Rust/native heap allocations",
        }

    if kind != "rss":
        raise ValueError(f"unknown memory kind {kind}")
    baseline_rss = _read_rss_bytes()
    sampled_peak = baseline_rss or 0
    sampling = True

    def sample_rss() -> None:
        nonlocal sampled_peak
        while sampling:
            current = _read_rss_bytes()
            if current is not None:
                sampled_peak = max(sampled_peak, current)
            time.sleep(0.001)

    monitor = threading.Thread(target=sample_rss, daemon=True)
    monitor.start()
    vectors = asyncio.run(provider.embed_texts(texts))
    sampling = False
    monitor.join()
    if result_digest(vectors) != expected:
        raise AssertionError(f"{variant}: RSS probe returned different embeddings")
    highwater = _read_peak_rss_bytes()
    return {
        "variant": variant,
        "kind": kind,
        "rss_baseline_bytes": baseline_rss,
        "rss_sampled_peak_bytes": sampled_peak,
        "rss_sampled_delta_bytes": max(0, sampled_peak - baseline_rss)
        if baseline_rss is not None
        else None,
        "rss_process_highwater_bytes": highwater,
        "output_sha256": expected,
        "sampling_interval_ms": 1,
        "limitation": "RSS includes interpreter, imports, corpus, and extension process state; sampled peaks can miss sub-millisecond spikes",
    }


def measure_memory(workloads: dict[str, dict[str, Any]]) -> dict[str, Any]:
    real_texts = workloads["real_corpus_814"]["texts"]
    expected_vectors = asyncio.run(ReferenceFastLocalEmbeddingProvider().embed_texts(real_texts))
    expected_digest = result_digest(expected_vectors)
    expected_native_checksum = f"{native_checksum(expected_vectors):016x}"
    del expected_vectors
    output: dict[str, Any] = {
        "workload": "real_corpus_814",
        "fresh_subprocesses_per_variant_and_kind": MEMORY_REPETITIONS,
        "python_allocations_and_rss_measured_in_separate_runs": True,
        "variants": {},
    }
    for variant in VARIANT_NAMES:
        output["variants"][variant] = {}
        for kind in ("python_allocations", "rss"):
            samples: list[dict[str, Any]] = []
            for _ in range(MEMORY_REPETITIONS):
                completed = subprocess.run(
                    [
                        sys.executable,
                        str(Path(__file__).resolve()),
                        "--memory-worker",
                        variant,
                        kind,
                        expected_digest,
                    ],
                    cwd=REPO_ROOT,
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=600,
                )
                samples.append(json.loads(completed.stdout))
            if len({sample["output_sha256"] for sample in samples}) != 1:
                raise AssertionError(f"{variant}/{kind}: output digest changed across memory runs")
            value_fields = (
                (
                    "python_traced_peak_bytes",
                    "python_traced_current_delta_bytes",
                    "python_traced_current_block_count",
                )
                if kind == "python_allocations"
                else (
                    "rss_baseline_bytes",
                    "rss_sampled_peak_bytes",
                    "rss_sampled_delta_bytes",
                    "rss_process_highwater_bytes",
                )
            )
            summaries = {
                field: summarize_samples(
                    sample[field] for sample in samples if sample[field] is not None
                )
                for field in value_fields
            }
            output["variants"][variant][kind] = {
                "summary": summaries,
                "raw_samples": samples,
                "instrumented": True,
            }

    expanded = workloads["real_corpus_814"]["expanded"]
    with tempfile.TemporaryDirectory(prefix="phase2b-native-rss-") as directory:
        input_path = Path(directory) / "expanded_tokens.tsv"
        write_native_workload(input_path, expanded)
        native_binary = RUST_ROOT / "target" / "release" / "examples" / "native_bench"
        native_samples: list[dict[str, Any]] = []
        for _ in range(MEMORY_REPETITIONS):
            completed = subprocess.run(
                [str(native_binary), str(input_path), str(DIMENSIONS), "0", "1"],
                cwd=REPO_ROOT,
                check=True,
                capture_output=True,
                text=True,
                timeout=600,
            )
            parsed = parse_native_output(completed.stdout)
            if parsed["metadata"]["checksum"] != expected_native_checksum:
                raise AssertionError("native RSS probe did not match the exact Python checksum")
            native_samples.append(
                {
                    "peak_rss_bytes": parsed["metadata"]["peak_rss_bytes"],
                    "checksum": parsed["metadata"]["checksum"],
                }
            )
    output["native_core_preloaded_tokens"] = {
        "fresh_processes": MEMORY_REPETITIONS,
        "peak_rss_bytes": summarize_samples(sample["peak_rss_bytes"] for sample in native_samples),
        "raw_samples": native_samples,
        "limitation": "Rust process VmHWM includes the preloaded token Vec<String, f64> and runtime; it is not per-allocation instrumentation.",
    }
    return output


async def _heartbeat_probe(
    provider: FastLocalEmbeddingProvider,
    method: str,
    argument: Any,
) -> dict[str, int]:
    heartbeat_at = 0
    scheduled_at = time.perf_counter_ns()

    async def heartbeat() -> None:
        nonlocal heartbeat_at
        await asyncio.sleep(0)
        heartbeat_at = time.perf_counter_ns()

    heartbeat_task = asyncio.create_task(heartbeat())
    call_started = time.perf_counter_ns()
    if method == "embed_query":
        await provider.embed_query(argument)
    else:
        await provider.embed_texts(argument)
    call_finished = time.perf_counter_ns()
    await heartbeat_task
    return {
        "provider_call_wall_ns": call_finished - call_started,
        "heartbeat_delay_from_schedule_ns": heartbeat_at - scheduled_at,
        "heartbeat_overshoot_ns": heartbeat_at - call_finished,
    }


def measure_event_loop(workloads: dict[str, dict[str, Any]]) -> dict[str, Any]:
    providers = make_providers()
    cases = {
        "small_query": ("embed_query", QUERIES[0]),
        "large_synthetic_query": (
            "embed_query",
            workloads["synthetic_distinct_2048_tokens"]["texts"][0],
        ),
        "real_corpus_814_texts": ("embed_texts", workloads["real_corpus_814"]["texts"]),
    }
    result: dict[str, Any] = {"repetitions": EVENT_LOOP_REPETITIONS, "cases": {}}
    for case_name, (method, argument) in cases.items():
        variant_names = list(providers)
        orders = randomized_orders(
            variant_names,
            EVENT_LOOP_REPETITIONS,
            _seed_for(case_name, "event_loop"),
        )
        samples: dict[str, list[dict[str, int]]] = {name: [] for name in variant_names}
        warmup_orders = randomized_orders(
            variant_names,
            EVENT_LOOP_WARMUPS,
            _seed_for(case_name, "event_loop") ^ 0x9E3779B9,
        )
        for order in warmup_orders:
            for name in order:
                asyncio.run(_heartbeat_probe(providers[name], method, argument))
        for order in orders:
            for name in order:
                samples[name].append(
                    asyncio.run(_heartbeat_probe(providers[name], method, argument))
                )
        result["cases"][case_name] = {
            "method": method,
            "input_count": len(argument) if method == "embed_texts" else 1,
            "seed": _seed_for(case_name, "event_loop"),
            "warmups": EVENT_LOOP_WARMUPS,
            "warmup_order": warmup_orders,
            "effective_order": orders,
            "variants": {
                name: {
                    metric: _summary_with_seconds(
                        summarize_samples(sample[metric] for sample in values)
                    )
                    for metric in (
                        "provider_call_wall_ns",
                        "heartbeat_delay_from_schedule_ns",
                        "heartbeat_overshoot_ns",
                    )
                }
                for name, values in samples.items()
            },
        }
    return {
        **result,
        "interpretation": "All providers are called synchronously on the event-loop thread; PyO3 currently retains the GIL and none of the providers yields during CPU work. This measures event-loop blocking, not GIL contention between threads.",
    }


def _run(command: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            command,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    return completed.stdout.strip()


def repository_metadata() -> dict[str, Any]:
    def git(*args: str) -> str:
        completed = subprocess.run(
            ["git", *args], cwd=REPO_ROOT, check=True, capture_output=True, text=True
        )
        return completed.stdout.strip()

    production_diff = git("diff", "--binary", "--", "src/cli_agent/search.py", "pyproject.toml")
    diff_bytes = production_diff.encode()
    staged_production_diff = git(
        "diff", "--cached", "--binary", "--", "src/cli_agent/search.py", "pyproject.toml"
    ).encode()
    status_lines = git("status", "--short").splitlines()
    baseline_path = REPO_ROOT / "artifacts" / "performance" / "phase0" / "results.json"
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    experiment_hashes = {
        path.relative_to(REPO_ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(RUST_ROOT.rglob("*"))
        if path.is_file()
        and not any(
            part in {"target", "__pycache__", ".pytest_cache"}
            for part in path.relative_to(RUST_ROOT).parts
        )
        and path.suffix not in {".pyc", ".so"}
    }
    return {
        "head_commit": git("rev-parse", "HEAD"),
        "branch": git("branch", "--show-current"),
        "phase0_baseline_commit": baseline["metadata"]["git"]["commit"],
        "phase0_corpus_sha256": baseline["corpus"]["sha256"],
        "production_search_py_sha256": hashlib.sha256(
            (REPO_ROOT / "src/cli_agent/search.py").read_bytes()
        ).hexdigest(),
        "root_pyproject_toml_sha256": hashlib.sha256(
            (REPO_ROOT / "pyproject.toml").read_bytes()
        ).hexdigest(),
        "relevant_production_diff_sha256": hashlib.sha256(diff_bytes).hexdigest(),
        "relevant_production_diff_bytes": len(diff_bytes),
        "staged_production_diff_sha256": hashlib.sha256(staged_production_diff).hexdigest(),
        "staged_production_diff_bytes": len(staged_production_diff),
        "dirty_path_count": len(status_lines),
        "phase2b_experiment_file_sha256": experiment_hashes,
        "workspace_changes_preserved": True,
        "production_files_modified_by_phase2b": False,
    }


def environment_metadata() -> dict[str, Any]:
    cpu_model: str | None = platform.processor() or None
    memory_kib: int | None = None
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="ascii").splitlines():
            if line.lower().startswith("model name") and ":" in line:
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemTotal:"):
                memory_kib = int(line.split()[1])
                break
    except (OSError, ValueError):
        pass
    python_packages = {
        distribution.metadata.get("Name", "unknown"): distribution.version
        for distribution in importlib.metadata.distributions()
    }
    cargo_lock = RUST_ROOT / "Cargo.lock"
    import tomllib

    lock = tomllib.loads(cargo_lock.read_text(encoding="utf-8"))
    rust_packages = [
        {"name": package["name"], "version": package["version"]} for package in lock["package"]
    ]
    return {
        "captured_at_utc": datetime.now(UTC).isoformat(),
        "os": platform.platform(),
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "cpu_model": cpu_model,
        "logical_cpu_count": os.cpu_count(),
        "memory_total_kib": memory_kib,
        "python": sys.version,
        "python_executable": sys.executable,
        "python_implementation": platform.python_implementation(),
        "nix": _run(["nix", "--version"]),
        "rustc": _run(["rustc", "--version", "--verbose"]),
        "cargo": _run(["cargo", "--version", "--verbose"]),
        "rustfmt": _run(["rustfmt", "--version"]),
        "clippy": _run(["clippy-driver", "--version"]),
        "maturin": _run(["maturin", "--version"]),
        "python_packages": python_packages,
        "locked_rust_crates": rust_packages,
        "measurement_python_packages": {
            package: python_packages.get(package)
            for package in ("pytest", "tree-sitter", "tree-sitter-python", "maturin", "cli-agent")
        },
        "cargo_lock_sha256": hashlib.sha256(cargo_lock.read_bytes()).hexdigest(),
        "native_extension_path": getattr(phase2b_native, "__file__", None),
        "measurement_host_snapshot": snapshot_environment(),
    }


def historical_hashes() -> dict[str, str]:
    paths = (
        REPO_ROOT / "artifacts/performance/phase0/results.json",
        REPO_ROOT / "artifacts/performance/phase0/report.md",
        REPO_ROOT / "artifacts/performance/phase1b/results.json",
        REPO_ROOT / "artifacts/performance/phase1b/report.md",
        OUTPUT_DIR / "methodology.json",
    )
    return {
        str(path.relative_to(REPO_ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in paths
    }


def _format_ms(summary: dict[str, Any]) -> str:
    median_ms = summary["median"] / 1_000_000
    p95_ms = summary["p95"] / 1_000_000
    return f"{median_ms:.3f} / {p95_ms:.3f}"


def _format_dispersion_ms(summary: dict[str, Any]) -> str:
    return f"{summary['mad'] / 1e6:.3f} / {summary['iqr'] / 1e6:.3f}"


def generate_report(results: dict[str, Any]) -> str:
    measurements = results["measurements"]
    real = measurements["embedding_workloads"]["real_corpus_814"]
    pipeline = real["complete_embedding_pipeline"]["variants"]
    kernel = real["preexpanded_python_and_pyo3_kernel"]["variants"]
    native = real["native_core_preloaded_data"]
    index_variants = measurements["full_index_and_search"]["indexing"]["variants"]
    search_variants = measurements["full_index_and_search"]["full_search"]["search_benchmark"][
        "variants"
    ]
    memory = measurements["memory_instrumented"]
    event_loop = measurements["event_loop_blocking"]["cases"]
    python_pipeline_ns = pipeline["python_original"]["wall_ns"]["median"]
    rust_single_pipeline_ns = pipeline["pyo3_single"]["wall_ns"]["median"]
    python_index_ns = index_variants["python_original"]["wall_ns"]["median"]
    rust_single_index_ns = index_variants["pyo3_single"]["wall_ns"]["median"]
    embedding_share = python_pipeline_ns / python_index_ns
    pipeline_speedup = python_pipeline_ns / rust_single_pipeline_ns
    amdahl_index_speedup = 1 / (1 - embedding_share + embedding_share / pipeline_speedup)
    rust_search_ms = search_variants["pyo3_single"]["wall_ns"]["median"] / 1e6
    python_search_ms = search_variants["python_original"]["wall_ns"]["median"] / 1e6
    precomputed_search_ms = search_variants["precomputed_query_control"]["wall_ns"]["median"] / 1e6
    batch_memory = memory["variants"]["pyo3_batch"]["python_allocations"]["summary"][
        "python_traced_peak_bytes"
    ]["median"]
    single_memory = memory["variants"]["pyo3_single"]["python_allocations"]["summary"][
        "python_traced_peak_bytes"
    ]["median"]
    batch_rss_delta = memory["variants"]["pyo3_batch"]["rss"]["summary"]["rss_sampled_delta_bytes"][
        "median"
    ]
    single_rss_delta = memory["variants"]["pyo3_single"]["rss"]["summary"][
        "rss_sampled_delta_bytes"
    ]["median"]

    lines = [
        "# Phase 2B: Rust Prototype A — resultados de rendimiento",
        "",
        "## Resultado ejecutivo",
        "",
        "El prototipo Rust A conserva igualdad exacta en las pruebas diferenciales, los vectores serializados, los vectores persistidos y las búsquedas completas del corpus medido. Los tiempos de esta fase son mediciones locales del harness aislado; no representan una integración de producción ni aceleraciones garantizadas en otros equipos.",
        "",
        f"- Corpus real: {results['workload']['real_corpus']['file_count']} archivos, {results['workload']['real_corpus']['chunk_count']} chunks, SHA-256 `{results['workload']['real_corpus']['sha256']}`.",
        f"- Workload de embeddings: {real['workload']['weighted_token_count']:,} tokens ponderados; "
        f"{real['workload']['weighted_unique_tokens_per_call_total']:,} únicos sumados por chunk; "
        f"{real['workload']['avoidable_hashes_if_cached_per_call']:,} hashes MD5 evitables en teoría mediante caché por chunk.",
        f"- Repeticiones: {TIMING_REPETITIONS} para el pipeline/kernel; {INDEX_REPETITIONS} para indexación; {SEARCH_REPETITIONS} para búsqueda; memoria medida en {MEMORY_REPETITIONS} procesos frescos.",
        f"- CPython: `{results['measurements']['environment']['before']['python'].splitlines()[0]}`; "
        f"Rust: `{results['measurements']['environment']['before']['rustc'].splitlines()[0] if results['measurements']['environment']['before']['rustc'] else 'no disponible'}`.",
        "- No se modificaron producción, empaquetado principal, dependencias principales ni almacenamiento. El índice usa SQLite temporal explícito; durante las mediciones no hubo llamadas de red ni credenciales de almacenamiento. La preparación previa descargó herramientas/crates públicos autorizados.",
        "",
        "## Pipeline real: 814 chunks",
        "",
        "Pared y CPU usan nanosegundos en `results.json`; las tablas muestran mediana/p95 y MAD/IQR en milisegundos. El p95 usa rango más cercano.",
        "",
        "| Variante | Pared mediana / p95 | MAD / IQR | CPU mediana | Tokens ponderados/s | Speedup pareado |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name in VARIANT_NAMES:
        entry = pipeline[name]
        speed = (
            1.0
            if name == "python_original"
            else real["complete_embedding_pipeline"]["paired_comparisons"][name][
                "baseline_over_candidate_speedup_ratio"
            ]["median"]
        )
        lines.append(
            f"| `{name}` | {_format_ms(entry['wall_ns'])} ms | "
            f"{_format_dispersion_ms(entry['wall_ns'])} ms | "
            f"{entry['process_cpu_ns']['median'] / 1e6:.3f} ms | "
            f"{entry['derived_throughput']['weighted_tokens_per_second_at_median']:.1f} | "
            f"{speed:.3f}× |"
        )

    lines.extend(
        [
            "",
            "`pyo3_batch` expande en Python y cruza la frontera nativa una vez por lote; `pyo3_single` cruza una vez por chunk. El pipeline incluye la expansión, el marshalling de argumentos de PyO3 y la construcción de resultados Python. La tabla no atribuye ese tiempo exclusivamente a hashing.",
            "",
            "## Separación del trabajo",
            "",
            "| Etapa / configuración | Pared mediana / p95 | MAD / IQR | Qué incluye |",
            "|---|---:|---:|---|",
        ]
    )
    expansion = real["python_expansion_only"]["variants"]["python_expand_tokens"]["wall_ns"]
    lines.append(
        f"| Expansión Python (814) | {_format_ms(expansion)} ms | "
        f"{_format_dispersion_ms(expansion)} ms | regex, pesos y anclas; sin hashing |"
    )
    for name in (
        "python_kernel_preexpanded",
        "pyo3_single_preexpanded",
        "pyo3_batch_preexpanded",
    ):
        entry = kernel[name]
        included = (
            "tokens expandidos; hashing, acumulación y normalización en Python"
            if name == "python_kernel_preexpanded"
            else "tokens expandidos; conversión PyO3 + core + resultado Python"
        )
        lines.append(
            f"| `{name}` | {_format_ms(entry['wall_ns'])} ms | "
            f"{_format_dispersion_ms(entry['wall_ns'])} ms | "
            f"{included} |"
        )
    lines.append(
        f"| Rust core nativo precargado | {_format_ms(native['wall_ns'])} ms | "
        f"{_format_dispersion_ms(native['wall_ns'])} ms | "
        "Tokens en Rust; fuera están Python, I/O/TSV y compilación |"
    )
    lines.extend(
        [
            "",
            "## Lectura técnica de los resultados",
            "",
            f"- Con tokens ya expandidos, la razón de medianas kernel-Python/core-Rust favorece al core en "
            f"{kernel['python_kernel_preexpanded']['wall_ns']['median'] / native['wall_ns']['median']:.2f}×; "
            "por PyO3 individual la razón Python/PyO3 es "
            f"{kernel['python_kernel_preexpanded']['wall_ns']['median'] / kernel['pyo3_single_preexpanded']['wall_ns']['median']:.2f}×. "
            "Son comparaciones locales de kernel/preexpanded, no aceleraciones del sistema completo.",
            f"- La indexación end-to-end con PyO3 individual fue {python_index_ns / rust_single_index_ns:.3f}× "
            "la mediana de Python original; el pipeline de embeddings aislado fue "
            f"{pipeline_speedup:.3f}×. La diferencia ilustra Amdahl: chunking, Tree-sitter, SQLite, JSON y escrituras siguen en el camino crítico.",
            f"- Como inferencia educativa, si se aproxima la fracción embebida por "
            f"{embedding_share:.1%} (= mediana de `embed_texts`/indexación) y se supone que el speedup local "
            f"de {pipeline_speedup:.2f}× aplica igual dentro de indexación, Amdahl predice "
            f"{amdahl_index_speedup:.3f}× para indexación completa; el cociente de medianas medido fue "
            f"{python_index_ns / rust_single_index_ns:.3f}×. Esta predicción no es una medición adicional "
            "y la suposición no es exacta porque indexación invoca embeddings por archivo.",
            f"- El PyO3 por lote no superó al individual en este corpus: su pipeline mediano fue "
            f"{pipeline['pyo3_batch']['wall_ns']['median'] / pipeline['pyo3_single']['wall_ns']['median']:.3f}× "
            f"el tiempo y su pico `tracemalloc` fue {batch_memory / single_memory:.1f}× mayor "
            f"({batch_memory:.0f} frente a {single_memory:.0f} bytes); el incremento RSS muestreado fue "
            f"{batch_rss_delta / single_rss_delta:.1f}× mayor. La lista Python de tokens expandidos "
            "se conserva completa y PyO3 convierte luego el lote a estructuras Rust.",
            f"- La búsqueda completa con Rust individual no fue más rápida en esta ejecución: "
            f"{rust_search_ms:.3f} ms frente a {python_search_ms:.3f} ms en Python; el control con "
            f"embedding precalculado fue {precomputed_search_ms:.3f} ms. La variación observada y el "
            "pequeño coste de cuatro embeddings de consulta impiden atribuir diferencias de búsqueda al kernel.",
            "",
        ]
    )
    lines.extend(
        [
            "",
            "La implementación actual de PyO3 no instrumenta por separado conversión de entrada, cálculo del core y creación de listas Python. Por eso el cálculo nativo se mide en un ejecutable con tokens Rust precargados, mientras que las variantes PyO3 representan el coste agregado de conversión + core + resultado Python. Restar ambas cifras no es una medición causal exacta del marshalling.",
            "",
            "## Indexación y búsqueda completas",
            "",
            "| Indexación fresca de 44 archivos / 814 chunks | Pared mediana / p95 | MAD / IQR | CPU mediana | Chunks/s |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for name in VARIANT_NAMES:
        entry = index_variants[name]
        lines.append(
            f"| `{name}` | {_format_ms(entry['wall_ns'])} ms | "
            f"{_format_dispersion_ms(entry['wall_ns'])} ms | "
            f"{entry['process_cpu_ns']['median'] / 1e6:.3f} ms | "
            f"{entry['derived_throughput']['inputs_per_second_at_median']:.1f} |"
        )
    lines.extend(
        [
            "",
            "La indexación incluye inicialización de SQLite, parseo/chunking con Tree-sitter, embeddings, JSON y escrituras. Las filas persistidas de cada proveedor se compararon contra Python; el hash lógico por variante está en `results.json`.",
            "",
            "| Búsqueda de cuatro consultas en una base compartida | Pared mediana / p95 | MAD / IQR | CPU mediana | Consultas/s |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for name, entry in search_variants.items():
        lines.append(
            f"| `{name}` | {_format_ms(entry['wall_ns'])} ms | "
            f"{_format_dispersion_ms(entry['wall_ns'])} ms | "
            f"{entry['process_cpu_ns']['median'] / 1e6:.3f} ms | "
            f"{entry['derived_throughput']['inputs_per_second_at_median']:.1f} |"
        )
    lines.extend(
        [
            "",
            "Todas las variantes consultaron la misma DB inmutable. El control `precomputed_query_control` elimina únicamente la generación del embedding de consulta; no elimina SQLite, JSON, cosine scoring ni ranking.",
            "",
            "## Memoria (procesos separados de los benchmarks de tiempo)",
            "",
            "| Variante | Pico Python trazado (bytes) | RSS high-water (bytes) | RSS incremento muestreado (bytes) |",
            "|---|---:|---:|---:|",
        ]
    )
    for name in VARIANT_NAMES:
        allocation = memory["variants"][name]["python_allocations"]["summary"][
            "python_traced_peak_bytes"
        ]["median"]
        rss = memory["variants"][name]["rss"]["summary"]["rss_process_highwater_bytes"]["median"]
        rss_delta = memory["variants"][name]["rss"]["summary"]["rss_sampled_delta_bytes"]["median"]
        lines.append(f"| `{name}` | {allocation:.0f} | {rss:.0f} | {rss_delta:.0f} |")
    native_rss = memory["native_core_preloaded_tokens"]["peak_rss_bytes"]["median"]
    lines.extend(
        [
            f"| `rust_core_native` | n/a (sin Python) | {native_rss:.0f} | n/a |",
            "",
            "El RSS high-water incluye intérprete y datos de entrada; la columna Python es el pico de bytes rastreados por `tracemalloc`, no el heap total ni el número de eventos de asignación.",
            "",
            "## Bloqueo del event loop",
            "",
            "Mediana del retraso del heartbeat competidor; cada proveedor se invocó de forma síncrona dentro del hilo del event loop.",
            "",
            "| Caso | Python original | hash_cache | PyO3 individual | PyO3 lote |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for case_name, case in event_loop.items():
        cells = []
        for name in VARIANT_NAMES:
            delay_ms = case["variants"][name]["heartbeat_delay_from_schedule_ns"]["median"] / 1e6
            cells.append(f"{delay_ms:.3f} ms")
        lines.append(f"| `{case_name}` | " + " | ".join(cells) + " |")
    lines.extend(
        [
            "",
            "El retraso combina el trabajo síncrono y el pequeño coste de scheduling del heartbeat; las tablas de llamada separadas en `results.json` permiten inspeccionar ambos valores.",
            "",
            "## Workloads sintéticos",
            "",
            "- `results.json` también contiene cuatro consultas cortas, un texto repetitivo de 2.048 tokens y otro de 2.048 tokens distintos. Cada resultado se verifica contra el SHA-256 de Python antes de interpretarlo.",
            "- El ejecutable Rust mide datos ya convertidos a `Vec<(String, f64)>` en Rust; sus tiempos excluyen parseo TSV y resultados devueltos a Python.",
            "- `pyo3_batch` reduce viajes a la frontera Python/Rust durante indexación. La búsqueda por consulta no tiene una API de lotes dentro de su contrato; la variante lote usa internamente un lote de un elemento para esa llamada.",
            "",
            "## Reproducibilidad, límites y decisión",
            "",
            "Las variantes se intercalan en bloques con orden aleatorio determinista; los relojes son `perf_counter_ns` y `process_time_ns` y el hashing de salidas ocurre fuera de los intervalos. La compilación es `release`. El entorno, versiones, semillas, órdenes, muestras crudas, medianas, p95, MAD e IQR están en el JSON.",
            "",
            "Las mediciones son de un único host NixOS. El governor, frecuencia, carga de fondo, temperatura y scheduling pueden cambiar durante el lote; se capturan muestras antes/después, no controlan el hardware. El tiempo CPU es de proceso completo: no atribuye porcentaje Python frente a Rust; no se ejecutó cProfile dentro de muestras temporizadas. El ejecutable nativo excluye conversión Python y almacenamiento. La latencia de una búsqueda completa no debe atribuirse al embedding aislado.",
            "",
            "**Recomendación:** decidir la siguiente fase usando el coste completo observado de indexación/búsqueda y la latencia por llamada, no el tiempo del core en aislamiento. Mantener el Rust como prototipo hasta revisar estas cifras; el event loop sigue bloqueado y el API actual no libera el GIL.",
            "",
        ]
    )
    return "\n".join(lines)


def run_benchmarks() -> dict[str, Any]:
    if RESULTS_PATH.exists() or REPORT_PATH.exists():
        raise FileExistsError(
            "Phase 2B report/results already exist; refusing to overwrite historical artifacts"
        )
    phase1b_paths = (
        REPO_ROOT / "artifacts/performance/phase1b/results.json",
        REPO_ROOT / "artifacts/performance/phase1b/report.md",
    )
    historical_before = historical_hashes()
    parity_command = [
        sys.executable,
        "-m",
        "pytest",
        "--no-cov",
        "-q",
        "experiments/rust_embeddings/tests/test_phase2b_extension.py",
    ]
    parity = subprocess.run(
        parity_command,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=600,
    )
    if parity.returncode != 0:
        raise RuntimeError(
            "exact compatibility gate failed before timing; stop Phase 2B benchmarks\n"
            + parity.stdout
            + parity.stderr
        )
    workload = load_real_workload()
    if workload["chunk_count"] != 814 or workload["file_count"] != 44:
        raise AssertionError(
            f"Phase 0 corpus mismatch: {workload['file_count']} files / {workload['chunk_count']} chunks"
        )
    workloads = build_workloads(workload["texts"])

    environment_before = environment_metadata()
    measurements: dict[str, Any] = {
        "methodology": {
            "timing_instrumentation": "perf_counter_ns + process_time_ns; output digest checks occur after each timed call",
            "native_timing": "Rust Instant + cpu-time ProcessTime; TSV parsing and checksum validation excluded from measured passes",
            "pipeline_repetitions": TIMING_REPETITIONS,
            "pipeline_warmups": TIMING_WARMUPS,
            "index_repetitions": INDEX_REPETITIONS,
            "index_warmups": INDEX_WARMUPS,
            "search_repetitions": SEARCH_REPETITIONS,
            "search_warmups": SEARCH_WARMUPS,
            "memory_repetitions": MEMORY_REPETITIONS,
            "event_loop_repetitions": EVENT_LOOP_REPETITIONS,
            "event_loop_warmups": EVENT_LOOP_WARMUPS,
            "dimensions": DIMENSIONS,
            "seed_bases": SEEDS,
            "randomized_paired_blocks": True,
            "instrumented_memory_runs_separate_from_uninstrumented_timings": True,
            "storage": "explicit SQLiteEngine backed by temporary local files; no Turso/network/credentials",
            "native_binary": "release example, weighted-token Vec<String, f64> loaded before timed passes",
        },
        "environment": {
            "before": environment_before,
            "host_before_timing": snapshot_environment(),
        },
        "repository": repository_metadata(),
        "workload": {
            "real_corpus": {
                "file_count": workload["file_count"],
                "chunk_count": workload["chunk_count"],
                "sha256": workload["corpus"]["sha256"],
                "phase0_commit": workload["phase0_commit"],
                "phase0_corpus_sha256": workload["phase0_corpus_sha256"],
            },
            "cases": {
                name: {
                    key: value
                    for key, value in case.items()
                    if key != "texts" and key != "expanded"
                }
                for name, case in workloads.items()
            },
        },
    }

    embedding_workloads: dict[str, Any] = {}
    for name, case in workloads.items():
        embedding_workloads[name] = benchmark_workload(name, case)
    measurements["embedding_workloads"] = embedding_workloads
    measurements["full_index_and_search"] = benchmark_full_index_and_search(workload["files"])
    measurements["memory_instrumented"] = measure_memory(workloads)
    measurements["event_loop_blocking"] = measure_event_loop(workloads)
    measurements["environment"]["after"] = environment_metadata()

    historical_after = historical_hashes()
    if historical_after != historical_before:
        raise AssertionError("historical Phase 0/1B/methodology artifacts changed")
    if any(not path.exists() for path in phase1b_paths):
        raise AssertionError("Phase 1B baseline artifacts are missing")

    return {
        "schema_version": "1.0",
        "captured_at_utc": datetime.now(UTC).isoformat(),
        "status": "complete",
        "exact_compatibility_gate": {
            "passed_before_performance": True,
            "gate_command": " ".join(parity_command),
            "gate_result": parity.stdout.strip().splitlines()[-1],
            "gate_scope": "golden bit patterns/JSON, seeded differential vectors, invalid dimensions, persisted rows, and complete search results",
        },
        "workload": measurements["workload"],
        "measurements": measurements,
        "historical_artifacts": {
            "sha256_before": historical_before,
            "sha256_after": historical_after,
            "unchanged": historical_before == historical_after,
        },
        "limitations": [
            "PyO3 input conversion, native calculation, and Python result construction are not separately timed inside the current two public bindings; the native executable isolates core calculation, and the PyO3 benchmark measures the aggregate boundary path.",
            "Process CPU time is process-wide and does not apportion Python versus Rust instructions within a PyO3 call.",
            "No cProfile or sampling profiler ran inside timed samples; this preserves low-overhead timing but does not attribute per-function Python CPU percentages.",
            "tracemalloc reports currently traced Python allocations/peak bytes, not total allocation events or native allocations; RSS includes runtime baseline and can miss brief peaks when sampled.",
            "The event-loop experiment uses synchronous providers on one thread; releasing the GIL alone would not unblock that same event loop.",
            "The real benchmark corpus must hash-match the approved Phase 0 corpus. Synthetic workloads are deterministic and reported separately from real source chunks.",
            "Hardware frequency, thermal state, scheduler contention, and other host load are sampled around the run, not controlled; one-host results do not establish portable speedups.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--memory-worker", nargs=3, metavar=("VARIANT", "KIND", "EXPECTED_DIGEST"))
    arguments = parser.parse_args()
    if arguments.memory_worker:
        print(json.dumps(memory_worker(*arguments.memory_worker), sort_keys=True))
        return

    results = run_benchmarks()
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(
        json.dumps(results, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    REPORT_PATH.write_text(generate_report(results), encoding="utf-8")
    print(f"Wrote {RESULTS_PATH.relative_to(REPO_ROOT)}")
    print(f"Wrote {REPORT_PATH.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
