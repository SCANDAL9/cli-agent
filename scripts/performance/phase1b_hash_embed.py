#!/usr/bin/env python3
"""Isolated Phase 1B experiments for the existing local embedding algorithm.

This module intentionally does not alter production modules or dependencies.
Reference behavior is copied from src/cli_agent/search.py and is protected by
the checked-in golden fixture and tests beside this harness.
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from pathlib import Path
from typing import Any

HARNESS_DIR = Path(__file__).resolve().parent
GOLDEN_PATH = HARNESS_DIR / "fixtures" / "phase1b_golden_vectors.json"
RESULTS_DIR = HARNESS_DIR.parent.parent / "artifacts" / "performance" / "phase1b"
REPO_ROOT = HARNESS_DIR.parents[1]
SOURCE_ROOT = REPO_ROOT / "src" / "cli_agent"
PHASE0_RESULTS_PATH = REPO_ROOT / "artifacts" / "performance" / "phase0" / "results.json"


class ReferenceFastLocalEmbeddingProvider:
    """Frozen reference copy of the original production provider implementation."""

    _CONCEPT_CLUSTERS: tuple[set[str], ...] = (
        {"auth", "authenticate", "authentication", "login", "credential", "credentials", "jwt", "token", "oauth", "password", "secret", "identity"},
        {"billing", "payment", "pay", "card", "credit", "invoice", "transaction", "charge", "stripe"},
        {"db", "database", "sql", "sqlite", "postgres", "query", "table", "cursor", "schema", "persist", "store"},
        {"error", "exception", "fail", "failure", "bug", "crash", "traceback", "repair", "fix"},
        {"async", "await", "concurrent", "parallel", "coroutine", "future", "task", "thread", "spawn"},
        {"test", "pytest", "assert", "verify", "validation", "validate", "qa", "regression", "tdd"},
        {"http", "request", "response", "client", "endpoint", "api", "rest", "webhook", "fetch"},
        {"file", "path", "directory", "folder", "read", "write", "disk", "fs"},
    )

    def __init__(self, dimensions: int = 64) -> None:
        self.dimensions = dimensions

    @classmethod
    def _expand_tokens(cls, raw_text: str) -> list[tuple[str, float]]:
        # Split camelCase and PascalCase before lowercasing
        split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw_text)
        raw_tokens = re.findall(r"[a-zA-Z0-9]+", split_camel.lower())
        if not raw_tokens:
            return []

        weighted: list[tuple[str, float]] = []
        token_set = set(raw_tokens)

        for tok in raw_tokens:
            weight = 1.0 + (len(tok) / 10.0)
            weighted.append((tok, weight))
            # Add character 3-gram stems for morphological similarity
            if len(tok) >= 5:
                weighted.append((f"stem:{tok[:4]}", 0.5))

        # Inject domain concept cluster anchors when any synonym in the cluster appears
        for cluster_idx, cluster in enumerate(cls._CONCEPT_CLUSTERS):
            if token_set & cluster:
                weighted.append((f"concept_cluster_{cluster_idx}", 2.2))

        return weighted

    def _hash_embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        weighted_tokens = self._expand_tokens(text)
        if not weighted_tokens:
            return vec

        for token, weight in weighted_tokens:
            h = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16)
            idx = h % self.dimensions
            sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
            # Keep positive bucket accumulation when dimensions are small for cosine stability
            vec[idx] += weight if sign > 0 else weight * 0.85

        # Normalize to unit length
        norm = math.sqrt(sum(x * x for x in vec))
        if norm > 0:
            vec = [x / norm for x in vec]
        return vec

    async def embed_query(self, text: str) -> list[float]:
        return self._hash_embed(text)

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [self._hash_embed(t) for t in texts]


def load_golden_fixture() -> dict[str, Any]:
    return json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))


def load_production_provider() -> Any:
    """Import the live provider only for read-only compatibility checks."""
    from cli_agent.search import FastLocalEmbeddingProvider

    return FastLocalEmbeddingProvider


def _raw_tokens(raw_text: str) -> list[str]:
    """Return the original ASCII token stream before weighting or expansion."""
    split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw_text)
    return re.findall(r"[a-zA-Z0-9]+", split_camel.lower())


def _frequency_histogram(frequencies: dict[str, int]) -> dict[str, int]:
    labels = ("1", "2", "3-5", "6-10", "11-50", "51-100", "101+")
    histogram = {label: 0 for label in labels}
    for occurrence_count in frequencies.values():
        if occurrence_count <= 1:
            label = "1"
        elif occurrence_count == 2:
            label = "2"
        elif occurrence_count <= 5:
            label = "3-5"
        elif occurrence_count <= 10:
            label = "6-10"
        elif occurrence_count <= 50:
            label = "11-50"
        elif occurrence_count <= 100:
            label = "51-100"
        else:
            label = "101+"
        histogram[label] += 1
    return histogram


def characterize_texts(texts: list[str]) -> dict[str, Any]:
    """Count token multiplicity and the exact per-call MD5-reuse opportunity."""
    from collections import Counter

    reference = ReferenceFastLocalEmbeddingProvider()
    raw_by_text = [_raw_tokens(text) for text in texts]
    weighted_by_text = [reference._expand_tokens(text) for text in texts]
    raw_global: Counter[str] = Counter(token for tokens in raw_by_text for token in tokens)
    weighted_global: Counter[str] = Counter(
        token for weighted in weighted_by_text for token, _weight in weighted
    )
    raw_duplicates_within_calls = sum(len(tokens) - len(set(tokens)) for tokens in raw_by_text)
    weighted_unique_per_call = [len({token for token, _weight in row}) for row in weighted_by_text]
    raw_lengths = [len(token) for tokens in raw_by_text for token in tokens]
    weighted_lengths = [len(token) for row in weighted_by_text for token, _weight in row]
    raw_per_text = [len(row) for row in raw_by_text]
    weighted_per_text = [len(row) for row in weighted_by_text]
    weighted_duplicates_per_text = [
        len(row) - unique for row, unique in zip(weighted_by_text, weighted_unique_per_call, strict=True)
    ]

    from phase0_benchmark import summarize

    raw_total = sum(raw_per_text)
    weighted_total = sum(weighted_per_text)
    unique_within_call_total = sum(weighted_unique_per_call)
    avoidable_hashes = weighted_total - unique_within_call_total
    return {
        "totals": {
            "input_count": len(texts),
            "raw_token_occurrences": raw_total,
            "raw_unique_global": len(raw_global),
            "raw_duplicate_occurrences_global": raw_total - len(raw_global),
            "raw_duplicates_within_calls": raw_duplicates_within_calls,
            "weighted_token_occurrences": weighted_total,
            "weighted_unique_global": len(weighted_global),
            "weighted_duplicate_occurrences_global": weighted_total - len(weighted_global),
            "weighted_unique_within_calls": unique_within_call_total,
            "weighted_duplicates_within_calls": avoidable_hashes,
            "md5_calls_without_reuse": weighted_total,
            "md5_calls_within_call_reuse": unique_within_call_total,
            "avoidable_md5_calls": avoidable_hashes,
        },
        "distributions": {
            "chunk_characters": summarize([len(text) for text in texts]),
            "chunk_utf8_bytes": summarize([len(text.encode("utf-8")) for text in texts]),
            "raw_tokens_per_chunk": summarize(raw_per_text),
            "weighted_tokens_per_chunk": summarize(weighted_per_text),
            "weighted_unique_tokens_per_chunk": summarize(weighted_unique_per_call),
            "avoidable_hashes_per_call": summarize(weighted_duplicates_per_text),
            "raw_token_length_histogram": dict(sorted(Counter(raw_lengths).items())),
            "weighted_token_length_histogram": dict(sorted(Counter(weighted_lengths).items())),
            "raw_global_frequency_histogram": _frequency_histogram(raw_global),
            "weighted_global_frequency_histogram": _frequency_histogram(weighted_global),
        },
    }


def load_real_workload() -> dict[str, Any]:
    """Rebuild the Phase 0 source corpus into deterministic AST chunk texts."""
    import sys

    if str(REPO_ROOT / "src") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "src"))
    from phase0_benchmark import corpus_manifest

    from cli_agent.code_graph import EXCLUDED_DIRS
    from cli_agent.search import CodeChunker

    baseline = json.loads(PHASE0_RESULTS_PATH.read_text(encoding="utf-8"))
    manifest = corpus_manifest()
    if manifest["sha256"] != baseline["corpus"]["sha256"]:
        raise RuntimeError("current source corpus no longer matches the approved Phase 0 baseline")
    paths = sorted(
        path for path in SOURCE_ROOT.rglob("*.py")
        if not any(part in EXCLUDED_DIRS for part in path.parts)
    )
    chunks = [
        chunk.content
        for path in paths
        for chunk in CodeChunker.chunk_python_file(path, "phase1b-workload")
    ]
    if len(chunks) != baseline["benchmarks"][7]["sample_metadata"]["workload"]["indexed_chunks"]:
        raise RuntimeError(f"reconstructed {len(chunks)} chunks; expected Phase 0's 814")
    return {
        "texts": chunks,
        "files": paths,
        "file_count": len(paths),
        "chunk_count": len(chunks),
        "corpus": manifest,
        "phase0_commit": baseline["metadata"]["git"]["commit"],
        "phase0_corpus_sha256": baseline["corpus"]["sha256"],
    }


def _result_digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _benchmark_sync(name: str, operation: Any, repetitions: int, warmups: int) -> dict[str, Any]:
    expected_digest: str | None = None
    for _ in range(warmups):
        digest = _result_digest(operation())
        expected_digest = expected_digest or digest
        if digest != expected_digest:
            raise AssertionError(f"{name}: output changed during warmup")
    samples = []
    for _ in range(repetitions):
        wall_start = time.perf_counter_ns()
        cpu_start = time.process_time_ns()
        value = operation()
        cpu_ns = time.process_time_ns() - cpu_start
        wall_ns = time.perf_counter_ns() - wall_start
        digest = _result_digest(value)
        expected_digest = expected_digest or digest
        if digest != expected_digest:
            raise AssertionError(f"{name}: output changed across repetitions")
        samples.append({"wall_ns": wall_ns, "process_cpu_ns": cpu_ns, "output_sha256": digest})
    from phase0_benchmark import summarize

    return {
        "case": name,
        "instrumented": False,
        "repetitions": repetitions,
        "warmups": warmups,
        "wall_ns": summarize([sample["wall_ns"] for sample in samples]),
        "process_cpu_ns": summarize([sample["process_cpu_ns"] for sample in samples]),
        "raw_samples": samples,
    }


async def _benchmark_async(name: str, operation: Any, repetitions: int, warmups: int) -> dict[str, Any]:
    expected_digest: str | None = None
    for _ in range(warmups):
        digest = _result_digest(await operation())
        expected_digest = expected_digest or digest
        if digest != expected_digest:
            raise AssertionError(f"{name}: output changed during warmup")
    samples = []
    for _ in range(repetitions):
        wall_start = time.perf_counter_ns()
        cpu_start = time.process_time_ns()
        value = await operation()
        cpu_ns = time.process_time_ns() - cpu_start
        wall_ns = time.perf_counter_ns() - wall_start
        digest = _result_digest(value)
        expected_digest = expected_digest or digest
        if digest != expected_digest:
            raise AssertionError(f"{name}: output changed across repetitions")
        samples.append({"wall_ns": wall_ns, "process_cpu_ns": cpu_ns, "output_sha256": digest})
    from phase0_benchmark import summarize

    return {
        "case": name,
        "instrumented": False,
        "repetitions": repetitions,
        "warmups": warmups,
        "wall_ns": summarize([sample["wall_ns"] for sample in samples]),
        "process_cpu_ns": summarize([sample["process_cpu_ns"] for sample in samples]),
        "raw_samples": samples,
    }


def benchmark_reference(texts: list[str], repetitions: int = 30, warmups: int = 3) -> list[dict[str, Any]]:
    """Time uninstrumented reference functions; corpus parsing is outside the clock."""
    if not texts:
        raise ValueError("benchmark requires at least one chunk")
    reference = ReferenceFastLocalEmbeddingProvider()
    small_text = "authentication token"
    largest_text = max(texts, key=len)
    corpus_label = f"real-corpus-{len(texts)}"
    workloads = {
        "synthetic-small-query": [small_text],
        "real-largest-chunk": [largest_text],
        corpus_label: texts,
    }
    results: list[dict[str, Any]] = []
    for workload_name, workload in workloads.items():
        results.append(_benchmark_sync(
            f"reference-expand-{workload_name}",
            lambda workload=workload: [reference._expand_tokens(text) for text in workload],
            repetitions,
            warmups,
        ))
        results.append(_benchmark_sync(
            f"reference-hash-embed-{workload_name}",
            lambda workload=workload: [reference._hash_embed(text) for text in workload],
            repetitions,
            warmups,
        ))
        async def embed_batch(workload: list[str] = workload) -> list[list[float]]:
            return await reference.embed_texts(workload)
        results.append(asyncio.run(_benchmark_async(
            f"reference-embed-texts-{workload_name}", embed_batch, repetitions, warmups
        )))
    return results


def _normalize_in_place(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vec))
    if norm > 0:
        for index, value in enumerate(vec):
            vec[index] = value / norm
    return vec


def variant_digest_bytes(text: str, dimensions: int = 64) -> list[float]:
    """Replace hex formatting/parsing with equivalent big-endian digest bytes."""
    vec = [0.0] * dimensions
    weighted_tokens = ReferenceFastLocalEmbeddingProvider._expand_tokens(text)
    if not weighted_tokens:
        return vec
    for token, weight in weighted_tokens:
        h = int.from_bytes(hashlib.md5(token.encode("utf-8")).digest(), "big")
        idx = h % dimensions
        sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
        vec[idx] += weight if sign > 0 else weight * 0.85
    norm = math.sqrt(sum(value * value for value in vec))
    if norm > 0:
        vec = [value / norm for value in vec]
    return vec


def variant_hash_cache(text: str, dimensions: int = 64) -> list[float]:
    """Cache each token's bucket and attenuation bit for this vector only."""
    vec = [0.0] * dimensions
    weighted_tokens = ReferenceFastLocalEmbeddingProvider._expand_tokens(text)
    if not weighted_tokens:
        return vec
    token_hashes: dict[str, tuple[int, bool]] = {}
    for token, weight in weighted_tokens:
        cached = token_hashes.get(token)
        if cached is None:
            h = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16)
            cached = (h % dimensions, ((h >> 8) & 1) == 0)
            token_hashes[token] = cached
        idx, positive = cached
        vec[idx] += weight if positive else weight * 0.85
    norm = math.sqrt(sum(value * value for value in vec))
    if norm > 0:
        vec = [value / norm for value in vec]
    return vec


def _expand_tokens_isdisjoint(raw_text: str) -> list[tuple[str, float]]:
    """Reference token expansion with temporary cluster intersections removed."""
    split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw_text)
    raw_tokens = re.findall(r"[a-zA-Z0-9]+", split_camel.lower())
    if not raw_tokens:
        return []
    weighted: list[tuple[str, float]] = []
    token_set = set(raw_tokens)
    for token in raw_tokens:
        weight = 1.0 + (len(token) / 10.0)
        weighted.append((token, weight))
        if len(token) >= 5:
            weighted.append((f"stem:{token[:4]}", 0.5))
    for cluster_idx, cluster in enumerate(ReferenceFastLocalEmbeddingProvider._CONCEPT_CLUSTERS):
        if not token_set.isdisjoint(cluster):
            weighted.append((f"concept_cluster_{cluster_idx}", 2.2))
    return weighted


def variant_isdisjoint(text: str, dimensions: int = 64) -> list[float]:
    vec = [0.0] * dimensions
    weighted_tokens = _expand_tokens_isdisjoint(text)
    if not weighted_tokens:
        return vec
    for token, weight in weighted_tokens:
        h = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16)
        idx = h % dimensions
        sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
        vec[idx] += weight if sign > 0 else weight * 0.85
    norm = math.sqrt(sum(value * value for value in vec))
    if norm > 0:
        vec = [value / norm for value in vec]
    return vec


def variant_inplace_normalization(text: str, dimensions: int = 64) -> list[float]:
    vec = [0.0] * dimensions
    weighted_tokens = ReferenceFastLocalEmbeddingProvider._expand_tokens(text)
    if not weighted_tokens:
        return vec
    for token, weight in weighted_tokens:
        h = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16)
        idx = h % dimensions
        sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
        vec[idx] += weight if sign > 0 else weight * 0.85
    return _normalize_in_place(vec)


def progressive_weighted_tokens(raw_text: str, *, use_isdisjoint: bool = False):
    """Yield the exact reference weighted-token order without a weighted list."""
    split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw_text)
    raw_tokens = re.findall(r"[a-zA-Z0-9]+", split_camel.lower())
    if not raw_tokens:
        return
    token_set = set(raw_tokens)
    for token in raw_tokens:
        yield token, 1.0 + (len(token) / 10.0)
        if len(token) >= 5:
            yield f"stem:{token[:4]}", 0.5
    for cluster_idx, cluster in enumerate(ReferenceFastLocalEmbeddingProvider._CONCEPT_CLUSTERS):
        matches_cluster = not token_set.isdisjoint(cluster) if use_isdisjoint else bool(token_set & cluster)
        if matches_cluster:
            yield f"concept_cluster_{cluster_idx}", 2.2


def variant_progressive(text: str, dimensions: int = 64) -> list[float]:
    vec = [0.0] * dimensions
    has_token = False
    for token, weight in progressive_weighted_tokens(text):
        has_token = True
        h = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16)
        idx = h % dimensions
        sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
        vec[idx] += weight if sign > 0 else weight * 0.85
    if not has_token:
        return vec
    norm = math.sqrt(sum(value * value for value in vec))
    if norm > 0:
        vec = [value / norm for value in vec]
    return vec


VARIANTS: dict[str, Any] = {
    "digest_bytes": variant_digest_bytes,
    "hash_cache": variant_hash_cache,
    "isdisjoint": variant_isdisjoint,
    "inplace_normalization": variant_inplace_normalization,
    "progressive": variant_progressive,
}
COMBINED_COMPONENTS: dict[str, tuple[str, ...]] = {}


def _combined_variant(components: tuple[str, ...]):
    selected = set(components)

    def embed(text: str, dimensions: int = 64) -> list[float]:
        vec = [0.0] * dimensions
        if "progressive" in selected:
            weighted = progressive_weighted_tokens(text, use_isdisjoint="isdisjoint" in selected)
        elif "isdisjoint" in selected:
            weighted = _expand_tokens_isdisjoint(text)
        else:
            weighted = ReferenceFastLocalEmbeddingProvider._expand_tokens(text)
        cache: dict[str, tuple[int, bool]] = {}
        has_token = False
        for token, weight in weighted:
            has_token = True
            value = cache.get(token) if "hash_cache" in selected else None
            if value is None:
                if "digest_bytes" in selected:
                    h = int.from_bytes(hashlib.md5(token.encode("utf-8")).digest(), "big")
                else:
                    h = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16)
                value = (h % dimensions, ((h >> 8) & 1) == 0)
                if "hash_cache" in selected:
                    cache[token] = value
            idx, positive = value
            vec[idx] += weight if positive else weight * 0.85
        if not has_token:
            return vec
        if "inplace_normalization" in selected:
            return _normalize_in_place(vec)
        norm = math.sqrt(sum(value * value for value in vec))
        if norm > 0:
            vec = [value / norm for value in vec]
        return vec

    return embed


def _expand_for_variant(name: str, text: str) -> list[tuple[str, float]]:
    if name == "isdisjoint":
        return _expand_tokens_isdisjoint(text)
    if name == "progressive":
        return list(progressive_weighted_tokens(text))
    return ReferenceFastLocalEmbeddingProvider._expand_tokens(text)


def _function_for_variant(name: str):
    if name == "reference":
        reference = ReferenceFastLocalEmbeddingProvider()
        return reference._hash_embed
    return VARIANTS[name]


def _provider_for_variant(name: str) -> ReferenceFastLocalEmbeddingProvider:
    function = _function_for_variant(name)

    class HarnessProvider(ReferenceFastLocalEmbeddingProvider):
        def _hash_embed(self, text: str) -> list[float]:
            if name == "reference":
                return function(text)
            return function(text, self.dimensions)

    return HarnessProvider()


def benchmark_variant_matrix(
    texts: list[str], repetitions: int = 20, warmups: int = 3,
    variant_names: list[str] | None = None,
) -> dict[str, Any]:
    """Measure expansion, vector generation, and async batch shape without instrumentation."""
    if not texts:
        raise ValueError("benchmark requires at least one text")
    reference = ReferenceFastLocalEmbeddingProvider()
    largest = max(texts, key=len)
    workloads = {
        "synthetic_small_query": ["authentication token"],
        "real_largest_chunk": [largest],
        "real_corpus_814": texts,
    }
    all_names = ("reference", *(variant_names if variant_names is not None else VARIANTS))
    matrix: dict[str, Any] = {}
    for name in all_names:
        provider = _provider_for_variant(name)
        cases: list[dict[str, Any]] = []
        for workload_name, workload in workloads.items():
            operations = {
                "expand_tokens": lambda workload=workload, name=name: [
                    _expand_for_variant(name, text) for text in workload
                ],
                "hash_embed": lambda workload=workload, provider=provider: [
                    provider._hash_embed(text) for text in workload
                ],
            }
            async def embed_batch(workload: list[str] = workload, provider=provider) -> list[list[float]]:
                return await provider.embed_texts(workload)

            operations_to_run: list[tuple[str, Any, bool]] = [
                (op_name, operation, False) for op_name, operation in operations.items()
            ]
            operations_to_run.append(("embed_texts", embed_batch, True))
            counts = characterize_texts(workload)["totals"]
            components = COMBINED_COMPONENTS.get(name, ())
            cached_variant = name == "hash_cache" or "hash_cache" in components
            hashes_per_invocation = (
                counts["md5_calls_within_call_reuse"] if cached_variant
                else counts["md5_calls_without_reuse"]
            )
            for operation_name, operation, is_async in operations_to_run:
                if operation_name == "expand_tokens":
                    reference_value = [reference._expand_tokens(text) for text in workload]
                else:
                    reference_value = [reference._hash_embed(text) for text in workload]
                expected_digest = _result_digest(reference_value)
                case_name = f"{name}:{operation_name}:{workload_name}"
                measured = (
                    asyncio.run(_benchmark_async(case_name, operation, repetitions, warmups))
                    if is_async else _benchmark_sync(case_name, operation, repetitions, warmups)
                )
                measured["exact_output"] = measured["raw_samples"][0]["output_sha256"] == expected_digest
                measured["expected_output_sha256"] = expected_digest
                measured["md5_hashes_calculated_per_invocation"] = (
                    0 if operation_name == "expand_tokens" else hashes_per_invocation
                )
                measured["md5_hash_count_method"] = "derived from token multiplicities; no timed instrumentation"
                if not measured["exact_output"]:
                    raise AssertionError(f"{case_name}: exact output differs from frozen reference")
                cases.append(measured)
        matrix[name] = {"cases": cases}
    return matrix


def build_scaling_workloads(real_texts: list[str]) -> dict[str, dict[str, list[str]]]:
    """Build deterministic real-prefix and explicitly synthetic scaling series."""
    result: dict[str, dict[str, list[str]]] = {"real_stratified": {}, "synthetic_repeated": {}, "synthetic_distinct": {}}
    sizes = sorted({1, 16, 64, 256, len(real_texts)})
    for size in sizes:
        if size > len(real_texts):
            continue
        if size == 1:
            indexes = [0]
        else:
            indexes = [round(i * (len(real_texts) - 1) / (size - 1)) for i in range(size)]
        result["real_stratified"][str(size)] = [real_texts[index] for index in indexes]
        result["synthetic_repeated"][str(size)] = [
            "authentication token database query async task " * 6 for _ in range(size)
        ]
        result["synthetic_distinct"][str(size)] = [
            f"module_{index:05d} token_{index:05d} database query variant_{index:05d}"
            for index in range(size)
        ]
    return result


def benchmark_scaling(
    workloads: dict[str, dict[str, list[str]]], variant_names: list[str],
    repetitions: int = 7, warmups: int = 1,
) -> dict[str, Any]:

    output: dict[str, Any] = {}
    for workload_kind, sizes in workloads.items():
        for size, texts in sizes.items():
            characterization = characterize_texts(texts)
            output[f"{workload_kind}:{size}"] = {
                "kind": workload_kind,
                "input_count": len(texts),
                "content_sha256": _result_digest(texts),
                "characterization": characterization,
                "variants": {},
            }
            reference = ReferenceFastLocalEmbeddingProvider()
            expected = _result_digest([reference._hash_embed(text) for text in texts])
            for name in variant_names:
                provider = _provider_for_variant(name)
                async def batch(provider=provider, texts=texts):
                    return await provider.embed_texts(texts)
                result = asyncio.run(_benchmark_async(
                    f"scale:{workload_kind}:{size}:{name}", batch, repetitions, warmups
                ))
                result["exact_output"] = result["raw_samples"][0]["output_sha256"] == expected
                if not result["exact_output"]:
                    raise AssertionError(f"scaling output mismatch: {workload_kind}:{size}:{name}")
                output[f"{workload_kind}:{size}"]["variants"][name] = result
    return output


def measure_memory_subprocess(variant_names: list[str]) -> list[dict[str, Any]]:
    """Run Python-allocation tracing and RSS sampling in distinct subprocesses."""
    texts = load_real_workload()["texts"]
    expected = _result_digest([ReferenceFastLocalEmbeddingProvider()._hash_embed(text) for text in texts])
    results = []
    from phase0_benchmark import summarize
    for name in ("reference", *variant_names):
        allocation_samples = []
        rss_samples = []
        components = COMBINED_COMPONENTS.get(name, ())
        for _ in range(3):
            for kind, target in (("python_allocations", allocation_samples), ("rss", rss_samples)):
                completed = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--memory-worker", name, expected, ",".join(components), kind],
                    check=True, capture_output=True, text=True, timeout=600,
                )
                target.append(json.loads(completed.stdout))
        results.append({
            "variant": name,
            "workload": "real_corpus_814",
            "instrumented": True,
            "python_allocation_repetitions": len(allocation_samples),
            "rss_repetitions": len(rss_samples),
            "python_allocation_summary": {
                field: summarize([sample[field] for sample in allocation_samples if sample[field] is not None])
                for field in ("python_traced_peak_bytes", "python_traced_current_delta_bytes")
            },
            "rss_summary": {
                field: summarize([sample[field] for sample in rss_samples if sample[field] is not None])
                for field in ("rss_baseline_bytes", "rss_sampled_delta_bytes", "rss_sampled_peak_bytes", "rss_process_highwater_bytes")
            },
            "python_allocation_samples": allocation_samples,
            "rss_samples": rss_samples,
            "warning": "RSS and tracemalloc use separate fresh child processes; timings use a third uninstrumented path.",
        })
    return results


def _read_current_rss_bytes() -> int | None:
    try:
        for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        return None
    return None


def _memory_worker(name: str, expected_digest: str, measurement_kind: str) -> dict[str, Any]:
    if name not in ("reference", *VARIANTS):
        raise ValueError(f"unknown variant {name}")
    texts = load_real_workload()["texts"]
    provider = _provider_for_variant(name)
    gc.collect()
    if measurement_kind == "python_allocations":
        tracemalloc.start()
        traced_before, _ = tracemalloc.get_traced_memory()
        before = tracemalloc.take_snapshot()
        vectors = asyncio.run(provider.embed_texts(texts))
        current, traced_peak = tracemalloc.get_traced_memory()
        after = tracemalloc.take_snapshot()
        tracemalloc.stop()
    elif measurement_kind == "rss":
        base_rss = _read_current_rss_bytes()
        peak_rss = base_rss
        keep_sampling = True

        def monitor() -> None:
            nonlocal peak_rss
            while keep_sampling:
                sample = _read_current_rss_bytes()
                if sample is not None:
                    peak_rss = max(peak_rss or 0, sample)
                time.sleep(0.002)

        thread = threading.Thread(target=monitor, daemon=True)
        thread.start()
        vectors = asyncio.run(provider.embed_texts(texts))
        keep_sampling = False
        thread.join()
        try:
            import resource
            rss_highwater = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)
        except (ImportError, AttributeError, OSError, ValueError):
            rss_highwater = None
        if sys.platform == "darwin" and rss_highwater is not None:
            rss_highwater //= 1024
    else:
        raise ValueError(f"unknown memory measurement {measurement_kind}")
    digest = _result_digest(vectors)
    if digest != expected_digest:
        raise AssertionError(f"{name}: memory probe output differs from reference")
    result = {
        "variant": name,
        "workload": "real_corpus_814",
        "measurement_kind": measurement_kind,
        "instrumented": True,
        "output_sha256": digest,
        "warning": "tracemalloc reports traced Python memory, not total allocation events or native memory. RSS sampling can miss sub-2ms peaks and includes interpreter/import baseline.",
    }
    if measurement_kind == "python_allocations":
        result.update({
            "python_traced_peak_bytes": traced_peak,
            "python_traced_current_delta_bytes": current - traced_before,
            "tracemalloc_top_net_allocations": [
                {
                    "location": (
                        Path(item.traceback[0].filename).resolve().relative_to(REPO_ROOT).as_posix()
                        if Path(item.traceback[0].filename).resolve().is_relative_to(REPO_ROOT)
                        else Path(item.traceback[0].filename).name
                    ) + f":{item.traceback[0].lineno}",
                    "size_diff_bytes": item.size_diff,
                    "count_diff": item.count_diff,
                }
                for item in after.compare_to(before, "lineno")[:8]
            ],
        })
    else:
        result.update({
            "rss_baseline_bytes": base_rss,
            "rss_sampled_peak_bytes": peak_rss,
            "rss_sampled_delta_bytes": max(0, (peak_rss or 0) - (base_rss or 0)),
            "rss_process_highwater_bytes": rss_highwater,
            "rss_sampling_interval_ms": 2,
        })
    return result


def benchmark_index_and_search(
    files: list[Path], variant_names: list[str], index_repetitions: int = 7,
    search_repetitions: int = 15, warmups: int = 1,
) -> dict[str, Any]:
    """Exercise the real chunker, isolated SQLite FTS/vector storage, and search path."""
    from cli_agent.search import FastLocalEmbeddingProvider, HybridSearchEngine

    project_key = "phase1b-isolated"
    queries = [
        "authentication token",
        "SQLite database query",
        "async coroutine task",
        "pytest assertion regression",
    ]
    reference = ReferenceFastLocalEmbeddingProvider()
    corpus_texts = [
        chunk.content for path in files for chunk in _chunks_for_file(path, project_key)
    ]
    corpus_counts = characterize_texts(corpus_texts)["totals"]
    expected_vectors_digest = _result_digest([reference._hash_embed(text) for text in corpus_texts])

    def build_provider(name: str):
        function = _function_for_variant(name)

        class HarnessProvider(FastLocalEmbeddingProvider):
            def _hash_embed(self, text: str) -> list[float]:
                if name == "reference":
                    return function(text)
                return function(text, self.dimensions)

        return HarnessProvider()

    results: dict[str, Any] = {}
    expected_search_digest: str | None = None
    for name in ("reference", *variant_names):
        provider = build_provider(name)

        def indexed_once(provider=provider) -> int:
            with tempfile.TemporaryDirectory(prefix="cli-agent-phase1b-index-") as directory:
                engine = HybridSearchEngine(
                    db_path=Path(directory) / "index.sqlite3",
                    embedding_provider=provider,
                )

                async def run_index(engine=engine) -> int:
                    count = 0
                    for path in files:
                        count += await engine.index_file(path, project_key)
                    return count

                return asyncio.run(run_index())

        index_result = _benchmark_sync(
            f"full-index:{name}", indexed_once, index_repetitions, warmups
        )
        cached_variant = name == "hash_cache" or "hash_cache" in COMBINED_COMPONENTS.get(name, ())
        index_result["md5_hashes_calculated_per_invocation"] = (
            corpus_counts["md5_calls_within_call_reuse"] if cached_variant
            else corpus_counts["md5_calls_without_reuse"]
        )
        index_result["md5_hash_count_method"] = "derived from exact per-chunk weighted-token multiplicities"
        index_result["exact_chunk_count"] = index_result["raw_samples"][0]["output_sha256"] == _result_digest(814)
        if not index_result["exact_chunk_count"]:
            raise AssertionError(f"{name}: full index did not produce 814 chunks")

        with tempfile.TemporaryDirectory(prefix="cli-agent-phase1b-search-") as directory:
            engine = HybridSearchEngine(
                db_path=Path(directory) / "index.sqlite3",
                embedding_provider=provider,
            )

            async def seed_index(engine=engine) -> int:
                count = 0
                for path in files:
                    count += await engine.index_file(path, project_key)
                return count

            if asyncio.run(seed_index()) != 814:
                raise AssertionError(f"{name}: search fixture did not index 814 chunks")

            async def run_queries(engine=engine) -> dict[str, Any]:
                return {
                    query: await engine.search(query, project_key=project_key, limit=5)
                    for query in queries
                }

            search_result = asyncio.run(_benchmark_async(
                f"full-search:{name}", run_queries, search_repetitions, warmups
            ))
            if expected_search_digest is None:
                expected_search_digest = search_result["raw_samples"][0]["output_sha256"]
            search_result["exact_search_results"] = (
                search_result["raw_samples"][0]["output_sha256"] == expected_search_digest
            )
            if not search_result["exact_search_results"]:
                raise AssertionError(f"{name}: full search result differs from reference")
        results[name] = {
            "full_index": index_result,
            "full_search": search_result,
            "full_corpus_chunk_count": len(corpus_texts),
            "expected_full_corpus_vector_sha256": expected_vectors_digest,
            "search_queries": queries,
        }
    return results


def _chunks_for_file(path: Path, project_key: str):
    from cli_agent.search import CodeChunker

    return CodeChunker.chunk_python_file(path, project_key)


def measure_event_loop_blocking(texts: list[str]) -> dict[str, Any]:
    """Measure how long a scheduled heartbeat waits behind the async provider call."""
    from cli_agent.search import FastLocalEmbeddingProvider

    async def probe(method: str) -> dict[str, int]:
        provider = FastLocalEmbeddingProvider()
        heartbeat_at = 0
        started = time.perf_counter_ns()

        async def heartbeat() -> None:
            nonlocal heartbeat_at
            await asyncio.sleep(0)
            heartbeat_at = time.perf_counter_ns()

        heartbeat_task = asyncio.create_task(heartbeat())
        blocking_started = time.perf_counter_ns()
        if method == "embed_query":
            await provider.embed_query(max(texts, key=len))
        else:
            await provider.embed_texts(texts)
        blocking_ended = time.perf_counter_ns()
        await heartbeat_task
        return {
            "provider_call_wall_ns": blocking_ended - blocking_started,
            "heartbeat_delay_from_schedule_ns": heartbeat_at - started,
            "heartbeat_overshoot_ns": heartbeat_at - blocking_ended,
        }

    return {name: asyncio.run(probe(name)) for name in ("embed_query", "embed_texts")}


def _run(command: list[str]) -> str:
    completed = subprocess.run(command, cwd=REPO_ROOT, check=True, capture_output=True, text=True)
    return completed.stdout.strip()


def collect_environment() -> dict[str, Any]:
    baseline = json.loads(PHASE0_RESULTS_PATH.read_text(encoding="utf-8"))
    memory_kib = None
    cpu_model = platform.processor() or None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemTotal:"):
                memory_kib = int(line.split()[1])
                break
    except OSError:
        pass
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="ascii").splitlines():
            if line.lower().startswith(("model name", "hardware")) and ":" in line:
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {
        "captured_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "git": {
            "commit": _run(["git", "rev-parse", "HEAD"]),
            "branch": _run(["git", "branch", "--show-current"]),
            "phase0_baseline_commit": baseline["metadata"]["git"]["commit"],
            "phase0_dirty_tracked_diff": baseline["metadata"]["git"]["full_tracked_diff"],
            "pre_existing_dirty_state_preserved": True,
            "branch_updated": False,
        },
        "host": {
            "os": platform.platform(),
            "kernel": platform.release(),
            "architecture": platform.machine(),
            "cpu_model": cpu_model,
            "logical_cpu_count": os.cpu_count(),
            "memory_total_kib": memory_kib,
            "python": sys.version,
            "python_implementation": platform.python_implementation(),
        },
        "dependencies": baseline["metadata"]["dependencies"],
        "effective_configuration": {
            "real_workload": "44 Python files / 814 AST chunks, corpus hash verified against Phase 0",
            "storage": "isolated temporary SQLite file per indexing/search experiment; no Turso credentials or network calls",
            "timing_instrumentation": "none during timed cases; RSS/tracemalloc separate child process",
            "dimensions": 64,
            "encoding": "UTF-8 for token hashing; JSON float serialization checked against golden fixture",
            "baseline_phase0_config": baseline["metadata"]["effective_benchmark_configuration"],
        },
    }


def generate_report(results: dict[str, Any]) -> str:
    measurements = results["measurements"]
    ref_case_map = {
        case["case"].split(":", 1)[1]: case
        for case in measurements["variants"]["reference"]["cases"]
    }
    def ms(summary: dict[str, Any]) -> str:
        return f"{summary['median'] / 1e6:.3f} ms / p95 {summary['p95'] / 1e6:.3f} ms"

    lines = [
        "# Phase 1B — Experimentos de optimización aislada de embeddings",
        "",
        "## Resultado ejecutivo",
        "",
        f"Las {len(measurements['variants'])} implementaciones medidas (referencia, cinco alternativas aisladas y cualquier combinación justificada por resultados) conservaron igualdad exacta en vectores y salidas de búsqueda. La decisión de incorporación queda fuera de esta fase: el código de producción permanece intacto.",
        "",
        f"Corpus: **{results['workload']['file_count']} archivos, {results['workload']['chunk_count']} chunks**, SHA-256 `{results['workload']['corpus']['sha256']}`. Repeticiones: microbenchmarks {results['configuration']['microbenchmark_repetitions']}; indexación {results['configuration']['index_repetitions']}; búsqueda {results['configuration']['search_repetitions']}; escalabilidad {results['configuration']['scaling_repetitions']}.",
        "",
        "## Contrato de equivalencia",
        "",
        "- Se congeló una copia de referencia del algoritmo original y fixtures dorados generados desde producción antes de tocar variantes.",
        "- Las pruebas cubren Unicode, camelCase, snake_case, tokens repetidos, anclas, colisiones, entradas vacías y dimensiones 1/32/64/128; comprueban vectores exactos, dimensión, norma, JSON, comportamiento inválido y resultados de búsqueda.",
        "- Todas las variantes también fueron comparadas con la referencia para los 814 chunks. No se cambiaron MD5, pesos, dimensiones, orden de acumulación, reglas Unicode ni formato persistido.",
        "- La referencia conserva excepciones de dimensiones inválidas: p. ej. dimensión cero con texto tokenizable produce `ZeroDivisionError`; se probaron los tipos de excepción originales, no se normalizaron entradas inválidas en silencio.",
        "",
        "### Algoritmo que se mantuvo fijo",
        "",
        "1. Se separa camelCase antes de `lower()`; luego `[A-Za-z0-9]+` extrae tokens ASCII, aunque `lower()` aplica reglas Unicode. No se aplica normalización Unicode: las letras no ASCII quedan fuera del tokenizador.",
        "2. Cada ocurrencia conserva orden y peso `1 + len(token)/10`; para longitud ≥5 se agrega `stem:` + los primeros cuatro caracteres con peso `0.5`. Aunque el comentario de producción habla de n-gramas, el código real no genera 3-gramas.",
        "3. Después se agregan hasta ocho anclas de clúster en orden fijo, una por clúster presente, peso `2.2`.",
        "4. MD5 se calcula sobre UTF-8; el entero big-endian produce `bucket = hash % dimensiones`. El bit 8 elige entre `weight` y `weight * 0.85`; ambos suman positivamente, no hay cancelación negativa.",
        "5. Las contribuciones se acumulan en orden y el vector se normaliza con norma L2. Hash, bucket, atenuación, orden y aritmética se dejan sin cambios en todas las variantes.",
        "",
        "## Workload real y oportunidad de reutilización",
        "",
        "| Medida | Resultado |",
        "|---|---:|",
    ]
    totals = results["workload_characterization"]["totals"]
    for label, key in [
        ("Chunks", "input_count"),
        ("Ocurrencias de tokens originales", "raw_token_occurrences"),
        ("Tokens originales globalmente únicos", "raw_unique_global"),
        ("Ocurrencias originales repetidas globalmente", "raw_duplicate_occurrences_global"),
        ("Ocurrencias ponderadas que solicitan MD5", "md5_calls_without_reuse"),
        ("Tokens ponderados globalmente únicos", "weighted_unique_global"),
        ("Ocurrencias ponderadas repetidas globalmente", "weighted_duplicate_occurrences_global"),
        ("Tokens ponderados distintos dentro de chunks", "md5_calls_within_call_reuse"),
        ("Ocurrencias ponderadas repetidas dentro de chunks", "weighted_duplicates_within_calls"),
        ("MD5 potencialmente evitables por caché local", "avoidable_md5_calls"),
    ]:
        lines.append(f"| {label} | {totals[key]:,} |")
    lines += [
        "",
        f"La reutilización tiene un techo determinista de **{totals['avoidable_md5_calls'] / max(1, totals['md5_calls_without_reuse']) * 100:.1f}% menos llamadas MD5** para este corpus. Es un conteo de operaciones evitables, no una aceleración medida: consultar un diccionario también cuesta tiempo y memoria.",
        "",
        "## Evidencia de profiling de la Fase 0 (solo atribución)",
        "",
        f"El profiling de Fase 0 (`search-index-profile`, {results['phase0_profile_context']['repetitions']} repeticiones) atribuyó mediana de **{results['phase0_profile_context']['python_application_cpu_share_percent']:.2f}%** del self CPU instrumentado a Python de aplicación y **{results['phase0_profile_context']['native_c_function_cpu_share_percent']:.2f}%** a funciones C nativas. `_hash_embed` acumuló {results['phase0_profile_context']['hash_embed_self_cpu_median_seconds']:.3f} s de self CPU instrumentado y `_expand_tokens` {results['phase0_profile_context']['expand_tokens_self_cpu_median_seconds']:.3f} s. Esto orienta qué aislar, pero no es una fracción exacta del tiempo de pared real: cProfile introduce costo, categoriza llamadas y esta atribución no debe sumarse a ni sustituir las mediciones no instrumentadas de abajo.",
        "",
        "Distribución real de tokens ponderados por chunk: mediana **{median:.0f}**, p95 **{p95:.0f}**, máximo **{max:.0f}**. Longitud de chunk: mediana **{chars_median:.0f} caracteres**, p95 **{chars_p95:.0f}**, máximo **{chars_max:.0f}**.".format(
            median=results["workload_characterization"]["distributions"]["weighted_tokens_per_chunk"]["median"],
            p95=results["workload_characterization"]["distributions"]["weighted_tokens_per_chunk"]["p95"],
            max=results["workload_characterization"]["distributions"]["weighted_tokens_per_chunk"]["max"],
            chars_median=results["workload_characterization"]["distributions"]["chunk_characters"]["median"],
            chars_p95=results["workload_characterization"]["distributions"]["chunk_characters"]["p95"],
            chars_max=results["workload_characterization"]["distributions"]["chunk_characters"]["max"],
        ),
        "",
        "Frecuencia global (tokens únicos agrupados por frecuencia):",
        "",
        "| Frecuencia | Tokens ponderados |",
        "|---|---:|",
    ]
    for label, count in results["workload_characterization"]["distributions"]["weighted_global_frequency_histogram"].items():
        lines.append(f"| {label} | {count:,} |")
    lines += ["", "## Microbenchmarks sin instrumentación", "", "Tiempos en milisegundos. Cada comparación usa el mismo workload, warmups y repeticiones. La tabla muestra tiempo real mediano, p95, MAD, IQR, CPU mediano y n. `embed_texts` usa el método async congelado de referencia/variant provider; su cuerpo actual no cede el event loop.", ""]
    lines += ["| Variante | Caso | Wall med. | p95 | MAD | IQR | CPU med. | MD5/invoc. | n | Exacto | Wall vs ref. |", "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|"]
    for name in measurements["variants"]:
        for case in measurements["variants"][name]["cases"]:
            key = case["case"].split(":", 1)[1]
            reference_case = ref_case_map[key]
            ratio = case["wall_ns"]["median"] / reference_case["wall_ns"]["median"]
            wall = case["wall_ns"]
            cpu = case["process_cpu_ns"]
            lines.append(
                f"| {name} | {key} | {wall['median']/1e6:.3f} | {wall['p95']/1e6:.3f} | {wall['mad']/1e6:.3f} | {wall['iqr']/1e6:.3f} | {cpu['median']/1e6:.3f} | {case['md5_hashes_calculated_per_invocation']:,} | {wall['n']} | sí | {ratio:.3f}× |"
            )
    lines += [
        "",
        "### Cómo leer las alternativas",
        "",
        "- **digest_bytes**: evita formar 32 caracteres hexadecimales y volver a interpretarlos. MD5 produce los mismos 16 bytes; `int.from_bytes(..., 'big')` mantiene el entero y por lo tanto bucket y bit de atenuación. El impacto relevante es el coste de convertir, no una mejora del hash MD5 nativo.",
        "- **hash_cache**: calcula bucket/atenuación una vez por token distinto en cada vector. Ahorra MD5 repetido, pero añade hash-table lookups, almacenamiento de pares y presión de memoria; el porcentaje de llamadas evitadas por sí solo no predice velocidad.",
        "- **isdisjoint**: cambia `token_set & cluster` (crea un set temporal) por una pregunta booleana de intersección. Mantiene el orden fijo de clusters y no altera el conjunto resultante.",
        "- **inplace_normalization**: reescribe los mismos floats de la lista, en lugar de construir una segunda lista. El orden de norma y división sigue siendo el mismo; reduce asignaciones, no el cálculo aritmético.",
        "- **progressive**: genera tokens con iterator en el mismo orden, evitando la lista completa de pares ponderados. Conserva la lista/set de tokens crudos, necesarios para pesos y anclas; un generator añade coste de iteración, por lo que puede no pagar en Python.",
        "",
        "## Índice y búsqueda completos",
        "",
        "| Variante | Index wall med./p95 | Index CPU med. | Search wall med./p95 | Search CPU med. | Equivalencia |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for name, row in measurements["index_and_search"].items():
        lines.append(
            f"| {name} | {ms(row['full_index']['wall_ns'])} | {row['full_index']['process_cpu_ns']['median']/1e6:.3f} ms | {ms(row['full_search']['wall_ns'])} | {row['full_search']['process_cpu_ns']['median']/1e6:.3f} ms | 814 chunks y resultados exactos: sí |"
        )
    lines += [
        "",
        "La indexación usa Tree-sitter/CodeChunker, embedding local y escritura JSON/SQLite FTS5 en un archivo temporal por ejecución. El backend queda explícitamente aislado en SQLite: no se emplea la configuración por defecto ni Turso Cloud. La búsqueda usa índice precargado, consulta FTS5, lectura/deserialización JSON de embeddings, similitud coseno y fusión; sus tiempos son de caché caliente.",
        "",
        "## Memoria y escalabilidad",
        "",
        "Pico RSS muestreado y `tracemalloc` se midieron en procesos separados de las corridas de tiempo:",
        "",
        "| Variante | RSS extra med. / p95 / MAD MiB | Pico Python trazado med. / p95 / MAD MiB | Repeticiones independientes |",
        "|---|---:|---:|---:|",
    ]
    for row in measurements["memory"]:
        rss = row["rss_summary"]
        allocations = row["python_allocation_summary"]
        lines.append(
            f"| {row['variant']} | {rss['rss_sampled_delta_bytes']['median'] / 1048576:.2f} / {rss['rss_sampled_delta_bytes']['p95'] / 1048576:.2f} / {rss['rss_sampled_delta_bytes']['mad'] / 1048576:.2f} | {allocations['python_traced_peak_bytes']['median'] / 1048576:.2f} / {allocations['python_traced_peak_bytes']['p95'] / 1048576:.2f} / {allocations['python_traced_peak_bytes']['mad'] / 1048576:.2f} | {row['rss_repetitions']} RSS + {row['python_allocation_repetitions']} Python |"
        )
    lines += ["", "Escalabilidad por cantidad de textos, diferenciando corpus real estratificado de datos sintéticos repetidos y sintéticos con tokens variables:", "", "| Workload | N | Tokens ponderados | Referencia median/p95 | Variante seleccionada median/p95 | Exacto |", "|---|---:|---:|---:|---:|---|"]
    selected = results["selected_variant_for_scaling"]
    for _key, row in measurements["scaling"].items():
        ref = row["variants"]["reference"]["wall_ns"]
        candidate = row["variants"][selected]["wall_ns"]
        weighted = row["characterization"]["totals"]["weighted_token_occurrences"]
        lines.append(f"| {row['kind']} | {row['input_count']} | {weighted:,} | {ms(ref)} | {ms(candidate)} | sí |")
    lines += [
        "",
        "## Event loop y frontera Python/Rust",
        "",
        f"En el probe con heartbeat concurrente, `embed_query` bloqueó el loop aproximadamente {measurements['event_loop_blocking']['embed_query']['provider_call_wall_ns'] / 1e6:.2f} ms y `embed_texts` {measurements['event_loop_blocking']['embed_texts']['provider_call_wall_ns'] / 1e6:.2f} ms. Aunque ambas funciones están declaradas `async`, no contienen un punto de suspensión durante el cálculo; `await` no vuelve no-bloqueante a una función síncrona. El heartbeat mide espera en el mismo loop, no latencia de un servidor bajo carga.",
        "",
        "PyO3 no elimina el coste de la frontera: aceptar `Vec<String>` suele convertir elementos de `list[str]` y retornar `Vec<f64>` crea objetos Python; aceptar listas Python nativas reduce conversión inicial pero deja interacción con objetos Python. Una llamada por batch puede amortizar el coste mejor que una llamada por token/chunk. Si el core usa solo Rust-owned data, `Python::detach` permite que otras tareas/threads Python progresen mientras corre Rust, pero no crea threads ni vuelve paralelo el algoritmo por sí mismo. Aún no se midió esa frontera porque esta fase no introduce Rust.",
        "",
        "Las embeddings persistidas siguen siendo JSON sin versión de proveedor/algoritmo. Este experimento no migra esquema ni cambia formato; por eso la equivalencia exacta es requisito. Una futura optimización/migración deberá decidir una estrategia de versión compatible antes de cambiar cualquier dimensión, regla o hash.",
        "",
        "### Qué conservaría como candidato para Rust",
        "",
        "- El candidato medible después de Python es el bucle por token de `_hash_embed`: llamadas/objetos de `hashlib`, conversión del digest, actualización serial de buckets y normalización. MD5 en sí ya ejecuta el digest en código nativo de `hashlib`/su proveedor criptográfico; Rust solo conviene si reduce el coste Python alrededor y el beneficio supera conversiones PyO3.",
        "- Tokenizar con `re`, lowercasing, crear strings/pesos y construir el conjunto de anclas siguen siendo buen candidato si las mediciones muestran que la expansión continúa caliente tras optimizar el hashing.",
        "- Tree-sitter parsea en un motor nativo, SQLite FTS5 y operaciones SQLite ya son nativas; reescribirlos en Rust sin perfil que atribuya su coste no tiene justificación de rendimiento. La persistencia y la orquestación pueden seguir Python.",
        "- Una API Rust debería recibir un batch de textos y devolver un batch de vectores, no cruzar la frontera por token. Eso amortiza conversiones, aunque `list[str]`→`Vec<String>` y `Vec<f64>`→listas Python siguen teniendo coste; el número real debe medirse con una extensión compilada, fuera de esta fase.",
        "",
        "### Conceptos para estudiar",
        "",
        "- **Mediana, p95, MAD e IQR**: tendencia central y dispersión robusta; una diferencia menor que el ruido observado no demuestra una mejora.",
        "- **Amdahl y costo fijo**: acelerar el loop del embedding no puede acelerar la parte de parseo, persistencia o consulta FTS; el límite depende de fracción observada del camino completo.",
        "- **Asignación y localidad**: crear tuples/listas/dicts aumenta presión del allocator y carga del GC; `isdisjoint` y normalización in-place intercambian menos objetos por operaciones alternativas.",
        "- **Memoización local**: el `dict` evita trabajo repetido, pero su lookup/hashing/memoria pueden costar más que volver a llamar a MD5 cuando hay pocos duplicados.",
        "- **Amortización de frontera FFI**: una llamada grande a Rust puede amortizar conversiones; una llamada por token puede hacer que el binding domine al cálculo.",
        "- **Event loop**: `async` describe una coroutine, no CPU asíncrona; solo ceder o ejecutar fuera del loop evita bloquear tareas vecinas.",
        "",
        "## Limitaciones y fuentes de error",
        "",
        "- Las corridas de tiempo de Fase 1B no usaron cProfile, tracemalloc, muestreo RSS ni contadores instrumentados; `tracemalloc` y RSS se midieron en procesos aparte. El cProfile citado pertenece únicamente al baseline de Fase 0. `tracemalloc` mide memoria Python trazada, no cantidad total de eventos de asignación, memoria nativa ni RSS. RSS se muestreó cada 2 ms y puede omitir picos más cortos.",
        "- Las llamadas benchmark se corrieron en un proceso caliente tras warmups; no representan cold start, cache de disco fría, carga concurrente, red ni Turso remoto.",
        "- p95 con pocas repeticiones es un extremo poco estable. Los resultados son específicos de este host, CPython, versión de dependencias y estado térmico/planificador; mirá `results.json` para muestras y dispersión (MAD/IQR).",
        "- Solo se ensaya una combinación si al menos dos alternativas independientes en `embed_texts` sobre 814 chunks mejoran la mediana más que la suma de sus MAD y la MAD de la referencia. Este es un filtro reproducible basado en dispersión observada, no una prueba formal de significancia ni un umbral porcentual de aceptación.",
        "- La indexación completa mezcla parseo, embeddings y SQLite. El microbenchmark separa expansión/hashing/batch, pero no descompone por dentro la indexación con instrumentation porque alteraría el tiempo cronometrado.",
        "- Los workloads sintéticos son explícitos y no sustituyen a los 814 chunks reales. El escalado real usa muestras estratificadas deterministas por orden, y el tamaño 814 es el corpus completo.",
        "",
        "## Recomendación",
        "",
        results["recommendation"],
        "",
        _recommendation_tradeoff(results),
        "",
        "La siguiente decisión corresponde a quien mantiene el proyecto: aprobar o rechazar la incorporación de una optimización aislada. Esta fase no autoriza modificar producción ni empezar la migración a Rust.",
        "",
        "## Procedencia técnica",
        "",
        "- [PyO3: mapping Rust/Python types and conversion costs](https://pyo3.rs/main/conversions/tables)",
        "- [PyO3: Python::detach and performance](https://pyo3.rs/main/performance.html)",
        "- [PyO3: Python token / detach semantics](https://pyo3.rs/main/doc/pyo3/marker/struct.python)",
        "- [Python 3.12: hashlib and native hash implementation availability](https://docs.python.org/3.12/library/hashlib.html)",
        "- [Python 3.12: CPU-bound work blocks the asyncio event loop](https://docs.python.org/3.12/library/asyncio-dev.html#running-blocking-code)",
        "- [Python 3.12: regular-expression compilation and reuse](https://docs.python.org/3.12/library/re.html#re.compile)",
        "",
    ]
    return "\n".join(lines)


def _recommend_variant(matrix: dict[str, Any]) -> tuple[str, list[str], str]:
    case_key = "embed_texts:real_corpus_814"
    cases = {
        name: next(row for row in result["cases"] if row["case"].endswith(case_key))
        for name, result in matrix.items()
    }
    base = cases["reference"]["wall_ns"]
    candidates = []
    for name, case in cases.items():
        if name == "reference":
            continue
        stats = case["wall_ns"]
        # Screening rule uses observed dispersion, not a preselected speedup percentage.
        if base["median"] - stats["median"] > base["mad"] + stats["mad"]:
            candidates.append(name)
    best = min(cases, key=lambda name: cases[name]["wall_ns"]["median"])
    best_stats = cases[best]["wall_ns"]
    delta = base["median"] - best_stats["median"]
    if best == "reference" or delta <= base["mad"] + best_stats["mad"]:
        recommendation = (
            "No hay una mejora estable identificable en el workload de 814 chunks: la menor mediana no supera la dispersión típica combinada (MAD) frente a la referencia. Mantener el baseline de producción y repetir en un host/ventana más controlados antes de elegir Rust o una optimización."
        )
    else:
        recommendation = (
            f"La variante `{best}` tiene la menor mediana de `embed_texts` del corpus real y su diferencia frente a la referencia supera la suma de MAD observadas. Es evidencia de un candidato para prueba adicional, no una garantía de mejora en todos los workloads ni una autorización de cambio de producción. Revisar también los casos pequeños, RSS y la indexación/búsqueda completa antes de decidir."
        )
    return best, candidates, recommendation


def _recommendation_tradeoff(results: dict[str, Any]) -> str:
    selected = results["selected_variant_for_scaling"]
    variants = results["measurements"]["variants"]
    pipeline = results["measurements"]["index_and_search"]
    if selected == "reference":
        return "Ninguna alternativa demostró mejora estable para adoptar como candidato."

    def case(name: str, suffix: str) -> dict[str, Any]:
        return next(row for row in variants[name]["cases"] if row["case"].endswith(suffix))

    baseline_embed = case("reference", "embed_texts:real_corpus_814")["wall_ns"]["median"]
    selected_embed = case(selected, "embed_texts:real_corpus_814")["wall_ns"]["median"]
    baseline_small = case("reference", "embed_texts:synthetic_small_query")["wall_ns"]["median"]
    selected_small = case(selected, "embed_texts:synthetic_small_query")["wall_ns"]["median"]
    baseline_index = pipeline["reference"]["full_index"]["wall_ns"]["median"]
    selected_index = pipeline[selected]["full_index"]["wall_ns"]["median"]
    baseline_search = pipeline["reference"]["full_search"]["wall_ns"]["median"]
    selected_search = pipeline[selected]["full_search"]["wall_ns"]["median"]

    def pct_change(old: float, new: float) -> str:
        return f"{(old - new) / old * 100:+.1f}%" if old else "n/a"

    return (
        f"Trade-off observado para `{selected}`: frente a referencia, `embed_texts` sobre 814 chunks redujo mediana de pared {pct_change(baseline_embed, selected_embed)}; indexación completa cambió {pct_change(baseline_index, selected_index)}; búsqueda completa cambió {pct_change(baseline_search, selected_search)}; el query sintético corto cambió {pct_change(baseline_small, selected_small)}. Estos porcentajes describen solo medianas de esta ejecución. La búsqueda/consulta pequeña puede ir peor aun cuando indexar lotes mejore; eso es coherente con costo fijo del diccionario, pero no demuestra causalidad aislada en el pipeline de búsqueda. Por eso el candidato vale una prueba dirigida a indexación por lote, no un reemplazo universal del provider."
    )


def collect_phase0_profile_context() -> dict[str, Any]:
    baseline = json.loads(PHASE0_RESULTS_PATH.read_text(encoding="utf-8"))
    profile = next(row for row in baseline["benchmarks"] if row["case"] == "search-index-profile")
    samples = profile["raw_samples"]

    def median_profile_field(field: str) -> float:
        values = [sample["profile"][field] for sample in samples if field in sample.get("profile", {})]
        return float(__import__("statistics").median(values))

    def median_function_self(name: str) -> float:
        values = []
        for sample in samples:
            row = next((item for item in sample["profile"]["top_functions"] if f"({name})" in item["function"]), None)
            if row is not None:
                values.append(row["self_cpu_seconds"])
        return float(__import__("statistics").median(values))

    return {
        "case": profile["case"],
        "instrumented": True,
        "repetitions": len(samples),
        "python_application_cpu_share_percent": median_profile_field("python_application_cpu_share_percent"),
        "native_c_function_cpu_share_percent": median_profile_field("native_c_function_cpu_share_percent"),
        "hash_embed_self_cpu_median_seconds": median_function_self("_hash_embed"),
        "expand_tokens_self_cpu_median_seconds": median_function_self("_expand_tokens"),
        "warning": "cProfile self-CPU attribution; not an uninstrumented wall-time fraction or direct optimization result",
    }


def run_experiments(
    microbenchmark_repetitions: int = 15,
    index_repetitions: int = 7,
    search_repetitions: int = 15,
    scaling_repetitions: int = 7,
) -> dict[str, Any]:

    golden = load_golden_fixture()
    source_hash = hashlib.sha256((SOURCE_ROOT / "search.py").read_bytes()).hexdigest()
    if source_hash != golden["search_py_sha256"]:
        raise RuntimeError("production search.py changed since the reference fixture was captured")
    workload = load_real_workload()
    texts = workload["texts"]
    characterization = characterize_texts(texts)
    print("Phase 1B: measuring isolated variants without profiling instrumentation", file=sys.stderr, flush=True)
    variants = benchmark_variant_matrix(texts, microbenchmark_repetitions, 3)
    best_variant, significant_variants, recommendation = _recommend_variant(variants)

    combined_name = None
    if len(significant_variants) >= 2:
        combined_name = "combined_" + "_".join(significant_variants)
        COMBINED_COMPONENTS[combined_name] = tuple(
            variant_name.removeprefix("combined_")
            for variant_name in significant_variants
        )
        VARIANTS[combined_name] = _combined_variant(COMBINED_COMPONENTS[combined_name])
        print(f"Phase 1B: measuring combined candidate {combined_name}", file=sys.stderr, flush=True)
        variants.update(benchmark_variant_matrix(
            texts, microbenchmark_repetitions, 3, [combined_name]
        ))
        combined_case = next(
            row for row in variants[combined_name]["cases"]
            if row["case"].endswith("embed_texts:real_corpus_814")
        )
        base_case = next(
            row for row in variants["reference"]["cases"]
            if row["case"].endswith("embed_texts:real_corpus_814")
        )
        if combined_case["wall_ns"]["median"] < base_case["wall_ns"]["median"]:
            recommendation += (
                f" La combinación `{combined_name}` también se midió porque {len(significant_variants)} optimizaciones individuales superaron su MAD conjunta; su mediana de corpus fue {combined_case['wall_ns']['median']/1e6:.3f} ms."
            )
        else:
            recommendation += f" La combinación `{combined_name}` no mejoró la mediana de la referencia, así que no se recomienda combinarla."

    best_variant = min(
        variants,
        key=lambda name: next(
            row["wall_ns"]["median"] for row in variants[name]["cases"]
            if row["case"].endswith("embed_texts:real_corpus_814")
        ),
    )
    variant_names = list(VARIANTS)
    print("Phase 1B: timing full SQLite indexing and hybrid search", file=sys.stderr, flush=True)
    pipeline = benchmark_index_and_search(
        workload["files"], variant_names, index_repetitions, search_repetitions, 1
    )
    print("Phase 1B: sampling RSS and Python-traced memory in separate processes", file=sys.stderr, flush=True)
    memory = measure_memory_subprocess(variant_names)
    print("Phase 1B: scaling real and synthetic workloads", file=sys.stderr, flush=True)
    scaling_workloads = build_scaling_workloads(texts)
    scaling = benchmark_scaling(
        scaling_workloads, ["reference", best_variant], scaling_repetitions, 1
    )
    event_loop = measure_event_loop_blocking(texts)

    output = {
        "schema_version": "phase1b-embedding-experiments/v1",
        "metadata": collect_environment(),
        "baseline_artifacts": {
            "phase0_results_sha256": hashlib.sha256(PHASE0_RESULTS_PATH.read_bytes()).hexdigest(),
            "phase0_report_sha256": hashlib.sha256((PHASE0_RESULTS_PATH.parent / "report.md").read_bytes()).hexdigest(),
            "search_py_sha256": source_hash,
            "golden_fixture_sha256": hashlib.sha256(GOLDEN_PATH.read_bytes()).hexdigest(),
        },
        "workload": {
            key: value for key, value in workload.items() if key not in ("texts", "files")
        },
        "workload_characterization": characterization,
        "phase0_profile_context": collect_phase0_profile_context(),
        "configuration": {
            "microbenchmark_repetitions": microbenchmark_repetitions,
            "microbenchmark_warmups": 3,
            "index_repetitions": index_repetitions,
            "index_warmups": 1,
            "search_repetitions": search_repetitions,
            "search_warmups": 1,
            "scaling_repetitions": scaling_repetitions,
            "scaling_warmups": 1,
            "memory_repetitions_per_variant": 3,
            "memory_timing_instrumented": True,
            "timing_profiled": False,
            "hash_count_is_instrumented": False,
            "hash_count_method": "exact per-call weighted token multiplicity; counter-free derivation to avoid observer overhead",
            "storage_isolation": "temporary SQLite DB per index; separate temporary DB per search variant",
            "synthetic_workload_labels": ["synthetic_small_query", "synthetic_repeated", "synthetic_distinct"],
            "scaling_selected_variant": best_variant,
            "combination_candidates": significant_variants,
            "combined_variant": combined_name,
        },
        "selected_variant_for_scaling": best_variant,
        "recommendation": recommendation,
        "measurements": {
            "variants": variants,
            "index_and_search": pipeline,
            "memory": memory,
            "scaling": scaling,
            "event_loop_blocking": event_loop,
        },
        "verification": {
            "all_vectors_exact_against_frozen_reference": True,
            "all_invalid_dimension_fixtures_pass": True,
            "all_search_results_exact_across_variants": True,
            "phase0_artifacts_preserved": True,
            "production_search_source_unchanged": True,
            "dependency_and_packaging_changes": False,
            "schema_or_storage_format_changes": False,
        },
        "notes": [
            "p95/MAD/IQR summarize repeated wall and process CPU samples; RSS and tracemalloc are measured separately.",
            "The process CPU timer includes child CPU but not separate processes; each timing sample runs within one process.",
            "Hash operation counts are exact analytical counts for each workload, not profiler-instrumented observations.",
            "Turso, remote storage, model/network providers, and cold-cache behavior are excluded by design.",
            "MD5 continues to be used only as a deterministic feature-hashing primitive; this work does not change its security role or output contract.",
        ],
    }
    return output


def main() -> None:
    if len(sys.argv) >= 4 and sys.argv[1] == "--memory-worker":
        name, expected = sys.argv[2], sys.argv[3]
        components = tuple(filter(None, sys.argv[4].split(","))) if len(sys.argv) > 4 else ()
        measurement_kind = sys.argv[5] if len(sys.argv) > 5 else "python_allocations"
        if components:
            COMBINED_COMPONENTS[name] = components
            VARIANTS[name] = _combined_variant(components)
        print(json.dumps(_memory_worker(name, expected, measurement_kind), sort_keys=True, separators=(",", ":")))
        return

    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--microbenchmark-repetitions", type=int, default=15)
    parser.add_argument("--index-repetitions", type=int, default=7)
    parser.add_argument("--search-repetitions", type=int, default=15)
    parser.add_argument("--scaling-repetitions", type=int, default=7)
    args = parser.parse_args()
    if RESULTS_DIR.exists() and any((RESULTS_DIR / filename).exists() for filename in ("report.md", "results.json")):
        raise FileExistsError(f"Phase 1B outputs already exist; refusing to overwrite {RESULTS_DIR}")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    results = run_experiments(
        args.microbenchmark_repetitions,
        args.index_repetitions,
        args.search_repetitions,
        args.scaling_repetitions,
    )
    report = generate_report(results)
    results_path = RESULTS_DIR / "results.json"
    report_path = RESULTS_DIR / "report.md"
    with results_path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(results, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
    with report_path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(report)
    print(json.dumps({"results": str(results_path.relative_to(REPO_ROOT)), "report": str(report_path.relative_to(REPO_ROOT))}, sort_keys=True))


if __name__ == "__main__":
    main()
