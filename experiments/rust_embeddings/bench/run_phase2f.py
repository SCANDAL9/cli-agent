#!/usr/bin/env python3
"""Reproducible, resource-guarded Phase 2F streaming experiment runner."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.metadata
import inspect
import json
import math
import os
import platform
import random
import resource
import sqlite3
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unicodedata
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
ARTIFACT_DIR = REPO_ROOT / "artifacts" / "performance" / "phase2f"
SOURCE_ROOT = REPO_ROOT / "src" / "cli_agent"
SEED = 0x2F20_2611
DIMENSIONS = 64
QUEUE_CAPACITY = 2
MAX_RSS_BYTES = 384 * 1024 * 1024
MAX_CASE_WALL_NS = 600 * 1_000_000_000
MAX_RUN_WALL_NS = 1_800 * 1_000_000_000
MIN_AVAILABLE_BYTES = 512 * 1024 * 1024
MAX_SCRATCH_BYTES = 512 * 1024 * 1024
MICROBATCH_ITEMS = (32, 64, 128, 256, 512)
SCALE_COUNTS = (1_000, 5_000, 10_000, 50_000)

sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(EXPERIMENT_ROOT / "bench"))
sys.path.insert(0, str(EXPERIMENT_ROOT / "phase2e"))

import phase2f_streaming as streaming  # noqa: E402

from cli_agent.search import FastLocalEmbeddingProvider  # noqa: E402


class PeakRSS:
    """Sample one process RSS; worker threads share this process address space."""

    def __init__(self, interval_seconds: float = 0.01) -> None:
        self.interval_seconds = interval_seconds
        self.peak_bytes = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @staticmethod
    def current_bytes() -> int:
        try:
            for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
        except OSError:
            return 0
        return 0

    @staticmethod
    def high_water_bytes() -> int | None:
        try:
            for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
        except (OSError, ValueError):
            return None
        return None

    def _sample(self) -> None:
        while not self._stop.is_set():
            self.peak_bytes = max(self.peak_bytes, self.current_bytes())
            self._stop.wait(self.interval_seconds)

    def __enter__(self) -> PeakRSS:
        self.peak_bytes = self.current_bytes()
        self._thread = threading.Thread(target=self._sample, name="phase2f-rss", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        self.peak_bytes = max(self.peak_bytes, self.current_bytes())


def _available_memory_bytes() -> int | None:
    snapshot = _memory_snapshot()
    return snapshot["effective_available_bytes"]


def _memory_snapshot() -> dict[str, int | None]:
    host_available: int | None = None
    host_total: int | None = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            key, value = line.split(":", 1)
            if key == "MemAvailable":
                host_available = int(value.strip().split()[0]) * 1024
            elif key == "MemTotal":
                host_total = int(value.strip().split()[0]) * 1024
    except (OSError, ValueError):
        pass

    cgroup_limit: int | None = None
    cgroup_current: int | None = None
    try:
        limit_text = Path("/sys/fs/cgroup/memory.max").read_text(encoding="ascii").strip()
        current_text = Path("/sys/fs/cgroup/memory.current").read_text(encoding="ascii").strip()
        if limit_text != "max":
            cgroup_limit = int(limit_text)
        cgroup_current = int(current_text)
    except (OSError, ValueError):
        pass
    if cgroup_limit is None:
        try:
            limit = int(
                Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")
                .read_text(encoding="ascii")
                .strip()
            )
            current = int(
                Path("/sys/fs/cgroup/memory/memory.usage_in_bytes")
                .read_text(encoding="ascii")
                .strip()
            )
            if limit < (1 << 60):
                cgroup_limit = limit
                cgroup_current = current
        except (OSError, ValueError):
            pass

    cgroup_available = (
        max(0, cgroup_limit - cgroup_current)
        if cgroup_limit is not None and cgroup_current is not None
        else None
    )
    candidates = [value for value in (host_available, cgroup_available) if value is not None]
    return {
        "host_total_bytes": host_total,
        "host_available_bytes": host_available,
        "cgroup_limit_bytes": cgroup_limit,
        "cgroup_current_bytes": cgroup_current,
        "cgroup_available_bytes": cgroup_available,
        "effective_available_bytes": min(candidates) if candidates else None,
    }


def _run_version(command: list[str]) -> str | None:
    try:
        result = subprocess.run(
            command,
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (result.stdout or result.stderr).strip() if result.returncode == 0 else None


def _sha256(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def _git_metadata() -> dict[str, Any]:
    head = _run_version(["git", "rev-parse", "HEAD"])
    try:
        status_result = subprocess.run(
            ["git", "status", "--short"],
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
        status_available = status_result.returncode == 0
        status_lines = status_result.stdout.splitlines() if status_available else []
    except (OSError, subprocess.TimeoutExpired):
        status_available = False
        status_lines = []
    diff = subprocess.run(
        ["git", "diff", "--binary", "HEAD", "--", "src/cli_agent", "experiments/rust_embeddings"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        timeout=20,
    )
    return {
        "head": head,
        "git_status_available": status_available,
        "dirty_paths": [line[3:] for line in status_lines if line],
        "relevant_diff_sha256": hashlib.sha256(diff.stdout).hexdigest()
        if diff.returncode == 0
        else None,
        "relevant_diff_bytes": len(diff.stdout) if diff.returncode == 0 else None,
    }


def _versions() -> dict[str, Any]:
    os_release: dict[str, str] = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                os_release[key] = value.strip().strip('"')
    except OSError:
        pass
    cpu_model: str | None = None
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="ascii").splitlines():
            key, separator, value = line.partition(":")
            if separator and key.strip() in {"model name", "Hardware", "Processor"}:
                cpu_model = value.strip()
                break
    except OSError:
        pass
    try:
        cpu_affinity = sorted(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpu_affinity = None
    cpu_governor: str | None = None
    try:
        cpu_governor = (
            Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
            .read_text(encoding="ascii")
            .strip()
        )
    except OSError:
        pass
    versions: dict[str, Any] = {
        "python": sys.version,
        "python_executable": sys.executable,
        "unicode_database": unicodedata.unidata_version,
        "platform": platform.platform(),
        "os_release": os_release,
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_model": cpu_model,
        "cpu_count": os.cpu_count(),
        "process_cpu_affinity": cpu_affinity,
        "cpu_governor_cpu0": cpu_governor,
        "rustc": _run_version(["rustc", "--version"]),
        "cargo": _run_version(["cargo", "--version"]),
        "maturin": _run_version([sys.executable, "-m", "maturin", "--version"]),
        "maturin_cli": _run_version(["maturin", "--version"]),
        "nix": _run_version(["nix", "--version"]),
        "tree_sitter": None,
        "tree_sitter_python": None,
        "sqlite3": sqlite3.sqlite_version,
    }
    for distribution, key in (
        ("tree-sitter", "tree_sitter"),
        ("tree-sitter-python", "tree_sitter_python"),
        ("pytest", "pytest"),
        ("pytest-asyncio", "pytest_asyncio"),
        ("maturin", "maturin_package"),
        ("ruff", "ruff"),
    ):
        try:
            versions[key] = importlib.metadata.version(distribution)
        except importlib.metadata.PackageNotFoundError:
            pass
    return versions


def _legacy_inputs() -> list[dict[str, Any]]:
    paths = (
        "scripts/performance/phase0_benchmark.py",
        "scripts/performance/phase1b_hash_embed.py",
        "scripts/performance/test_phase1b_hash_embed.py",
        "scripts/performance/fixtures/phase1b_golden_vectors.json",
        "artifacts/performance/phase0/results.json",
        "artifacts/performance/phase0/report.md",
        "artifacts/performance/phase1b/results.json",
        "artifacts/performance/phase1b/report.md",
    )
    return [
        {
            "path": value,
            "present": (REPO_ROOT / value).is_file(),
            "sha256": _sha256(REPO_ROOT / value),
        }
        for value in paths
    ]


def _load_native() -> Any | None:
    try:
        import phase2e_native
    except ImportError:
        return None
    return phase2e_native


def _native_extension_info(native: Any | None) -> dict[str, Any] | None:
    if native is None:
        return None
    spec = getattr(native, "__spec__", None)
    origin = getattr(spec, "origin", None)
    return {
        "module": getattr(native, "__name__", None),
        "origin": str(origin) if origin else None,
        "sha256": _sha256(Path(origin)) if origin and Path(origin).is_file() else None,
    }


def _source_factory() -> Callable[[], Iterable[streaming.StreamRecord]]:
    return lambda: streaming.iter_source_records(SOURCE_ROOT, project_key="phase2f-isolated")


def _source_lengths() -> list[int]:
    return [len(record.text) for record in _source_factory()()]


def _synthetic_factory(
    lengths: list[int], count: int, mode: str, seed: int
) -> Callable[[], Iterable[streaming.StreamRecord]]:
    return lambda: streaming.iter_synthetic_records(lengths, count=count, mode=mode, seed=seed)


def _input_digest(records: Iterable[streaming.StreamRecord]) -> tuple[int, int, str]:
    digest = hashlib.sha256()
    count = 0
    total_bytes = 0
    for record in records:
        encoded = record.text.encode("utf-8", errors="surrogatepass")
        digest.update(struct.pack(">Q", len(encoded)))
        digest.update(encoded)
        total_bytes += len(encoded)
        count += 1
    return count, total_bytes, digest.hexdigest()


def _run_embedding_case(
    *,
    factory: Callable[[], Iterable[streaming.StreamRecord]],
    dispatcher: Any,
    variant: str,
    batch_items: int,
    batch_bytes: int,
    materialize: bool,
    expected_sha256: str,
    source_metrics: streaming.SourceMetrics | None = None,
) -> dict[str, Any]:
    executor: ThreadPoolExecutor | None = None
    setup_start = time.perf_counter_ns()
    if variant == "prototype_b_worker":
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="phase2f-embed")
    setup_ns = time.perf_counter_ns() - setup_start
    records: Iterable[streaming.StreamRecord]
    materialized_count = 0
    rss_before = PeakRSS.current_bytes()
    wall_start = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    try:
        if materialize:
            records = list(factory())
            materialized_count = len(records)
        else:
            records = factory()
        state = streaming.StreamState()
        result = asyncio.run(
            streaming.run_embedding_stream(
                records,
                embed_batch=dispatcher.embed_texts,
                dimensions=DIMENSIONS,
                max_batch_items=batch_items,
                max_batch_bytes=batch_bytes,
                queue_capacity=QUEUE_CAPACITY,
                executor=executor,
                use_worker=variant == "prototype_b_worker",
                state=state,
            )
        )
        error: str | None = None
        oversized_record: dict[str, Any] | None = None
        measurement_status = "complete"
    except Exception as exception:
        result = {}
        error = f"{type(exception).__name__}: {exception}"
        oversized = _find_exception(exception, streaming.OversizedRecordError)
        if oversized is not None:
            measurement_status = "expected_oversized_rejection"
            oversized_record = {
                "record_id": oversized.record_id,
                "actual_utf8_bytes": oversized.actual_bytes,
                "byte_limit": oversized.limit_bytes,
            }
            error = f"OversizedRecordError: {oversized}"
        else:
            measurement_status = "error"
            oversized_record = None
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
    case_wall_ns = time.perf_counter_ns() - wall_start
    case_cpu_ns = time.process_time_ns() - cpu_start
    maxrss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "variant": variant,
        "batch_items": batch_items,
        "batch_input_byte_limit": batch_bytes,
        "input_mode": "materialized_records" if materialize else "lazy_records",
        "materialized_record_count": materialized_count,
        "worker_setup_ns": setup_ns,
        "pipeline_wall_ns": result.get("wall_ns"),
        "pipeline_throughput_records_per_second": result.get("throughput_records_per_second"),
        **result,
        "case_wall_ns": case_wall_ns,
        "case_cpu_ns": case_cpu_ns,
        "wall_ns": case_wall_ns,
        "cpu_ns": case_cpu_ns,
        "measurement_status": measurement_status,
        "oversized_record": oversized_record,
        "case_throughput_records_per_second": (
            result.get("input_count") / (case_wall_ns / 1_000_000_000)
            if case_wall_ns and result.get("input_count") is not None
            else None
        ),
        "cpu_to_wall_ratio": case_cpu_ns / case_wall_ns if case_wall_ns else None,
        "rss_before_bytes": rss_before,
        "rss_after_bytes": PeakRSS.current_bytes(),
        "process_maxrss_bytes_since_runner_start": maxrss * 1024,
        "exact_reference_match": (
            None
            if measurement_status == "expected_oversized_rejection"
            else result.get("output_vector_bits_sha256") == expected_sha256
        ),
        "expected_reference_bits_sha256": expected_sha256,
        "source_stage_ns": source_metrics.__dict__ if source_metrics is not None else None,
        "error": error,
    }


async def _responsive_run(
    factory: Callable[[], Iterable[streaming.StreamRecord]],
    dispatcher: Any,
    *,
    use_worker: bool,
    batch_items: int,
    batch_bytes: int,
    executor: ThreadPoolExecutor | None,
    consume_batch: Callable[..., Any] | None = None,
    query_operation: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()
    heartbeat_delays: list[int] = []
    query_delays: list[int] = []
    query_costs: list[int] = []
    interval = 0.01
    query_interval = 0.05
    provider = FastLocalEmbeddingProvider()

    async def heartbeat() -> None:
        deadline = loop.time() + interval
        while not stopped.is_set():
            await asyncio.sleep(max(0.0, deadline - loop.time()))
            now = loop.time()
            if stopped.is_set():
                break
            heartbeat_delays.append(max(0, int((now - deadline) * 1_000_000_000)))
            deadline += interval
            if deadline <= now:
                deadline = now + interval

    async def queries() -> None:
        deadline = loop.time() + query_interval
        while not stopped.is_set():
            await asyncio.sleep(max(0.0, deadline - loop.time()))
            started = loop.time()
            if stopped.is_set():
                break
            query_delays.append(max(0, int((started - deadline) * 1_000_000_000)))
            cost_start = time.perf_counter_ns()
            operation = query_operation or (
                lambda: provider._hash_embed("authentication token search")
            )
            query_result = operation()
            if inspect.isawaitable(query_result):
                await query_result
            query_costs.append(time.perf_counter_ns() - cost_start)
            deadline += query_interval
            now = loop.time()
            if deadline <= now:
                deadline = now + query_interval

    heartbeat_task = asyncio.create_task(heartbeat(), name="phase2f-heartbeat")
    query_task = asyncio.create_task(queries(), name="phase2f-small-query")
    await asyncio.sleep(0)
    start = time.perf_counter_ns()
    state = streaming.StreamState()
    try:
        result = await streaming.run_embedding_stream(
            factory(),
            embed_batch=dispatcher.embed_texts,
            dimensions=DIMENSIONS,
            max_batch_items=batch_items,
            max_batch_bytes=batch_bytes,
            queue_capacity=QUEUE_CAPACITY,
            executor=executor,
            use_worker=use_worker,
            consume_batch=consume_batch,
            state=state,
        )
    finally:
        operation_wall_ns = time.perf_counter_ns() - start
        await asyncio.sleep(interval * 1.1)
        stopped.set()
        await asyncio.gather(heartbeat_task, query_task, return_exceptions=True)
    result.update(
        {
            "responsiveness_wall_ns": time.perf_counter_ns() - start,
            "operation_wall_ns": operation_wall_ns,
            "heartbeat_delay": streaming.summarize_ns(heartbeat_delays),
            "small_query_schedule_delay": streaming.summarize_ns(query_delays),
            "small_query_compute": streaming.summarize_ns(query_costs),
            "heartbeat_samples": len(heartbeat_delays),
            "small_query_samples": len(query_costs),
        }
    )
    return result


async def _monitor_async_operation(
    operation: Callable[[], Any],
    query_operation: Callable[[], Any],
) -> tuple[Any, dict[str, Any]]:
    """Measure event-loop scheduling delay around an async or synchronously-blocking operation."""
    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()
    heartbeat_delays: list[int] = []
    query_delays: list[int] = []
    query_costs: list[int] = []
    interval = 0.01
    query_interval = 0.05

    async def heartbeat() -> None:
        deadline = loop.time() + interval
        while not stopped.is_set():
            await asyncio.sleep(max(0.0, deadline - loop.time()))
            now = loop.time()
            if stopped.is_set():
                break
            heartbeat_delays.append(max(0, int((now - deadline) * 1_000_000_000)))
            deadline += interval
            if deadline <= now:
                deadline = now + interval

    async def query_probe() -> None:
        deadline = loop.time() + query_interval
        while not stopped.is_set():
            await asyncio.sleep(max(0.0, deadline - loop.time()))
            started = loop.time()
            if stopped.is_set():
                break
            query_delays.append(max(0, int((started - deadline) * 1_000_000_000)))
            cost_start = time.perf_counter_ns()
            value = query_operation()
            if inspect.isawaitable(value):
                await value
            query_costs.append(time.perf_counter_ns() - cost_start)
            deadline += query_interval
            now = loop.time()
            if deadline <= now:
                deadline = now + query_interval

    heartbeat_task = asyncio.create_task(heartbeat(), name="phase2f-storage-heartbeat")
    query_task = asyncio.create_task(query_probe(), name="phase2f-storage-query")
    await asyncio.sleep(0)
    start = time.perf_counter_ns()
    operation_wall_ns: int | None = None
    try:
        value = await operation()
    finally:
        operation_wall_ns = time.perf_counter_ns() - start
        # Let overdue timers and their probe tasks run before setting the stop flag.
        await asyncio.sleep(interval * 1.1)
        stopped.set()
        await asyncio.gather(heartbeat_task, query_task, return_exceptions=True)
    return value, {
        "monitored_wall_ns": time.perf_counter_ns() - start,
        "operation_wall_ns": operation_wall_ns,
        "heartbeat_delay": streaming.summarize_ns(heartbeat_delays),
        "small_query_schedule_delay": streaming.summarize_ns(query_delays),
        "small_query_compute": streaming.summarize_ns(query_costs),
        "heartbeat_samples": len(heartbeat_delays),
        "small_query_samples": len(query_costs),
    }


def _persisted_content_digest(db_path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    with sqlite3.connect(db_path) as connection:
        cursor = connection.execute(
            """SELECT file_path, symbol_name, content, embedding FROM code_chunks
               ORDER BY file_path, symbol_name, content"""
        )
        for file_path, symbol_name, content, encoded in cursor:
            vector = json.loads(encoded) if encoded else []
            payload = json.dumps(
                [file_path, symbol_name, content, vector],
                ensure_ascii=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("ascii")
            digest.update(struct.pack(">Q", len(payload)))
            digest.update(payload)
            count += 1
    return count, digest.hexdigest()


async def _search_digest(engine: Any) -> tuple[str, list[int]]:
    queries = ("authentication token", "async task", "Tree-sitter parser")
    digest = hashlib.sha256()
    latency: list[int] = []
    for query in queries:
        start = time.perf_counter_ns()
        results = await engine.search(query, project_key="phase2f-isolated", limit=10)
        latency.append(time.perf_counter_ns() - start)
        encoded = json.dumps(
            results,
            sort_keys=True,
            ensure_ascii=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("ascii")
        digest.update(struct.pack(">Q", len(encoded)))
        digest.update(encoded)
    return digest.hexdigest(), latency


async def _run_materialized_storage_case(db_path: Path) -> dict[str, Any]:
    from cli_agent.search import HybridSearchEngine

    paths = streaming.iter_python_paths(SOURCE_ROOT)
    engine = HybridSearchEngine(
        db_path=db_path,
        embedding_provider=FastLocalEmbeddingProvider(),
    )
    file_wall_ns: list[int] = []
    committed_files = 0

    async def index_all() -> int:
        nonlocal committed_files
        total = 0
        for path in paths:
            start = time.perf_counter_ns()
            count = await engine.index_file(path, "phase2f-isolated")
            file_wall_ns.append(time.perf_counter_ns() - start)
            total += count
            committed_files += int(count > 0)
        return total

    async def small_query() -> Any:
        return await engine.search("authentication token", project_key="phase2f-isolated", limit=5)

    try:
        total, responsiveness = await _monitor_async_operation(index_all, small_query)
        search_sha, search_latency = await _search_digest(engine)
        row_count, persisted_sha = _persisted_content_digest(db_path)
    finally:
        engine.storage_engine.close()
    return {
        "input_count": total,
        "row_count": row_count,
        "persisted_content_sha256": persisted_sha,
        "search_results_sha256": search_sha,
        "search_latency_ns": search_latency,
        "file_index_wall": streaming.summarize_ns(file_wall_ns),
        "file_transaction_count": committed_files,
        "event_loop": responsiveness,
        "database_bytes": db_path.stat().st_size if db_path.exists() else 0,
    }


async def _run_incremental_storage_case(
    db_path: Path,
    *,
    dispatcher: Any,
    use_worker: bool,
) -> dict[str, Any]:
    from cli_agent.search import HybridSearchEngine

    metrics = streaming.SourceMetrics()

    def source() -> Iterable[streaming.StreamRecord]:
        return streaming.iter_source_records(
            SOURCE_ROOT,
            project_key="phase2f-isolated",
            metrics=metrics,
        )

    sink = streaming.IsolatedSQLiteSink(db_path)
    engine = HybridSearchEngine(
        db_path=db_path,
        embedding_provider=FastLocalEmbeddingProvider(),
    )
    executor = (
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="phase2f-storage")
        if use_worker
        else None
    )
    state = streaming.StreamState()

    async def index_all() -> dict[str, Any]:
        return await streaming.run_embedding_stream(
            source(),
            embed_batch=dispatcher.embed_texts,
            dimensions=DIMENSIONS,
            max_batch_items=64,
            max_batch_bytes=1024 * 1024,
            queue_capacity=QUEUE_CAPACITY,
            executor=executor,
            use_worker=use_worker,
            consume_batch=sink,
            state=state,
        )

    async def small_query() -> Any:
        return await engine.search("authentication token", project_key="phase2f-isolated", limit=5)

    start_wall = time.perf_counter_ns()
    start_cpu = time.process_time_ns()
    try:
        try:
            pipeline, responsiveness = await _monitor_async_operation(index_all, small_query)
            search_sha, search_latency = await _search_digest(engine)
        finally:
            if executor is not None:
                executor.shutdown(wait=True, cancel_futures=True)
        wall_ns = time.perf_counter_ns() - start_wall
        cpu_ns = time.process_time_ns() - start_cpu
        row_count, persisted_sha = sink.content_digest()
        fts_count = sink.connection.execute("SELECT count(*) FROM code_chunks_fts").fetchone()[0]
        result = {
            "input_count": pipeline["input_count"],
            "row_count": row_count,
            "fts_count": fts_count,
            "persisted_content_sha256": persisted_sha,
            "search_results_sha256": search_sha,
            "search_latency_ns": search_latency,
            "total_wall_ns": wall_ns,
            "total_cpu_ns": cpu_ns,
            "event_loop": responsiveness,
            "source_stages": metrics.__dict__,
            "embedding_stages": {
                "queue_wait": pipeline["queue_wait"],
                "embedding": pipeline["embedding"],
                "consume": pipeline["consume"],
            },
            "sqlite_stages": {
                "vector_json": streaming.summarize_ns(sink.vector_json_ns),
                "row_insert": streaming.summarize_ns(sink.row_insert_ns),
                "fts5_insert": streaming.summarize_ns(sink.fts_ns),
                "commit": streaming.summarize_ns(sink.commit_ns),
                "file_transaction_count": len(sink.commit_ns),
            },
            "backpressure": {
                "window_capacity": pipeline["window_capacity"],
                "max_pending_batches": pipeline["max_pending_batches"],
                "max_pending_records": pipeline["max_pending_records"],
                "max_pending_input_bytes": pipeline["max_pending_input_bytes_including_lookahead"],
                "max_queue_depth": pipeline["max_queue_depth"],
            },
            "database_bytes": db_path.stat().st_size if db_path.exists() else 0,
        }
        return result
    finally:
        engine.storage_engine.close()
        sink.close()


def _run_storage_comparison(native: Any | None, *, repetitions: int = 3) -> dict[str, Any]:
    python_dispatcher = streaming.make_dispatcher(None)
    rust_dispatcher = streaming.make_dispatcher(native, release_gil=True) if native else None
    variants = [("python_materialized_reference", None, False)]
    variants.append(("python_incremental", python_dispatcher, False))
    if native is not None:
        variants.append(("prototype_b_incremental_worker", rust_dispatcher, True))
    plan = [
        {"variant": variant, "repetition": repetition}
        for repetition in range(repetitions)
        for variant, _dispatcher, _worker in variants
    ]
    random.Random(SEED + 2).shuffle(plan)
    results = []
    for index, case in enumerate(plan):
        available = _available_memory_bytes()
        if available is not None and available < MIN_AVAILABLE_BYTES:
            results.append(
                {**case, "status": "skipped", "reason": "minimum-available-memory-safety-cap"}
            )
            continue
        variant, dispatcher, worker = next(
            entry for entry in variants if entry[0] == case["variant"]
        )
        with tempfile.TemporaryDirectory(prefix="phase2f-sqlite-") as directory:
            db_path = Path(directory) / "index.sqlite"
            wall_start = time.perf_counter_ns()
            cpu_start = time.process_time_ns()
            if variant == "python_materialized_reference":
                measurement = asyncio.run(_run_materialized_storage_case(db_path))
            else:
                measurement = asyncio.run(
                    _run_incremental_storage_case(
                        db_path,
                        dispatcher=dispatcher,
                        use_worker=worker,
                    )
                )
            measurement["case_wall_ns"] = time.perf_counter_ns() - wall_start
            measurement["case_cpu_ns"] = time.process_time_ns() - cpu_start
            measurement["temporary_database_bytes"] = (
                db_path.stat().st_size if db_path.exists() else 0
            )
        measurement.update(
            {
                "case_index": index,
                "variant": variant,
                "repetition": case["repetition"],
                "status": "complete",
            }
        )
        results.append(measurement)
    reference_cases = [
        item
        for item in results
        if item.get("variant") == "python_materialized_reference"
        and item.get("status") == "complete"
    ]
    reference_rows = {item.get("persisted_content_sha256") for item in reference_cases}
    reference_search = {item.get("search_results_sha256") for item in reference_cases}
    for item in results:
        if item.get("status") != "complete":
            continue
        item["matches_reference_rows"] = item.get("persisted_content_sha256") in reference_rows
        item["matches_reference_search"] = item.get("search_results_sha256") in reference_search
    expected_case_count = len(plan)
    required_variants = {item[0] for item in variants}
    completed_variants = {
        item.get("variant") for item in results if item.get("status") == "complete"
    }
    baseline_rows_consistent = bool(reference_cases) and len(reference_rows) == 1
    baseline_search_consistent = bool(reference_cases) and len(reference_search) == 1
    return {
        "seed": SEED + 2,
        "randomized_order": plan,
        "repetitions_per_variant": repetitions,
        "cases": results,
        "status": "complete"
        if len(results) == expected_case_count
        and all(item.get("status") == "complete" for item in results)
        else "partial",
        "required_variants": sorted(required_variants),
        "completed_variants": sorted(str(item) for item in completed_variants),
        "baseline_rows_consistent": baseline_rows_consistent,
        "baseline_search_consistent": baseline_search_consistent,
        "exact_rows_match": baseline_rows_consistent
        and required_variants <= completed_variants
        and all(
            item.get("matches_reference_rows")
            for item in results
            if item.get("status") == "complete"
        ),
        "exact_search_match": baseline_search_consistent
        and required_variants <= completed_variants
        and all(
            item.get("matches_reference_search")
            for item in results
            if item.get("status") == "complete"
        ),
        "case_wall_summary_by_variant": {
            variant: streaming.summarize_ns(
                [
                    int(item["case_wall_ns"])
                    for item in results
                    if item.get("variant") == variant and item.get("status") == "complete"
                ]
            )
            for variant in sorted(required_variants)
        },
        "storage_location": "temporary SQLite/FTS5 databases under the system temporary directory",
    }


def _measure_native_cancellation(native: Any) -> dict[str, Any]:
    dispatcher = streaming.make_dispatcher(native, release_gil=True)
    started = threading.Event()
    finished = threading.Event()
    finished_at_ns: list[int] = []
    state = streaming.StreamState()
    texts = [
        f"authToken{index} databaseQuery{index} " + ("token authentication database " * 36)
        for index in range(512)
    ]
    input_bytes = sum(streaming.utf8_size(text) for text in texts)

    def measured_call(values: list[str], dimensions: int) -> list[list[float]]:
        started.set()
        try:
            return dispatcher.embed_texts(values, dimensions)
        finally:
            finished_at_ns.append(time.perf_counter_ns())
            finished.set()

    async def run() -> dict[str, Any]:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="phase2f-cancel") as executor:
            task = asyncio.create_task(
                streaming.run_embedding_stream(
                    (streaming.StreamRecord(str(index), text) for index, text in enumerate(texts)),
                    embed_batch=measured_call,
                    dimensions=DIMENSIONS,
                    max_batch_items=512,
                    max_batch_bytes=1024 * 1024,
                    queue_capacity=QUEUE_CAPACITY,
                    executor=executor,
                    use_worker=True,
                    state=state,
                )
            )
            while not started.is_set() and not task.done():
                await asyncio.sleep(0.0005)
            if task.done():
                return {
                    "cancel_race": "worker-finished-before-cancel",
                    "completed": finished.is_set(),
                }
            cancel_start = time.perf_counter_ns()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                cancel_ack_ns = time.perf_counter_ns() - cancel_start
            else:
                cancel_ack_ns = time.perf_counter_ns() - cancel_start
            return {
                "cancel_race": "cancel-requested-during-worker-call",
                "cancel_ack_ns": cancel_ack_ns,
                "worker_finished_before_caller_return": finished.is_set(),
                "worker_finished_after_cancel_request_ns": (
                    max(0, finished_at_ns[0] - cancel_start) if finished_at_ns else None
                ),
            }

    outcome = asyncio.run(run())
    return {
        "variant": "prototype_b_worker_gil_released",
        "input_count": len(texts),
        "input_utf8_bytes": input_bytes,
        "batch_item_limit": 512,
        "batch_byte_limit": 1024 * 1024,
        "worker_count": 1,
        "queue_capacity": QUEUE_CAPACITY,
        "outcome": outcome,
        "worker_finished": finished.is_set(),
        "all_permits_released": state.permits_in_use == 0,
        "pending_batches_after_return": state.pending_batches,
        "note": "The sampled operation is Prototype B when the Rust dispatcher accepts the input; cancellation waits for the worker future and discards its output rather than terminating the thread.",
    }


def _profile_case(
    *,
    factory: Callable[[], Iterable[streaming.StreamRecord]],
    dispatcher: Any,
    variant: str,
    use_worker: bool,
    materialize: bool,
    batch_items: int = 64,
    batch_bytes: int = 1024 * 1024,
) -> dict[str, Any]:
    with PeakRSS() as rss:
        tracemalloc.start()
        executor = (
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="phase2f-profile")
            if use_worker
            else None
        )
        try:
            records: Iterable[streaming.StreamRecord] = (
                list(factory()) if materialize else factory()
            )
            result = asyncio.run(
                streaming.run_embedding_stream(
                    records,
                    embed_batch=dispatcher.embed_texts,
                    dimensions=DIMENSIONS,
                    max_batch_items=batch_items,
                    max_batch_bytes=batch_bytes,
                    queue_capacity=QUEUE_CAPACITY,
                    executor=executor,
                    use_worker=use_worker,
                )
            )
            _, python_peak = tracemalloc.get_traced_memory()
        finally:
            if executor is not None:
                executor.shutdown(wait=True, cancel_futures=True)
            tracemalloc.stop()
    return {
        "variant": variant,
        "input_mode": "materialized_records" if materialize else "lazy_records",
        "input_count": result["input_count"],
        "output_vector_bits_sha256": result["output_vector_bits_sha256"],
        "tracemalloc_peak_bytes": python_peak,
        "sampled_process_peak_rss_bytes": rss.peak_bytes,
        "max_pending_input_bytes_including_lookahead": result.get(
            "max_pending_input_bytes_including_lookahead"
        ),
        "max_pending_worker_input_copy_bytes": result.get("max_pending_worker_input_copy_bytes"),
        "max_pending_output_object_bytes": result.get("max_pending_output_object_bytes"),
        "max_pending_retained_bytes_estimate": result.get("max_pending_retained_bytes_estimate"),
        "note": "Instrumented replay; exclude its timings from performance summaries. RSS includes Python, extension, and worker-thread allocations; tracemalloc sees Python-managed allocations only.",
    }


def _estimated_materialized_bytes(lengths: list[int], count: int) -> int:
    import sys as sys_module

    sample = list(
        streaming.iter_synthetic_records(lengths, count=min(count, 128), mode="repeated", seed=SEED)
    )
    if not sample:
        return 0
    sample_bytes = sum(
        sys_module.getsizeof(record)
        + sys_module.getsizeof(record.text)
        + sys_module.getsizeof(record.metadata)
        + sum(
            sys_module.getsizeof(key) + sys_module.getsizeof(value)
            for key, value in record.metadata.items()
        )
        for record in sample
    )
    return int(sample_bytes / len(sample) * count * 1.5)


def _atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    encoded = json.dumps(
        value, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False
    ).encode("ascii")
    if len(encoded) > MAX_SCRATCH_BYTES:
        raise RuntimeError("Phase 2F JSON checkpoint would exceed the existing scratch limit")
    with temporary.open("wb") as output:
        output.write(encoded)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)
    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _experiment_code_sha256() -> str:
    digest = hashlib.sha256()
    roots = (
        EXPERIMENT_ROOT / "bench",
        EXPERIMENT_ROOT / "crates",
        EXPERIMENT_ROOT / "phase2e",
        EXPERIMENT_ROOT / "tests",
    )
    paths = {
        path
        for root in roots
        for path in root.rglob("*")
        if path.is_file() and path.suffix in {".py", ".rs", ".toml", ".nix"}
    }
    paths.update(
        EXPERIMENT_ROOT / name
        for name in ("Cargo.toml", "Cargo.lock", "flake.nix", "flake.lock", "pyproject.toml")
    )
    for path in sorted(paths):
        relative = path.relative_to(REPO_ROOT).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\n")
    return digest.hexdigest()


def _case_plan(*, include_scale: bool, repetitions: int) -> list[dict[str, Any]]:
    plan = []
    for item_count in MICROBATCH_ITEMS:
        for variant in ("python_incremental", "prototype_b_worker"):
            for repetition in range(repetitions):
                plan.append(
                    {
                        "group": "real_corpus_microbatch",
                        "workload": "real_repository_python_chunks",
                        "count": "source_count",
                        "variant": variant,
                        "batch_items": item_count,
                        "batch_bytes": 64 * 1024 * 1024,
                        "materialize": False,
                        "repetition": repetition,
                    }
                )
    for byte_limit in (32 * 1024, 128 * 1024, 512 * 1024):
        for variant in ("python_incremental", "prototype_b_worker"):
            for repetition in range(repetitions):
                plan.append(
                    {
                        "group": "utf8_byte_limit",
                        "workload": "real_repository_python_chunks",
                        "count": "source_count",
                        "variant": variant,
                        "batch_items": 256,
                        "batch_bytes": byte_limit,
                        "materialize": False,
                        "repetition": repetition,
                    }
                )
    if include_scale:
        for variant, materialize in (
            ("python_materialized", True),
            ("python_incremental", False),
            ("prototype_b_worker", False),
        ):
            for repetition in range(3):
                plan.append(
                    {
                        "group": "source_pipeline_shape",
                        "workload": "real_repository_python_chunks",
                        "count": "source_count",
                        "variant": variant,
                        "batch_items": 64,
                        "batch_bytes": 1024 * 1024,
                        "materialize": materialize,
                        "repetition": repetition,
                    }
                )
        for count in SCALE_COUNTS:
            reps = 1 if count == 50_000 else 2 if count >= 5_000 else 3
            for variant, materialize in (
                ("python_materialized", True),
                ("python_incremental", False),
                ("prototype_b_worker", False),
            ):
                for repetition in range(reps):
                    plan.append(
                        {
                            "group": "scalability",
                            "workload": "synthetic_repeated_length_matched",
                            "count": count,
                            "variant": variant,
                            "batch_items": 64,
                            "batch_bytes": 1024 * 1024,
                            "materialize": materialize,
                            "repetition": repetition,
                        }
                    )
    random.Random(SEED).shuffle(plan)
    regular = [case for case in plan if case["count"] != 50_000]
    large = [case for case in plan if case["count"] == 50_000]
    random.Random(SEED + 1).shuffle(large)
    return [*regular, *large]


def _timed_case_summaries(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    dimensions = (
        "group",
        "workload",
        "expected_input_count",
        "variant",
        "batch_items",
        "batch_input_byte_limit",
        "input_mode",
    )
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for case in cases:
        key = tuple(case.get(name) for name in dimensions)
        grouped.setdefault(key, []).append(case)

    summaries = []
    for key, samples in grouped.items():
        valid_samples = [item for item in samples if item.get("measurement_status") == "complete"]
        rejected_samples = [
            item
            for item in samples
            if item.get("measurement_status") == "expected_oversized_rejection"
        ]
        failed_samples = [
            item
            for item in samples
            if item.get("measurement_status") not in {"complete", "expected_oversized_rejection"}
        ]
        summary: dict[str, Any] = {name: value for name, value in zip(dimensions, key, strict=True)}
        summary["planned_repetitions"] = len(samples)
        summary["completed_repetitions"] = len(valid_samples)
        summary["expected_oversized_rejections"] = len(rejected_samples)
        summary["failed_repetitions"] = len(failed_samples)
        summary["wall_ns"] = streaming.summarize_ns(
            [
                int(item["case_wall_ns"])
                for item in valid_samples
                if item.get("case_wall_ns") is not None
            ]
        )
        summary["cpu_ns"] = streaming.summarize_ns(
            [
                int(item["case_cpu_ns"])
                for item in valid_samples
                if item.get("case_cpu_ns") is not None
            ]
        )
        rates = [
            float(item["case_throughput_records_per_second"])
            for item in valid_samples
            if item.get("case_throughput_records_per_second") is not None
        ]
        if rates:
            ordered = sorted(rates)
            median = statistics.median(ordered)
            quartiles = (
                statistics.quantiles(ordered, n=4, method="inclusive")
                if len(ordered) > 1
                else [ordered[0]] * 3
            )
            summary["throughput_records_per_second"] = {
                "n": len(ordered),
                "median": median,
                "p95_nearest_rank": ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)],
                "mad": statistics.median(abs(value - median) for value in ordered),
                "iqr": quartiles[2] - quartiles[0],
                "max": ordered[-1],
            }
        else:
            summary["throughput_records_per_second"] = {"n": 0}
        summary["all_exact_matches"] = (
            all(item.get("exact_reference_match") is True for item in valid_samples)
            if valid_samples
            else None
        )
        summaries.append(summary)
    return summaries


def _record_skip(
    data: dict[str, Any], skips: list[dict[str, Any]], checkpoint: Path, item: dict[str, Any]
) -> None:
    skips.append(item)
    _atomic_json(checkpoint, data)


def _find_exception(
    exception: BaseException, exception_type: type[BaseException]
) -> BaseException | None:
    if isinstance(exception, exception_type):
        return exception
    if isinstance(exception, BaseExceptionGroup):
        for nested in exception.exceptions:
            found = _find_exception(nested, exception_type)
            if found is not None:
                return found
    return None


def _checkpoint_fingerprint(metadata: dict[str, Any]) -> str:
    source = metadata.get("phase2f_source_inputs", {})
    stable = {
        "schema": metadata.get("schema"),
        "seed": metadata.get("seed"),
        "phase2f_code_sha256": metadata.get("phase2f_code_sha256"),
        "randomized_case_order": metadata.get("randomized_case_order"),
        "environment": metadata.get("environment"),
        "git": {
            "head": metadata.get("git", {}).get("head"),
            "relevant_diff_sha256": metadata.get("git", {}).get("relevant_diff_sha256"),
        },
        "locks_and_project_config": {
            name: metadata.get(name)
            for name in (
                "cargo_lock_sha256",
                "nix_flake_lock_sha256",
                "uv_lock_sha256",
                "root_pyproject_sha256",
                "rust_experiment_pyproject_sha256",
            )
        },
        "prototype_b_extension": metadata.get("prototype_b_extension"),
        "source": {
            name: source.get(name)
            for name in (
                "source_sha256",
                "phase0_source_match",
                "phase0_expected_chunks",
                "observed_chunk_count",
                "chunk_text_sha256_length_framed_utf8",
            )
        },
        "legacy_inputs": metadata.get("legacy_untracked_inputs_required_by_pre_phase2f_harnesses"),
        "limits": metadata.get("limits"),
    }
    encoded = json.dumps(stable, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def run(arguments: argparse.Namespace) -> dict[str, Any]:
    output = Path(arguments.output).resolve() if arguments.output else ARTIFACT_DIR / "results.json"
    checkpoint = output.with_name(f"{output.stem}.checkpoint.json")
    if output.exists():
        raise FileExistsError(f"refusing to overwrite existing Phase 2F results: {output}")
    if not output.is_relative_to(ARTIFACT_DIR.resolve()):
        raise ValueError("Phase 2F results must remain under artifacts/performance/phase2f")

    started_at = datetime.now(UTC).isoformat()
    native = _load_native()
    python_dispatcher = streaming.make_dispatcher(None)
    rust_dispatcher = streaming.make_dispatcher(native, release_gil=True) if native else None
    source_manifest = streaming.file_hash_manifest(SOURCE_ROOT)
    preflight_source_metrics = streaming.SourceMetrics()
    lengths = []
    real_count = 0
    max_chunk_bytes = 0
    input_hash = hashlib.sha256()
    for record in streaming.iter_source_records(SOURCE_ROOT, metrics=preflight_source_metrics):
        lengths.append(len(record.text))
        record_size = streaming.utf8_size(record.text)
        max_chunk_bytes = max(max_chunk_bytes, record_size)
        input_hash.update(struct.pack(">Q", record_size))
        input_hash.update(record.text.encode("utf-8", errors="surrogatepass"))
        real_count += 1

    phase0_path = REPO_ROOT / "artifacts/performance/phase0/results.json"
    phase0_match: bool | None = None
    phase0_expected_chunks = None
    if phase0_path.exists():
        phase0_data = json.loads(phase0_path.read_text(encoding="utf-8"))
        phase0_match = source_manifest["sha256"] == phase0_data["corpus"]["sha256"]
        phase0_expected_chunks = phase0_data["benchmarks"][7]["sample_metadata"]["workload"][
            "indexed_chunks"
        ]

    # The case source factory does not close over the preflight iterator or retain its texts.
    def real_factory() -> Iterable[streaming.StreamRecord]:
        return streaming.iter_source_records(SOURCE_ROOT, project_key="phase2f-isolated")

    expected_real_count, expected_real_sha = streaming.reference_bits_sha256(
        real_factory(),
        python_dispatcher.embed_texts,
        dimensions=DIMENSIONS,
        batch_items=64,
        batch_bytes=64 * 1024 * 1024,
    )
    if expected_real_count != real_count:
        raise RuntimeError("reference pass and source preflight produced different chunk counts")

    plan = _case_plan(include_scale=arguments.full, repetitions=5 if arguments.full else 3)
    order = [{"index": index, **case} for index, case in enumerate(plan)]
    code_sha256 = _experiment_code_sha256()
    results: list[dict[str, Any]] = []
    skips: list[dict[str, Any]] = []
    started_ns = time.perf_counter_ns()
    started_cpu_ns = time.process_time_ns()
    memory_available = _available_memory_bytes()
    estimated_50k = _estimated_materialized_bytes(lengths, 50_000)
    initial_50k_preflight = (
        arguments.full
        and memory_available is not None
        and memory_available >= MIN_AVAILABLE_BYTES
        and estimated_50k + PeakRSS.current_bytes() < MAX_RSS_BYTES
    )

    metadata = {
        "schema": "cli-agent-phase2f-streaming/v1",
        "started_at_utc": started_at,
        "seed": SEED,
        "phase2f_code_sha256": code_sha256,
        "randomized_case_order": order,
        "environment": _versions(),
        "git": _git_metadata(),
        "cargo_lock_sha256": _sha256(EXPERIMENT_ROOT / "Cargo.lock"),
        "nix_flake_lock_sha256": _sha256(EXPERIMENT_ROOT / "flake.lock"),
        "uv_lock_sha256": _sha256(REPO_ROOT / "uv.lock"),
        "root_pyproject_sha256": _sha256(REPO_ROOT / "pyproject.toml"),
        "rust_experiment_pyproject_sha256": _sha256(EXPERIMENT_ROOT / "pyproject.toml"),
        "prototype_b_extension": _native_extension_info(native),
        "phase2f_source_inputs": {
            "source_root": "src/cli_agent",
            "python_file_count": source_manifest["file_count"],
            "source_sha256": source_manifest["sha256"],
            "phase0_source_match": phase0_match,
            "phase0_expected_chunks": phase0_expected_chunks,
            "observed_chunk_count": real_count,
            "chunk_text_sha256_length_framed_utf8": input_hash.hexdigest(),
            "max_chunk_utf8_bytes": max_chunk_bytes,
            "source_generation": preflight_source_metrics.__dict__,
        },
        "legacy_untracked_inputs_required_by_pre_phase2f_harnesses": _legacy_inputs(),
        "reference_embedding_bits_sha256": expected_real_sha,
        "prototype_b_available": native is not None,
        "limits": {
            "max_rss_bytes": MAX_RSS_BYTES,
            "max_case_wall_ns": MAX_CASE_WALL_NS,
            "max_run_wall_ns": MAX_RUN_WALL_NS,
            "minimum_available_memory_bytes": MIN_AVAILABLE_BYTES,
            "max_scratch_bytes": MAX_SCRATCH_BYTES,
            "queue_capacity": QUEUE_CAPACITY,
            "worker_count": 1,
            "in_flight_window_batches": QUEUE_CAPACITY + 1,
            "oversized_single_record": "explicit error before dispatch; never split or truncate",
        },
        "resource_preflight": {
            **_memory_snapshot(),
            "process_rss_before_cases_bytes": PeakRSS.current_bytes(),
            "process_high_water_rss_before_cases_bytes": PeakRSS.high_water_bytes(),
            "estimated_materialized_50k_bytes_conservative": estimated_50k,
            "50k_initial_memory_preflight": initial_50k_preflight,
        },
    }
    metadata["checkpoint_fingerprint"] = _checkpoint_fingerprint(metadata)
    data: dict[str, Any] = {
        "metadata": metadata,
        "timed_cases": results,
        "responsive_cases": [],
        "persistence_cases": [],
        "profiling_cases": [],
        "cancellation_cases": [],
        "safety_events": [],
        "skipped_cases": skips,
        "correctness": {"real_corpus_reference_match": None},
        "status": "running",
    }
    if checkpoint.exists():
        prior = json.loads(checkpoint.read_text(encoding="utf-8"))
        prior_metadata = prior.get("metadata", {})
        if prior_metadata.get("checkpoint_fingerprint") != metadata["checkpoint_fingerprint"]:
            raise RuntimeError(
                f"existing checkpoint is not compatible with the current experiment; preserved at {checkpoint}"
            )
        data = prior
        data.setdefault("safety_events", [])
        data["metadata"]["resumed_at_utc"] = datetime.now(UTC).isoformat()
        data["status"] = "running"
        results = data.setdefault("timed_cases", [])
        skips = data.setdefault("skipped_cases", [])
    else:
        _atomic_json(checkpoint, data)
    completed_indices = {
        int(case["case_index"]) for case in [*results, *skips] if "case_index" in case
    }
    reference_cache: dict[int, str] = {}

    for case_index, case in enumerate(plan):
        if case_index in completed_indices:
            continue
        if time.perf_counter_ns() - started_ns > MAX_RUN_WALL_NS:
            for remaining_index, remaining in enumerate(plan[case_index:], start=case_index):
                if remaining_index not in completed_indices:
                    _record_skip(
                        data,
                        skips,
                        checkpoint,
                        {
                            **remaining,
                            "case_index": remaining_index,
                            "reason": "total-run-wall-safety-cap",
                        },
                    )
            break
        available = _available_memory_bytes()
        if available is not None and available < MIN_AVAILABLE_BYTES:
            _record_skip(
                data,
                skips,
                checkpoint,
                {
                    **case,
                    "case_index": case_index,
                    "reason": "minimum-available-memory-safety-cap",
                    "available_bytes": available,
                },
            )
            continue
        if case["count"] == 50_000:
            ten_k = [result for result in results if result.get("expected_input_count") == 10_000]
            observed_10k = len(ten_k) >= 6 and all(
                result.get("error") is None
                and result.get("exact_reference_match") is True
                and result.get("wall_ns", MAX_CASE_WALL_NS + 1) * 5 < MAX_CASE_WALL_NS
                for result in ten_k
            )
            memory_available = _available_memory_bytes()
            allow_50k = (
                initial_50k_preflight
                and observed_10k
                and memory_available is not None
                and memory_available >= MIN_AVAILABLE_BYTES
                and _estimated_materialized_bytes(lengths, 50_000) + PeakRSS.current_bytes()
                < MAX_RSS_BYTES
            )
            if not allow_50k:
                _record_skip(
                    data,
                    skips,
                    checkpoint,
                    {
                        **case,
                        "case_index": case_index,
                        "reason": "50k-requires-safe-memory-preflight-and-successful-10k-observations",
                        "successful_10k_case_count": len(ten_k),
                        "available_memory_bytes": memory_available,
                    },
                )
                continue
        if native is None and case["variant"] == "prototype_b_worker":
            _record_skip(
                data,
                skips,
                checkpoint,
                {
                    **case,
                    "case_index": case_index,
                    "reason": "fresh-prototype-b-extension-unavailable",
                },
            )
            continue

        if case["workload"] == "real_repository_python_chunks":
            case_source_metrics = streaming.SourceMetrics()

            def factory(metrics: streaming.SourceMetrics = case_source_metrics):
                return streaming.iter_source_records(
                    SOURCE_ROOT,
                    project_key="phase2f-isolated",
                    metrics=metrics,
                )

            expected = expected_real_sha
        else:
            case_source_metrics = None
            factory = _synthetic_factory(
                lengths,
                int(case["count"]),
                "repeated",
                SEED + int(case["count"]),
            )
            expected = reference_cache.get(int(case["count"]))
            if expected is None:
                expected_count, expected = streaming.reference_bits_sha256(
                    factory(),
                    python_dispatcher.embed_texts,
                    dimensions=DIMENSIONS,
                    batch_items=64,
                    batch_bytes=1024 * 1024,
                )
                if expected_count != int(case["count"]):
                    raise RuntimeError("synthetic reference input count mismatch")
                reference_cache[int(case["count"])] = expected

        dispatcher = (
            rust_dispatcher if case["variant"] == "prototype_b_worker" else python_dispatcher
        )
        rss_high_water_before = PeakRSS.high_water_bytes()
        measurement = _run_embedding_case(
            factory=factory,
            dispatcher=dispatcher,
            variant=case["variant"],
            batch_items=case["batch_items"],
            batch_bytes=case["batch_bytes"],
            materialize=case["materialize"],
            expected_sha256=expected,
            source_metrics=case_source_metrics,
        )
        measurement.update(
            {
                "case_index": case_index,
                "group": case["group"],
                "workload": case["workload"],
                "expected_input_count": real_count
                if case["count"] == "source_count"
                else case["count"],
                "repetition": case["repetition"],
                "measurement_wall_exceeded_case_cap": measurement["case_wall_ns"]
                > MAX_CASE_WALL_NS,
                "process_high_water_rss_before_bytes": rss_high_water_before,
                "process_high_water_rss_after_bytes": PeakRSS.high_water_bytes(),
            }
        )
        results.append(measurement)
        real_samples = [
            sample["exact_reference_match"]
            for sample in results
            if sample["workload"] == "real_repository_python_chunks"
            and sample.get("measurement_status") == "complete"
        ]
        data["correctness"]["real_corpus_reference_match"] = (
            all(value is True for value in real_samples) if real_samples else None
        )
        _atomic_json(checkpoint, data)
        exceeded_case_cap = measurement["case_wall_ns"] > MAX_CASE_WALL_NS
        rss_high_water_after = measurement["process_high_water_rss_after_bytes"]
        exceeded_rss_cap = PeakRSS.current_bytes() > MAX_RSS_BYTES or (
            rss_high_water_after is not None and rss_high_water_after > MAX_RSS_BYTES
        )
        if exceeded_case_cap:
            data["safety_events"].append(
                {
                    "after_case_index": case_index,
                    "reason": "case-wall-safety-cap-observed",
                    "case_wall_ns": measurement["case_wall_ns"],
                }
            )
            for remaining_index, remaining in enumerate(
                plan[case_index + 1 :], start=case_index + 1
            ):
                if remaining_index not in completed_indices:
                    _record_skip(
                        data,
                        skips,
                        checkpoint,
                        {
                            **remaining,
                            "case_index": remaining_index,
                            "reason": "prior-case-exceeded-case-wall-safety-cap",
                        },
                    )
        if exceeded_rss_cap:
            data["safety_events"].append(
                {
                    "after_case_index": case_index,
                    "reason": "process-rss-safety-cap-observed",
                    "rss_bytes": PeakRSS.current_bytes(),
                    "high_water_rss_bytes": rss_high_water_after,
                }
            )
            _atomic_json(checkpoint, data)
            for remaining_index, remaining in enumerate(
                plan[case_index + 1 :], start=case_index + 1
            ):
                if remaining_index not in completed_indices:
                    _record_skip(
                        data,
                        skips,
                        checkpoint,
                        {
                            **remaining,
                            "case_index": remaining_index,
                            "reason": "prior-process-rss-safety-cap-observed",
                        },
                    )
            break
        if exceeded_case_cap:
            break

    # Persistence uses only disposable SQLite/FTS5 files; each variant gets its own database.
    if arguments.full and not data.get("persistence_cases"):
        available = _available_memory_bytes()
        if available is not None and available >= MIN_AVAILABLE_BYTES:
            try:
                data["persistence_cases"] = _run_storage_comparison(native, repetitions=3)
            except Exception as exception:
                data["persistence_cases"] = {
                    "status": "failed",
                    "error": f"{type(exception).__name__}: {exception}",
                }
        else:
            data["persistence_cases"] = {
                "status": "skipped",
                "reason": "minimum-available-memory-safety-cap",
                "available_memory_bytes": available,
            }
        _atomic_json(checkpoint, data)

    # Responsiveness is intentionally measured separately from uninstrumented timing.
    if (
        not data.get("responsive_cases")
        and _available_memory_bytes()
        and _available_memory_bytes() >= MIN_AVAILABLE_BYTES
    ):
        responsive_variants = [("python_incremental", python_dispatcher, False)]
        if native is not None:
            responsive_variants.append(("prototype_b_worker", rust_dispatcher, True))
        for variant, dispatcher, use_worker in responsive_variants:
            executor = (
                ThreadPoolExecutor(max_workers=1, thread_name_prefix="phase2f-heartbeat")
                if use_worker
                else None
            )
            try:
                responsive = asyncio.run(
                    _responsive_run(
                        real_factory,
                        dispatcher,
                        use_worker=use_worker,
                        batch_items=64,
                        batch_bytes=64 * 1024 * 1024,
                        executor=executor,
                    )
                )
                responsive["variant"] = variant
                responsive["workload"] = "real_repository_python_chunks"
                responsive["exact_reference_match"] = (
                    responsive["output_vector_bits_sha256"] == expected_real_sha
                )
                data["responsive_cases"].append(responsive)
            finally:
                if executor is not None:
                    executor.shutdown(wait=True, cancel_futures=True)
            _atomic_json(checkpoint, data)

    # Allocations and RSS are measured in separate instrumented replays.
    if (
        not data.get("profiling_cases")
        and _available_memory_bytes()
        and _available_memory_bytes() >= MIN_AVAILABLE_BYTES
    ):
        profile_count = 5_000
        profile_factory = _synthetic_factory(lengths, profile_count, "repeated", SEED + 7)
        expected_profile_count, expected_profile_sha = streaming.reference_bits_sha256(
            profile_factory(),
            python_dispatcher.embed_texts,
            dimensions=DIMENSIONS,
            batch_items=64,
            batch_bytes=1024 * 1024,
        )
        if expected_profile_count == profile_count:
            profile_variants = [
                ("python_materialized", python_dispatcher, False, True),
                ("python_incremental", python_dispatcher, False, False),
            ]
            if native is not None:
                profile_variants.append(("prototype_b_worker", rust_dispatcher, True, False))
            for variant, dispatcher, use_worker, materialize in profile_variants:
                profile = _profile_case(
                    factory=profile_factory,
                    dispatcher=dispatcher,
                    variant=variant,
                    use_worker=use_worker,
                    materialize=materialize,
                )
                profile["workload"] = "synthetic_repeated_5k"
                profile["exact_reference_match"] = (
                    profile["output_vector_bits_sha256"] == expected_profile_sha
                )
                data["profiling_cases"].append(profile)
                _atomic_json(checkpoint, data)

    if native is not None and not data.get("cancellation_cases"):
        data["cancellation_cases"].append(_measure_native_cancellation(native))
        _atomic_json(checkpoint, data)

    data["status"] = "complete" if not skips and not data["safety_events"] else "partial"
    data["timed_case_summaries"] = _timed_case_summaries(results)
    data["completed_at_utc"] = datetime.now(UTC).isoformat()
    data["total_wall_ns"] = time.perf_counter_ns() - started_ns
    data["total_process_cpu_ns"] = time.process_time_ns() - started_cpu_ns
    _atomic_json(checkpoint, data)
    _atomic_json(output, data)
    return data


def iter_source_records_with_metrics(metrics: streaming.SourceMetrics):
    return streaming.iter_source_records(
        SOURCE_ROOT, project_key="phase2f-isolated", metrics=metrics
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--full", action="store_true", help="Include 1k–50k scale cases when safety guards allow"
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Phase 2F JSON output path (must be under artifacts/performance/phase2f)",
    )
    arguments = parser.parse_args()
    try:
        result = run(arguments)
    except BaseException as exception:
        print(f"Phase 2F runner stopped: {type(exception).__name__}: {exception}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": result["status"],
                "timed_cases": len(result["timed_cases"]),
                "skipped_cases": len(result["skipped_cases"]),
                "checkpoint": str(ARTIFACT_DIR / "results.checkpoint.json"),
                "output": str(arguments.output or ARTIFACT_DIR / "results.json"),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
