"""Memory-guarded, reproducible embedding and full-index scale experiments."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import random
import select
import shutil
import sqlite3
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
PHASE0_RESULTS = REPO_ROOT / "artifacts/performance/phase0/results.json"
DIMENSIONS = 64
SCALE_SIZES = (814, 1_000, 5_000, 10_000, 50_000)
BASE_SEED = 0x2D20_2611
MAX_RSS_BYTES = 384 * 1024 * 1024
MAX_CASE_WALL_SECONDS = 600
MAX_RUN_WALL_SECONDS = 1_800
MIN_AVAILABLE_BYTES = 512 * 1024 * 1024
MIN_AVAILABLE_LARGE_BYTES = 512 * 1024 * 1024
MAX_CASE_SCRATCH_BYTES = 512 * 1024 * 1024
POLL_SECONDS = 0.05
EMBEDDING_VARIANTS = (
    "python_original",
    "python_hash_cache",
    "prototype_a_batch",
    "prototype_b_batch",
    "phase2d_dispatch_batch",
)
INDEX_VARIANTS = ("python_original", "prototype_b_batch", "phase2d_dispatch_batch")


def _add_import_paths() -> None:
    for path in (
        REPO_ROOT / "scripts/performance",
        REPO_ROOT / "src",
        EXPERIMENT_ROOT / "bench",
    ):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))


def make_replicated_real_texts(real_texts: list[str], size: int) -> list[str]:
    if size < 0:
        raise ValueError("size cannot be negative")
    if size and not real_texts:
        raise ValueError("real_texts must not be empty for a non-empty workload")
    return [real_texts[index % len(real_texts)] for index in range(size)]


def _fit_pattern(pattern: str, length: int) -> str:
    if length <= 0:
        return ""
    if not pattern:
        raise ValueError("pattern must not be empty")
    repeats = math.ceil(length / len(pattern))
    return (pattern * repeats)[:length]


def make_synthetic_texts(real_texts: list[str], *, size: int, mode: str, seed: int) -> list[str]:
    """Create length-matched synthetic text with controlled token reuse and Unicode."""
    if mode not in {"repeated", "distinct"}:
        raise ValueError("mode must be 'repeated' or 'distinct'")
    if size < 0:
        raise ValueError("size cannot be negative")
    if size and not real_texts:
        raise ValueError("real_texts must not be empty for a non-empty workload")

    rng = random.Random(seed)
    unicode_tail = " café cafe\u0301 Ελληνικά кириллица العربية 東京 🙂 "
    repeated_pattern = unicode_tail + "authentication token database query async task pytest "
    texts: list[str] = []
    for index in range(size):
        target_length = len(real_texts[index % len(real_texts)])
        if mode == "repeated":
            pattern = repeated_pattern
        else:
            serial = index * 1_000_003 + rng.randrange(1_000_000)
            pattern = (
                unicode_tail
                + f"module{serial:09d} authToken{serial:09d} databaseQuery{serial:09d} "
                f"feature{serial:09d} request{serial:09d}"
            )
        texts.append(_fit_pattern(pattern, target_length))
    return texts


def hash_texts(texts: list[str]) -> str:
    digest = hashlib.sha256()
    for text in texts:
        encoded = text.encode("utf-8")
        digest.update(struct.pack(">Q", len(encoded)))
        digest.update(encoded)
    return digest.hexdigest()


def _percentile(values: list[int], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(fraction * len(ordered)) - 1)
    return ordered[index]


def describe_texts(texts: list[str], *, dimensions: int = DIMENSIONS) -> dict[str, Any]:
    _add_import_paths()
    from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider, _raw_tokens

    raw_count = 0
    weighted_count = 0
    unique_within_calls = 0
    weighted_frequency: Counter[str] = Counter()
    char_lengths: list[int] = []
    byte_lengths: list[int] = []
    categories: Counter[str] = Counter()
    non_ascii_points: Counter[str] = Counter()
    unique_texts: set[str] = set()
    reference = ReferenceFastLocalEmbeddingProvider(dimensions=dimensions)

    for text in texts:
        char_lengths.append(len(text))
        encoded_length = len(text.encode("utf-8"))
        byte_lengths.append(encoded_length)
        unique_texts.add(text)
        raw = _raw_tokens(text)
        weighted = reference._expand_tokens(text)
        raw_count += len(raw)
        weighted_count += len(weighted)
        unique_within_calls += len({token for token, _weight in weighted})
        weighted_frequency.update(token for token, _weight in weighted)
        for character in text:
            if ord(character) > 127:
                categories[unicodedata.category(character)] += 1
                non_ascii_points[character] += 1

    weighted_occurrences = sum(weighted_frequency.values())
    return {
        "input_count": len(texts),
        "unique_text_count": len(unique_texts),
        "duplicate_text_occurrences": len(texts) - len(unique_texts),
        "dimensions": dimensions,
        "input_sha256": hash_texts(texts),
        "characters": {
            "total": sum(char_lengths),
            "min": min(char_lengths, default=0),
            "median": statistics.median(char_lengths) if char_lengths else 0,
            "p95_nearest_rank": _percentile(char_lengths, 0.95),
            "max": max(char_lengths, default=0),
        },
        "utf8_bytes": {
            "total": sum(byte_lengths),
            "min": min(byte_lengths, default=0),
            "median": statistics.median(byte_lengths) if byte_lengths else 0,
            "p95_nearest_rank": _percentile(byte_lengths, 0.95),
            "max": max(byte_lengths, default=0),
        },
        "tokens": {
            "raw_occurrences": raw_count,
            "weighted_occurrences": weighted_occurrences,
            "weighted_unique_global": len(weighted_frequency),
            "weighted_duplicate_occurrences_global": weighted_occurrences - len(weighted_frequency),
            "weighted_unique_within_calls": unique_within_calls,
            "within_call_hash_reuse_opportunity": weighted_occurrences - unique_within_calls,
            "top_weighted_tokens": sorted(
                weighted_frequency.items(), key=lambda item: (-item[1], item[0])
            )[:20],
        },
        "unicode": {
            "non_ascii_codepoints": sum(non_ascii_points.values()),
            "unique_non_ascii_codepoints": len(non_ascii_points),
            "category_counts": dict(sorted(categories.items())),
            "sample_codepoints": [
                f"U+{ord(character):04X}" for character in sorted(non_ascii_points, key=ord)[:32]
            ],
            "unicode_database": unicodedata.unidata_version,
        },
    }


def write_text_workload(path: Path, texts: list[str]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(texts, stream, ensure_ascii=True, separators=(",", ":"))
    return path.stat().st_size


def write_synthetic_index_files(
    texts: list[str], output_dir: Path, *, max_functions_per_file: int = 200
) -> list[Path]:
    """Create deterministic Python files whose module/functions yield one chunk each."""
    if max_functions_per_file < 1:
        raise ValueError("max_functions_per_file must be positive")
    output_dir.mkdir(parents=True, exist_ok=True)
    items_per_file = max_functions_per_file + 1  # one module preamble plus functions
    paths: list[Path] = []
    cursor = 0
    function_serial = 0
    while cursor < len(texts):
        group = texts[cursor : cursor + items_per_file]
        file_path = output_dir / f"module_{len(paths):05d}.py"
        lines = [f"module_payload_{len(paths)} = {group[0]!r}\n\n"]
        for text in group[1:]:
            lines.append(f"def chunk_{function_serial:07d}():\n")
            lines.append(f"    payload_{function_serial:07d} = {text!r}\n")
            lines.append(f"    return payload_{function_serial:07d}\n\n")
            function_serial += 1
        file_path.write_text("".join(lines), encoding="utf-8", newline="\n")
        paths.append(file_path)
        cursor += len(group)
    return paths


def randomized_orders(variants: tuple[str, ...], repetitions: int, seed: int) -> list[list[str]]:
    if not variants or len(set(variants)) != len(variants):
        raise ValueError("variants must be non-empty and unique")
    if repetitions < 1:
        raise ValueError("repetitions must be positive")
    rng = random.Random(seed)
    orders: list[list[str]] = []
    for _ in range(repetitions):
        order = list(variants)
        rng.shuffle(order)
        orders.append(order)
    return orders


def summarize_samples(values: list[int]) -> dict[str, int | float | None]:
    if not values:
        return {"n": 0, "median": None, "p95_nearest_rank": None, "mad": None, "iqr": None}
    ordered = sorted(values)
    median = statistics.median(ordered)
    deviations = sorted(abs(value - median) for value in ordered)

    def quantile(fraction: float) -> float:
        position = (len(ordered) - 1) * fraction
        lower = math.floor(position)
        upper = math.ceil(position)
        if lower == upper:
            return float(ordered[lower])
        part = position - lower
        return ordered[lower] * (1 - part) + ordered[upper] * part

    p95 = ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]
    return {
        "n": len(ordered),
        "median": median,
        "p95_nearest_rank": p95,
        "mad": statistics.median(deviations),
        "q1": quantile(0.25),
        "q3": quantile(0.75),
        "iqr": quantile(0.75) - quantile(0.25),
        "min": ordered[0],
        "max": ordered[-1],
    }


def _available_memory_bytes() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        return None
    return None


def _rss_bytes(pid: int) -> int | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="ascii").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        return None
    return None


def resource_preflight(
    *, size: int, available_memory: int | None, free_disk: int | None
) -> tuple[bool, str | None]:
    required_memory = MIN_AVAILABLE_LARGE_BYTES if size >= 50_000 else MIN_AVAILABLE_BYTES
    if available_memory is None:
        return False, "MemAvailable could not be read; memory safety preflight unavailable"
    if available_memory < required_memory:
        return False, f"available memory below {required_memory} bytes"
    if free_disk is None or free_disk < MAX_CASE_SCRATCH_BYTES:
        return False, "temporary filesystem has less than the per-case scratch reserve"
    return True, None


def _result_digest(value: Any) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def run_optional_command(*command: str) -> str | None:
    """Return successful command output, or None when optional tooling is absent."""
    try:
        result = subprocess.run(
            list(command), cwd=REPO_ROOT, capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _vector_bits_digest(vectors: list[list[float]]) -> str:
    digest = hashlib.sha256()
    for vector in vectors:
        digest.update(struct.pack(">Q", len(vector)))
        for value in vector:
            digest.update(struct.pack(">d", value))
    return digest.hexdigest()


def _load_native_and_python() -> dict[str, Any]:
    _add_import_paths()
    import phase2b_native
    import phase2c_native
    from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider, variant_hash_cache
    from phase2d_compat_dispatch import Phase2DDispatcher

    return {
        "phase2b_native": phase2b_native,
        "phase2c_native": phase2c_native,
        "ReferenceFastLocalEmbeddingProvider": ReferenceFastLocalEmbeddingProvider,
        "variant_hash_cache": variant_hash_cache,
        "Phase2DDispatcher": Phase2DDispatcher,
    }


def _embed_texts(
    variant: str,
    texts: list[str],
    dimensions: int,
    *,
    modules: dict[str, Any] | None = None,
    reference: Any | None = None,
    dispatcher: Any | None = None,
) -> list[list[float]]:
    modules = modules or _load_native_and_python()
    reference = reference or modules["ReferenceFastLocalEmbeddingProvider"](dimensions=dimensions)
    if variant == "python_original":
        return [reference._hash_embed(text) for text in texts]
    if variant == "python_hash_cache":
        return [modules["variant_hash_cache"](text, dimensions) for text in texts]
    if variant == "prototype_a_batch":
        expanded = [reference._expand_tokens(text) for text in texts]
        return modules["phase2b_native"].embed_expanded_batch(expanded, dimensions)
    if variant == "prototype_b_batch":
        return modules["phase2c_native"].embed_texts(texts, dimensions)
    if variant == "phase2d_dispatch_batch":
        dispatcher = dispatcher or modules["Phase2DDispatcher"](
            native_module=modules["phase2c_native"]
        )
        return dispatcher.embed_texts(texts, dimensions)
    raise ValueError(f"unsupported embedding variant: {variant}")


def _prepare_index_operation(*, variant: str, expected_count: int) -> Any:
    _add_import_paths()
    from cli_agent.search import FastLocalEmbeddingProvider, HybridSearchEngine
    from cli_agent.storage.sqlite import SQLiteEngine

    modules = _load_native_and_python()

    class HarnessProvider(FastLocalEmbeddingProvider):
        def __init__(self) -> None:
            super().__init__(dimensions=DIMENSIONS)
            self._reference = modules["ReferenceFastLocalEmbeddingProvider"](dimensions=DIMENSIONS)
            self._dispatcher = modules["Phase2DDispatcher"](native_module=modules["phase2c_native"])

        async def embed_query(self, text: str) -> list[float]:
            return _embed_texts(
                variant,
                [text],
                self.dimensions,
                modules=modules,
                reference=self._reference,
                dispatcher=self._dispatcher,
            )[0]

        async def embed_texts(self, texts: list[str]) -> list[list[float]]:
            return _embed_texts(
                variant,
                texts,
                self.dimensions,
                modules=modules,
                reference=self._reference,
                dispatcher=self._dispatcher,
            )

    provider = HarnessProvider()

    def operation(files: list[Path]) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="phase2d-index-db-") as directory:
            db_path = Path(directory) / "index.sqlite3"
            engine = HybridSearchEngine(
                db_path=db_path,
                storage_engine=SQLiteEngine(db_path),
                embedding_provider=provider,
            )

            async def index_all() -> int:
                count = 0
                for file_path in files:
                    count += await engine.index_file(file_path, "phase2d-scale")
                return count

            count = asyncio.run(index_all())
            with sqlite3.connect(db_path) as connection:
                rows = connection.execute(
                    """SELECT id, project_key, file_path, symbol_name, symbol_type,
                              start_line, end_line, content, embedding
                       FROM code_chunks ORDER BY id"""
                ).fetchall()
            if count != expected_count or len(rows) != expected_count:
                raise AssertionError(
                    f"expected {expected_count} indexed chunks; engine={count}, rows={len(rows)}"
                )
            return {
                "input_count": expected_count,
                "persisted_row_count": len(rows),
                "output_sha256": _result_digest(rows),
                "embedding_json_sha256": _result_digest([row[-1] for row in rows]),
                "database_bytes": db_path.stat().st_size if db_path.exists() else 0,
            }

    return operation


def _worker(spec_path: Path) -> int:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    mode = spec["mode"]
    variant = spec["variant"]
    warmup_digest = None

    if mode == "embedding":
        texts = json.loads(Path(spec["texts_path"]).read_text(encoding="utf-8"))
        modules = _load_native_and_python()
        dimensions = int(spec["dimensions"])
        reference = modules["ReferenceFastLocalEmbeddingProvider"](dimensions=dimensions)
        dispatcher = modules["Phase2DDispatcher"](native_module=modules["phase2c_native"])

        def operation() -> Any:
            return _embed_texts(
                variant,
                texts,
                dimensions,
                modules=modules,
                reference=reference,
                dispatcher=dispatcher,
            )

        if spec.get("warmup", False):
            warmup_digest = _vector_bits_digest(operation())
    elif mode == "indexing":
        files = [Path(path) for path in spec["files"]]
        index_operation = _prepare_index_operation(
            variant=variant, expected_count=int(spec["expected_count"])
        )

        def operation() -> Any:
            return index_operation(files)

    else:
        raise ValueError(f"unknown worker mode: {mode}")

    baseline_rss = _rss_bytes(os.getpid())
    print(
        "READY "
        + json.dumps({"rss_before_operation_bytes": baseline_rss, "warmup_sha256": warmup_digest}),
        flush=True,
    )
    if sys.stdin.readline().strip() != "GO":
        raise RuntimeError("parent did not release the worker")

    wall_start = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    result = operation()
    cpu_ns = time.process_time_ns() - cpu_start
    wall_ns = time.perf_counter_ns() - wall_start
    if mode == "embedding":
        output = {
            "input_count": len(texts),
            "output_sha256": _vector_bits_digest(result),
        }
    else:
        output = result
    output.update(
        {
            "wall_ns": wall_ns,
            "process_cpu_ns": cpu_ns,
            "warmup_sha256": warmup_digest,
        }
    )
    print("RESULT " + json.dumps(output, sort_keys=True, allow_nan=False), flush=True)
    return 0


def measure_worker(
    spec: dict[str, Any],
    *,
    scratch_dir: Path,
    max_wall_seconds: int = MAX_CASE_WALL_SECONDS,
    max_rss_bytes: int = MAX_RSS_BYTES,
) -> dict[str, Any]:
    """Measure one isolated worker, sampling RSS and enforcing wall/RSS stops."""
    spec_path = scratch_dir / f"worker-{time.monotonic_ns()}.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=True), encoding="utf-8")
    command = [sys.executable, str(Path(__file__).resolve()), "--worker", str(spec_path)]
    stderr_file = tempfile.TemporaryFile(mode="w+b")
    process = subprocess.Popen(
        command,
        cwd=REPO_ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=stderr_file,
        text=True,
        bufsize=1,
    )
    started = time.monotonic()
    ready: dict[str, Any] | None = None
    rss_before: int | None = None
    peak_warmup = 0
    peak_operation = 0
    limit_reason: str | None = None

    while ready is None and process.poll() is None:
        rss = _rss_bytes(process.pid)
        if rss is not None:
            peak_warmup = max(peak_warmup, rss)
            if rss > max_rss_bytes:
                limit_reason = f"worker RSS exceeded {max_rss_bytes} bytes before timing"
                break
        if time.monotonic() - started > max_wall_seconds:
            limit_reason = f"worker exceeded {max_wall_seconds} second case limit before timing"
            break
        readable, _, _ = select.select([process.stdout], [], [], POLL_SECONDS)
        if readable:
            line = process.stdout.readline()
            if line.startswith("READY "):
                ready = json.loads(line[6:])
                rss_before = ready.get("rss_before_operation_bytes")
                if rss_before is None:
                    limit_reason = "worker RSS baseline unavailable"
                else:
                    peak_warmup = max(peak_warmup, int(rss_before))
                    if int(rss_before) > max_rss_bytes:
                        limit_reason = f"worker RSS exceeded {max_rss_bytes} bytes before timing"

    if ready is not None and limit_reason is None:
        peak_operation = rss_before or 0
        assert process.stdin is not None
        process.stdin.write("GO\n")
        process.stdin.flush()
        while process.poll() is None:
            rss = _rss_bytes(process.pid)
            if rss is not None:
                peak_operation = max(peak_operation, rss)
                if rss > max_rss_bytes:
                    limit_reason = f"worker RSS exceeded {max_rss_bytes} bytes during operation"
                    break
            if time.monotonic() - started > max_wall_seconds:
                limit_reason = f"worker exceeded {max_wall_seconds} second case limit"
                break
            time.sleep(POLL_SECONDS)

    if limit_reason is not None and process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()

    stdout_tail = process.stdout.read() if process.stdout else ""
    stderr_file.seek(0)
    stderr_tail = stderr_file.read()[-8192:].decode("utf-8", errors="replace")
    stderr_file.close()
    spec_path.unlink(missing_ok=True)

    result_line = next(
        (line[7:] for line in stdout_tail.splitlines() if line.startswith("RESULT ")),
        None,
    )
    if result_line is not None and process.returncode == 0 and limit_reason is None:
        result = json.loads(result_line)
        result.update(
            {
                "status": "ok",
                "rss_before_operation_bytes": rss_before,
                "rss_peak_operation_bytes": peak_operation,
                "rss_delta_operation_bytes": max(0, peak_operation - (rss_before or 0)),
                "rss_peak_before_operation_bytes": peak_warmup,
                "wall_limit_seconds": max_wall_seconds,
                "rss_limit_bytes": max_rss_bytes,
            }
        )
        return result

    return {
        "status": "resource_limit" if limit_reason else "worker_error",
        "reason": limit_reason or f"worker exit status {process.returncode}",
        "stderr_tail": stderr_tail,
        "stdout_tail": stdout_tail[-4000:],
        "rss_before_operation_bytes": rss_before,
        "rss_peak_operation_bytes": peak_operation,
        "rss_peak_before_operation_bytes": peak_warmup,
        "wall_limit_seconds": max_wall_seconds,
        "rss_limit_bytes": max_rss_bytes,
    }


def _sample_summary(samples: list[dict[str, Any]], input_count: int) -> dict[str, Any]:
    successful = [sample for sample in samples if sample.get("status") == "ok"]
    wall = summarize_samples([int(sample["wall_ns"]) for sample in successful])
    cpu = summarize_samples([int(sample["process_cpu_ns"]) for sample in successful])
    rss_delta = summarize_samples(
        [int(sample["rss_delta_operation_bytes"]) for sample in successful]
    )
    rss_peak = summarize_samples([int(sample["rss_peak_operation_bytes"]) for sample in successful])
    median_ns = wall["median"]
    return {
        "successful_samples": len(successful),
        "failed_samples": len(samples) - len(successful),
        "wall_ns": wall,
        "process_cpu_ns": cpu,
        "rss_delta_operation_bytes": rss_delta,
        "rss_peak_operation_bytes": rss_peak,
        "throughput_inputs_per_second_at_median": (
            input_count * 1_000_000_000 / median_ns if median_ns else None
        ),
        "raw_samples": samples,
    }


def _seed_for(label: str) -> int:
    return BASE_SEED ^ int(hashlib.sha256(label.encode("utf-8")).hexdigest()[:8], 16)


def _environment(real_workload: dict[str, Any]) -> dict[str, Any]:
    from phase2b_methodology import snapshot_environment

    git_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )
    git_status = subprocess.run(
        ["git", "status", "--porcelain=v1"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    lock_path = EXPERIMENT_ROOT / "Cargo.lock"
    rustc_version = run_optional_command("rustc", "--version")
    return {
        "commit": git_commit.stdout.strip() if git_commit.returncode == 0 else None,
        "branch": subprocess.run(
            ["git", "branch", "--show-current"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip(),
        "dirty_status_sha256": hashlib.sha256(
            (git_status.stdout if git_status.returncode == 0 else "unknown").encode("utf-8")
        ).hexdigest(),
        "dirty_path_count": len(
            (git_status.stdout if git_status.returncode == 0 else "").splitlines()
        ),
        "python": {
            "version": sys.version,
            "executable_basename": Path(sys.executable).name,
            "unicode_database": unicodedata.unidata_version,
        },
        "rustc": rustc_version,
        "rust_toolchain_in_current_shell": "available" if rustc_version else "unavailable",
        "cargo_lock_sha256": hashlib.sha256(lock_path.read_bytes()).hexdigest()
        if lock_path.exists()
        else None,
        "os": platform.platform(),
        "architecture": platform.machine(),
        "cpu_model": platform.processor() or None,
        "logical_cpu_count": os.cpu_count(),
        "memory_available_at_start_bytes": _available_memory_bytes(),
        "disk_available_at_start_bytes": shutil.disk_usage(tempfile.gettempdir()).free,
        "load_frequency_thermal": snapshot_environment(),
        "real_corpus_sha256": real_workload["corpus"]["sha256"],
        "real_corpus_files": real_workload["file_count"],
        "real_corpus_chunks": real_workload["chunk_count"],
        "phase0_commit": real_workload["phase0_commit"],
    }


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def parse_scale_sizes(value: str) -> tuple[int, ...]:
    """Parse a comma-separated, unique subset of the supported workload sizes."""
    try:
        sizes = tuple(int(part.strip()) for part in value.split(","))
    except ValueError as error:
        raise ValueError("sizes must be comma-separated integers") from error
    if not sizes or any(not part.strip() for part in value.split(",")):
        raise ValueError("sizes must not be empty")
    if len(set(sizes)) != len(sizes):
        raise ValueError("duplicate scale sizes are not allowed")
    unsupported = [size for size in sizes if size not in SCALE_SIZES]
    if unsupported:
        raise ValueError(f"unsupported scale size(s): {unsupported}; choose from {SCALE_SIZES}")
    return sizes


def parse_case_names(
    value: str | None, *, section: str, sizes: tuple[int, ...]
) -> tuple[str, ...] | None:
    if value is None:
        return None
    available: set[str] = set()
    if section in {"all", "embedding"}:
        if 814 in sizes:
            available.add("real_corpus_814")
        for size in sizes:
            if size > 814:
                available.add(f"replicated_real_{size}")
            available.update({f"synthetic_repeated_{size}", f"synthetic_distinct_{size}"})
    if section in {"all", "indexing"}:
        for size in sizes:
            available.add("real_corpus_814" if size == 814 else f"synthetic_index_{size}")
    cases = tuple(part.strip() for part in value.split(","))
    if not cases or any(not case for case in cases):
        raise ValueError("cases must not be empty")
    if len(set(cases)) != len(cases):
        raise ValueError("duplicate case names are not allowed")
    unsupported = [case for case in cases if case not in available]
    if unsupported:
        raise ValueError(f"case(s) not available for this section and sizes: {unsupported}")
    return cases


def merge_named_result(
    results: list[dict[str, Any]], result: dict[str, Any]
) -> list[dict[str, Any]]:
    """Replace one named scenario in place, preserving all other history."""
    merged = list(results)
    for index, existing in enumerate(merged):
        if existing.get("name") == result.get("name"):
            merged[index] = result
            return merged
    merged.append(result)
    return merged


def scenario_is_complete(scenario: dict[str, Any]) -> bool:
    """Return true only when samples finish and any available reference parity holds."""
    variants = scenario.get("variants")
    if not variants:
        return False
    expected = scenario.get("expected_python_output_sha256")
    parity_key = "matches_python_original_bitwise"
    if "expected_python_persisted_sha256" in scenario:
        expected = scenario["expected_python_persisted_sha256"]
        parity_key = "matches_python_persisted_rows"
    for variant in variants.values():
        if variant.get("successful_samples", 0) == 0 or variant.get("failed_samples", 0) != 0:
            return False
        if expected is not None and variant.get(parity_key) is not True:
            return False
    return True


def _embedding_scenarios(real_texts: list[str]):
    yield "real_corpus_814", "real", 814, list(real_texts)
    for size in SCALE_SIZES:
        if size > len(real_texts):
            replicated = make_replicated_real_texts(real_texts, size)
            yield f"replicated_real_{size}", "replicated_real", size, replicated
        for mode in ("repeated", "distinct"):
            texts = make_synthetic_texts(
                real_texts, size=size, mode=mode, seed=_seed_for(f"synthetic-{mode}-{size}")
            )
            yield f"synthetic_{mode}_{size}", f"synthetic_{mode}", size, texts


def _embedding_variants(name: str, size: int) -> tuple[str, ...]:
    if size < 50_000 or name == "replicated_real_50000":
        return EMBEDDING_VARIANTS
    return ("python_original", "prototype_b_batch", "phase2d_dispatch_batch")


def _repetitions_for(size: int) -> int:
    return {814: 5, 1_000: 5, 5_000: 4, 10_000: 3, 50_000: 1}[size]


def _run_embedding_scenario(
    *,
    name: str,
    kind: str,
    texts: list[str],
    scratch_dir: Path,
    deadline: float,
) -> dict[str, Any]:
    size = len(texts)
    metadata = describe_texts(texts, dimensions=DIMENSIONS)
    case_dir = scratch_dir / name
    input_path = case_dir / "texts.json"
    input_bytes = write_text_workload(input_path, texts)
    if input_bytes > MAX_CASE_SCRATCH_BYTES:
        return {
            "name": name,
            "kind": kind,
            "metadata": metadata,
            "status": "skipped_scratch_limit",
            "reason": f"serialized workload exceeds {MAX_CASE_SCRATCH_BYTES} bytes",
        }
    texts.clear()
    del texts

    variants = _embedding_variants(name, size)
    repetitions = _repetitions_for(size)
    warmup = size <= 10_000
    seed = _seed_for(name)
    orders = randomized_orders(variants, repetitions, seed)
    samples = {variant: [] for variant in variants}
    aborted: set[str] = set()
    for block_index, order in enumerate(orders):
        for variant in order:
            if variant in aborted:
                samples[variant].append(
                    {
                        "status": "skipped_after_resource_limit",
                        "reason": "larger/equal case already exceeded guard",
                    }
                )
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                samples[variant].append({"status": "skipped_total_wall_limit"})
                continue
            available = _available_memory_bytes()
            disk_free = shutil.disk_usage(scratch_dir).free
            preflight_ok, preflight_reason = resource_preflight(
                size=size, available_memory=available, free_disk=disk_free
            )
            if not preflight_ok:
                samples[variant].append({"status": "skipped_preflight", "reason": preflight_reason})
                aborted.add(variant)
                continue
            result = measure_worker(
                {
                    "mode": "embedding",
                    "variant": variant,
                    "texts_path": str(input_path),
                    "dimensions": DIMENSIONS,
                    "warmup": warmup,
                },
                scratch_dir=scratch_dir,
                max_wall_seconds=min(MAX_CASE_WALL_SECONDS, int(remaining)),
            )
            result["block_index"] = block_index
            result["order"] = list(order)
            samples[variant].append(result)
            if result["status"] == "resource_limit":
                aborted.add(variant)

    successful_by_variant = {
        variant: [item for item in values if item.get("status") == "ok"]
        for variant, values in samples.items()
    }
    python_samples = successful_by_variant.get("python_original", [])
    expected = python_samples[0]["output_sha256"] if python_samples else None
    variant_summaries: dict[str, Any] = {}
    for variant, values in samples.items():
        success_values = successful_by_variant[variant]
        checksums = {sample["output_sha256"] for sample in success_values}
        variant_summaries[variant] = _sample_summary(values, size)
        variant_summaries[variant]["matches_python_original_bitwise"] = (
            bool(success_values) and expected is not None and checksums == {expected}
        )
        variant_summaries[variant]["unique_output_checksums"] = sorted(checksums)

    outcome = {
        "name": name,
        "kind": kind,
        "data_generation": {
            "rule": (
                "exact Phase 0 real chunk sequence"
                if kind == "real"
                else "cycle through original 814 real chunks in source order"
                if kind == "replicated_real"
                else "synthetic strings length-matched to real chunk order; token mode controls reuse/diversity; Unicode prefix is deterministic"
            ),
            "seed": (
                _seed_for(f"synthetic-{kind.removeprefix('synthetic_')}-{size}")
                if kind.startswith("synthetic_")
                else None
            ),
        },
        "metadata": metadata,
        "serialized_input_bytes": input_bytes,
        "dimensions": DIMENSIONS,
        "timing_repetitions": repetitions,
        "warmup_operations": 1 if warmup else 0,
        "random_seed": seed,
        "randomized_orders": orders,
        "expected_python_output_sha256": expected,
        "all_successful_variants_match_python_bitwise": expected is not None
        and all(
            variant_summaries[variant]["successful_samples"] > 0
            and variant_summaries[variant]["matches_python_original_bitwise"]
            for variant in variants
        ),
        "variants": variant_summaries,
        "timing_method": "fresh child process; child perf_counter_ns/process_time_ns; parent RSS watchdog; imports/input/warmup excluded",
    }
    shutil.rmtree(case_dir, ignore_errors=True)
    return outcome


def _index_scenario_sources(
    name: str,
    real_workload: dict[str, Any],
    real_texts: list[str],
    scratch_dir: Path,
) -> tuple[list[Path], str, dict[str, Any]]:
    if name == "real_corpus_814":
        files = list(real_workload["files"])
        metadata = {
            "kind": "real_source_corpus",
            "input_count": real_workload["chunk_count"],
            "source_file_count": len(files),
            "source_corpus_sha256": real_workload["corpus"]["sha256"],
            "dimensions": DIMENSIONS,
        }
        return files, "real", metadata

    size = int(name.removeprefix("synthetic_index_"))
    texts = make_synthetic_texts(
        real_texts, size=size, mode="distinct", seed=_seed_for(f"synthetic-distinct-{size}")
    )
    text_metadata = describe_texts(texts)
    source_dir = scratch_dir / f"index_sources_{size}"
    files = write_synthetic_index_files(texts, source_dir)
    actual_source_bytes = sum(path.stat().st_size for path in files)
    source_hasher = hashlib.sha256()
    for path in files:
        data = path.read_bytes()
        source_hasher.update(path.name.encode("utf-8") + b"\0")
        source_hasher.update(struct.pack(">Q", len(data)))
        source_hasher.update(data)
    metadata = {
        "kind": "synthetic_python_code",
        "input_count": size,
        "generation_seed": _seed_for(f"synthetic-distinct-{size}"),
        "source_file_count": len(files),
        "source_bytes": actual_source_bytes,
        "source_sha256": source_hasher.hexdigest(),
        "text_workload": text_metadata,
        "module_preamble_chunks_included": True,
        "chunk_count_expected": size,
        "dimensions": DIMENSIONS,
    }
    del texts
    return files, "synthetic_python_code", metadata


def _run_index_scenario(
    *,
    name: str,
    files: list[Path],
    kind: str,
    metadata: dict[str, Any],
    expected_count: int,
    scratch_dir: Path,
    deadline: float,
) -> dict[str, Any]:
    size = expected_count
    if size == 814:
        repetitions = 3
        variants = INDEX_VARIANTS
    elif size <= 1_000:
        repetitions = 3
        variants = INDEX_VARIANTS
    elif size <= 10_000:
        repetitions = 2
        variants = INDEX_VARIANTS
    else:
        repetitions = 1
        variants = ("prototype_b_batch",)
    seed = _seed_for(f"index-{name}")
    orders = randomized_orders(variants, repetitions, seed)
    samples = {variant: [] for variant in variants}
    aborted: set[str] = set()
    for block_index, order in enumerate(orders):
        for variant in order:
            if variant in aborted:
                samples[variant].append({"status": "skipped_after_resource_limit"})
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                samples[variant].append({"status": "skipped_total_wall_limit"})
                continue
            preflight_ok, reason = resource_preflight(
                size=size,
                available_memory=_available_memory_bytes(),
                free_disk=shutil.disk_usage(scratch_dir).free,
            )
            if not preflight_ok:
                samples[variant].append({"status": "skipped_preflight", "reason": reason})
                aborted.add(variant)
                continue
            result = measure_worker(
                {
                    "mode": "indexing",
                    "variant": variant,
                    "files": [str(path) for path in files],
                    "expected_count": expected_count,
                },
                scratch_dir=scratch_dir,
                max_wall_seconds=min(MAX_CASE_WALL_SECONDS, int(remaining)),
            )
            result["block_index"] = block_index
            result["order"] = list(order)
            samples[variant].append(result)
            if result["status"] == "resource_limit":
                aborted.add(variant)

    successful = {
        variant: [item for item in values if item.get("status") == "ok"]
        for variant, values in samples.items()
    }
    baseline = successful.get("python_original", [])
    expected_hash = baseline[0]["output_sha256"] if baseline else None
    summaries: dict[str, Any] = {}
    for variant, values in samples.items():
        valid = successful[variant]
        checksums = {sample["output_sha256"] for sample in valid}
        summaries[variant] = _sample_summary(values, expected_count)
        summaries[variant]["matches_python_persisted_rows"] = (
            bool(valid) and expected_hash is not None and checksums == {expected_hash}
        )
        summaries[variant]["unique_persisted_row_checksums"] = sorted(checksums)

    return {
        "name": name,
        "kind": kind,
        "metadata": metadata,
        "expected_chunk_count": expected_count,
        "timing_repetitions": repetitions,
        "warmup_operations": 0,
        "random_seed": seed,
        "randomized_orders": orders,
        "expected_python_persisted_sha256": expected_hash,
        "all_successful_variants_match_python_persisted_rows": expected_hash is not None
        and all(
            summaries[variant]["successful_samples"] > 0
            and summaries[variant]["matches_python_persisted_rows"]
            for variant in variants
        ),
        "variants": summaries,
        "timing_method": "fresh child process; complete HybridSearchEngine index_file path, isolated SQLite, child timers, parent RSS watchdog; no warmup",
    }


def _phase2c_archival_hashes() -> dict[str, str | None]:
    names = ("report.md", "results.json", "learning.md")
    phase2c = REPO_ROOT / "artifacts/performance/phase2c"
    return {
        name: hashlib.sha256((phase2c / name).read_bytes()).hexdigest()
        if (phase2c / name).is_file()
        else None
        for name in names
    }


def _scenario_map(scenarios: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {scenario["name"]: scenario for scenario in scenarios}


def _expected_embedding_names(sizes: tuple[int, ...]) -> set[str]:
    names = {"real_corpus_814"} if 814 in sizes else set()
    for size in sizes:
        if size > 814:
            names.add(f"replicated_real_{size}")
        names.update({f"synthetic_repeated_{size}", f"synthetic_distinct_{size}"})
    return names


def _record_error(result: dict[str, Any], case: str, status: str, **details: Any) -> None:
    result["errors_and_skips"] = [
        item for item in result["errors_and_skips"] if item.get("case") != case
    ]
    result["errors_and_skips"].append({"case": case, "status": status, **details})


def _clear_error(result: dict[str, Any], case: str) -> None:
    result["errors_and_skips"] = [
        item for item in result["errors_and_skips"] if item.get("case") != case
    ]


def _update_completion(result: dict[str, Any]) -> None:
    embeddings = _scenario_map(result["embedding_scaling"])
    indexes = _scenario_map(result["full_index_scaling"])
    result["completed_scopes"] = {
        f"embedding:{size}": all(
            name in embeddings and scenario_is_complete(embeddings[name])
            for name in _expected_embedding_names((size,))
        )
        for size in SCALE_SIZES
    }
    for size in SCALE_SIZES:
        name = "real_corpus_814" if size == 814 else f"synthetic_index_{size}"
        result["completed_scopes"][f"indexing:{size}"] = name in indexes and scenario_is_complete(
            indexes[name]
        )
    expected_embedding_names = _expected_embedding_names(SCALE_SIZES)
    expected_index_names = {
        "real_corpus_814",
        *(f"synthetic_index_{size}" for size in SCALE_SIZES if size != 814),
    }
    complete = (
        all(
            name in embeddings and scenario_is_complete(embeddings[name])
            for name in expected_embedding_names
        )
        and all(
            name in indexes and scenario_is_complete(indexes[name]) for name in expected_index_names
        )
        and not result["errors_and_skips"]
        and result.get("historical_phase2c_artifacts_unchanged", False)
    )
    result["status"] = "complete" if complete else "partial"


def run_phase2d(
    output_path: Path,
    *,
    section: str = "all",
    sizes: tuple[int, ...] = SCALE_SIZES,
    cases: tuple[str, ...] | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    _add_import_paths()
    from phase1b_hash_embed import load_real_workload

    if section not in {"all", "embedding", "indexing"}:
        raise ValueError(f"unsupported section: {section}")
    if not sizes or any(size not in SCALE_SIZES for size in sizes):
        raise ValueError(f"sizes must be a non-empty subset of {SCALE_SIZES}")
    if len(set(sizes)) != len(sizes):
        raise ValueError("duplicate scale sizes are not allowed")
    if cases is not None and any(
        case not in (parse_case_names(",".join(cases), section=section, sizes=sizes) or ())
        for case in cases
    ):
        raise ValueError("case selection is invalid for this section and sizes")

    real_workload = load_real_workload()
    real_texts = list(real_workload["texts"])
    metadata = _environment(real_workload)
    start_wall = time.monotonic()
    deadline = start_wall + MAX_RUN_WALL_SECONDS
    scratch_parent = Path(tempfile.gettempdir())

    if resume:
        if not output_path.is_file():
            raise ValueError(f"cannot resume; output does not exist: {output_path}")
        result = json.loads(output_path.read_text(encoding="utf-8"))
        if result.get("schema") != "cli-agent-phase2d-scalability/v1":
            raise ValueError("cannot resume a results file with an unsupported schema")
        if result.get("metadata", {}).get("real_corpus_sha256") != metadata["real_corpus_sha256"]:
            raise ValueError("cannot resume with a different real corpus hash")
        result.setdefault("embedding_scaling", [])
        result.setdefault("full_index_scaling", [])
        result.setdefault("errors_and_skips", [])
        result.setdefault("runs", [])
    else:
        result = {
            "schema": "cli-agent-phase2d-scalability/v1",
            "started_at_utc": datetime.now(UTC).isoformat(),
            "status": "partial",
            "metadata": metadata,
            "limits": {
                "max_rss_bytes_per_child": MAX_RSS_BYTES,
                "max_wall_seconds_per_child": MAX_CASE_WALL_SECONDS,
                "max_total_wall_seconds_per_command": MAX_RUN_WALL_SECONDS,
                "minimum_available_memory_bytes": MIN_AVAILABLE_BYTES,
                "minimum_available_memory_large_case_bytes": MIN_AVAILABLE_LARGE_BYTES,
                "max_scratch_bytes_per_case": MAX_CASE_SCRATCH_BYTES,
                "temporary_location": "system temporary directory; no benchmark database/input is kept in the worktree",
                "rss_sampling_interval_seconds": POLL_SECONDS,
                "rss_measurement": "Linux /proc/<pid>/status VmRSS sampled by parent; brief peaks between polls may be missed",
            },
            "methodology": {
                "dimensions": DIMENSIONS,
                "random_seed_base": BASE_SEED,
                "timing_blocks": "seeded randomized interleaving; a fresh worker process per variant/sample",
                "embedding_warmups": "one unmeasured full-workload warmup through 10,000; none at 50,000",
                "index_warmups": 0,
                "p95": "nearest-rank; n=1 or n=2 is descriptive, not a reliable tail estimate",
                "mad": "median absolute deviation from sample median",
                "iqr": "linearly interpolated Q3 minus Q1",
                "checksums": "SHA-256 over length-prefixed f64 bit patterns; full-index checksum covers ordered persisted rows",
                "profiling": "No cProfile/tracemalloc runs are mixed into timed samples; RSS parent watchdog is used only as a safety guard and memory observation.",
            },
            "historical_phase2c_artifact_sha256_before": _phase2c_archival_hashes(),
            "embedding_scaling": [],
            "full_index_scaling": [],
            "errors_and_skips": [],
            "runs": [],
        }

    result["runs"].append(
        {
            "started_at_utc": datetime.now(UTC).isoformat(),
            "section": section,
            "sizes": list(sizes),
            "cases": list(cases) if cases is not None else None,
        }
    )
    result["historical_phase2c_artifact_sha256_before"] = _phase2c_archival_hashes()

    def checkpoint() -> None:
        result["updated_at_utc"] = datetime.now(UTC).isoformat()
        _update_completion(result)
        _write_json_atomic(output_path, result)

    checkpoint()
    with tempfile.TemporaryDirectory(prefix="phase2d-scale-") as directory:
        scratch = Path(directory)
        if section in {"all", "embedding"}:
            for name, kind, size, texts in _embedding_scenarios(real_texts):
                if size not in sizes:
                    continue
                if cases is not None and name not in cases:
                    continue
                previous = _scenario_map(result["embedding_scaling"]).get(name)
                if previous is not None and scenario_is_complete(previous):
                    continue
                if time.monotonic() >= deadline:
                    _record_error(result, name, "skipped_total_wall_limit")
                    checkpoint()
                    continue
                allowed, reason = resource_preflight(
                    size=size,
                    available_memory=_available_memory_bytes(),
                    free_disk=shutil.disk_usage(scratch_parent).free,
                )
                if not allowed:
                    _record_error(result, name, "skipped_preflight", reason=reason)
                    checkpoint()
                    continue
                outcome = _run_embedding_scenario(
                    name=name, kind=kind, texts=texts, scratch_dir=scratch, deadline=deadline
                )
                result["embedding_scaling"] = merge_named_result(
                    result["embedding_scaling"], outcome
                )
                _clear_error(result, name)
                checkpoint()

        if section in {"all", "indexing"}:
            for size in sizes:
                name = "real_corpus_814" if size == 814 else f"synthetic_index_{size}"
                if cases is not None and name not in cases:
                    continue
                previous = _scenario_map(result["full_index_scaling"]).get(name)
                if previous is not None and scenario_is_complete(previous):
                    continue
                if time.monotonic() >= deadline:
                    _record_error(result, name, "skipped_total_wall_limit")
                    checkpoint()
                    continue
                allowed, reason = resource_preflight(
                    size=size,
                    available_memory=_available_memory_bytes(),
                    free_disk=shutil.disk_usage(scratch_parent).free,
                )
                if not allowed:
                    _record_error(result, name, "skipped_preflight", reason=reason)
                    checkpoint()
                    continue
                try:
                    files, kind, source_metadata = _index_scenario_sources(
                        name, real_workload, real_texts, scratch
                    )
                except Exception as error:
                    _record_error(result, name, "fixture_generation_error", error=repr(error))
                    checkpoint()
                    continue
                if sum(path.stat().st_size for path in files) > MAX_CASE_SCRATCH_BYTES:
                    _record_error(result, name, "skipped_scratch_limit")
                    checkpoint()
                    continue
                outcome = _run_index_scenario(
                    name=name,
                    files=files,
                    kind=kind,
                    metadata=source_metadata,
                    expected_count=size,
                    scratch_dir=scratch,
                    deadline=deadline,
                )
                result["full_index_scaling"] = merge_named_result(
                    result["full_index_scaling"], outcome
                )
                _clear_error(result, name)
                checkpoint()
                if size != 814:
                    shutil.rmtree(scratch / f"index_sources_{size}", ignore_errors=True)

    result["historical_phase2c_artifact_sha256_after"] = _phase2c_archival_hashes()
    result["historical_phase2c_artifacts_unchanged"] = (
        result["historical_phase2c_artifact_sha256_before"]
        == result["historical_phase2c_artifact_sha256_after"]
    )
    result["elapsed_wall_seconds_last_segment"] = time.monotonic() - start_wall
    result["finished_at_utc"] = datetime.now(UTC).isoformat()
    checkpoint()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "artifacts/performance/phase2d/results.json",
    )
    parser.add_argument("--section", choices=("all", "embedding", "indexing"), default="all")
    parser.add_argument(
        "--sizes",
        default=",".join(str(size) for size in SCALE_SIZES),
        help="comma-separated supported workload sizes, for example 814,1000",
    )
    parser.add_argument("--cases", help="comma-separated scenario names for short segments")
    parser.add_argument("--resume", action="store_true", help="resume an existing results file")
    arguments = parser.parse_args()
    if arguments.worker:
        raise SystemExit(_worker(arguments.worker))
    try:
        sizes = parse_scale_sizes(arguments.sizes)
        cases = parse_case_names(arguments.cases, section=arguments.section, sizes=sizes)
        result = run_phase2d(
            arguments.output.resolve(),
            section=arguments.section,
            sizes=sizes,
            cases=cases,
            resume=arguments.resume,
        )
    except ValueError as error:
        parser.error(str(error))
    print(
        json.dumps(
            {
                "status": result["status"],
                "elapsed_wall_seconds": result.get("elapsed_wall_seconds_last_segment"),
                "embedding_scenarios": len(result["embedding_scaling"]),
                "full_index_scenarios": len(result["full_index_scaling"]),
                "skips_or_errors": len(result["errors_and_skips"]),
                "output": arguments.output.as_posix(),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
