#!/usr/bin/env python3
"""Isolated Phase 2E GIL, event-loop, worker, and bounded-memory experiments."""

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
import threading
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
ARTIFACT_DIR = REPO_ROOT / "artifacts" / "performance" / "phase2e"
PHASE2D_HARNESS = EXPERIMENT_ROOT / "bench" / "phase2d_scalability.py"
PHASE1B_REFERENCE = REPO_ROOT / "scripts" / "performance" / "phase1b_hash_embed.py"
DIMENSIONS = 64
SEED = 0x2E20_2611
VARIANTS = ("E0", "E1", "E2", "E3", "E4", "E5")
MICROBATCHES = (8, 16, 32, 64, 128, 256, 512)
WORKER_COUNTS = (1, 2, 4)
POLL_SECONDS = 0.05
HEARTBEAT_SECONDS = 0.01
SCHEMA = "cli-agent-phase2e-concurrency/v1"


def _add_import_paths() -> None:
    for path in (
        REPO_ROOT / "scripts" / "performance",
        REPO_ROOT / "src",
        EXPERIMENT_ROOT / "bench",
    ):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))


def _phase2d_module() -> Any:
    _add_import_paths()
    import phase2d_scalability

    return phase2d_scalability


def _has_lone_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(character) <= 0xDFFF for character in text)


class _NativeFacade:
    """Adapt the GIL-specific experiment APIs to Phase2DDispatcher's interface."""

    def __init__(self, module: Any, release_gil: bool, reference_factory: Any) -> None:
        self._module = module
        self._release_gil = release_gil
        self._reference_factory = reference_factory

    def embed_text(self, text: Any, dimensions: Any) -> list[float]:
        if type(text) is str and _has_lone_surrogate(text):
            return self._reference_factory(dimensions=dimensions)._hash_embed(text)
        function = (
            self._module.embed_text_gil_released
            if self._release_gil
            else self._module.embed_text_gil_held
        )
        return function(text, dimensions)

    def embed_texts(self, texts: Any, dimensions: Any) -> list[list[float]]:
        if not all(type(text) is str for text in texts):
            return [self.embed_text(text, dimensions) for text in texts]
        if any(_has_lone_surrogate(text) for text in texts):
            return [self.embed_text(text, dimensions) for text in texts]
        function = (
            self._module.embed_texts_gil_released
            if self._release_gil
            else self._module.embed_texts_gil_held
        )
        return function(texts, dimensions)


def _runtime() -> dict[str, Any]:
    _add_import_paths()
    import phase2e_native
    from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider
    from phase2d_compat_dispatch import Phase2DDispatcher

    def make_dispatcher(release_gil: bool) -> Any:
        facade = _NativeFacade(phase2e_native, release_gil, ReferenceFastLocalEmbeddingProvider)
        return Phase2DDispatcher(native_module=facade)

    return {
        "native": phase2e_native,
        "reference_type": ReferenceFastLocalEmbeddingProvider,
        "make_dispatcher": make_dispatcher,
    }


def _variant_uses_worker(variant: str) -> bool:
    return variant in {"E1", "E4", "E5"}


def _variant_releases_gil(variant: str) -> bool:
    return variant in {"E3", "E5"}


def _select_mode_texts(texts: list[str], mode: str, trace_count: int) -> list[str]:
    return texts[:trace_count] if mode == "trace" else texts


def _throughput_fields(mode: str, result: dict[str, Any], elapsed_ns: int) -> dict[str, Any]:
    if mode == "timed":
        input_count = result.get("input_count")
        scope = "all workload inputs over isolated case wall time"
    elif mode == "responsive":
        input_count = result.get("input_count")
        scope = "all inputs over heartbeat and Python-thread instrumentation case wall time"
    elif mode == "saturation":
        input_count = result.get("bulk", {}).get("input_count")
        scope = "bulk inputs over full saturated case wall time"
    else:
        input_count = None
        scope = None
    return {
        "measurement_input_count": input_count,
        "throughput_scope": scope,
        "throughput_items_per_second": (
            int(input_count) / (elapsed_ns / 1_000_000_000)
            if input_count and elapsed_ns > 0
            else None
        ),
    }


def _compute_batch(
    variant: str,
    texts: list[str],
    dimensions: int,
    reference: Any,
    dispatcher: Any,
) -> list[list[float]]:
    if variant in {"E0", "E1"}:
        return [reference._hash_embed(text) for text in texts]
    return dispatcher.embed_texts(texts, dimensions)


def _timed_batch(
    variant: str,
    texts: list[str],
    dimensions: int,
    reference: Any,
    dispatcher: Any,
) -> tuple[list[list[float]], int, int]:
    started = time.perf_counter_ns()
    vectors = _compute_batch(variant, texts, dimensions, reference, dispatcher)
    finished = time.perf_counter_ns()
    return vectors, started, finished


def _update_vector_digest(digest: Any, vector: list[float]) -> None:
    digest.update(struct.pack(">Q", len(vector)))
    for value in vector:
        digest.update(struct.pack(">d", value))


def vector_bits_sha256(vectors: list[list[float]]) -> str:
    digest = hashlib.sha256()
    for vector in vectors:
        _update_vector_digest(digest, vector)
    return digest.hexdigest()


def reference_bits_sha256(texts: list[str], dimensions: int = DIMENSIONS) -> str:
    _add_import_paths()
    from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider

    reference = ReferenceFastLocalEmbeddingProvider(dimensions=dimensions)
    digest = hashlib.sha256()
    for text in texts:
        _update_vector_digest(digest, reference._hash_embed(text))
    return digest.hexdigest()


def summarize_ns(samples: list[int]) -> dict[str, int | float | None]:
    if not samples:
        return {
            "n": 0,
            "median_ns": None,
            "p95_ns": None,
            "mad_ns": None,
            "iqr_ns": None,
            "max_ns": None,
        }
    ordered = sorted(samples)
    median = statistics.median(ordered)
    p95 = ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]
    quartiles = (
        statistics.quantiles(ordered, n=4, method="inclusive")
        if len(ordered) > 1
        else [ordered[0], ordered[0], ordered[0]]
    )
    q1, q3 = quartiles[0], quartiles[2]
    deviations = [abs(value - median) for value in ordered]
    return {
        "n": len(ordered),
        "median_ns": median,
        "p95_nearest_rank_ns": p95,
        "mad_ns": statistics.median(deviations),
        "iqr_ns": q3 - q1,
        "max_ns": ordered[-1],
        "min_ns": ordered[0],
    }


def summarize_rates(samples: list[float]) -> dict[str, int | float | None]:
    if not samples:
        return {
            "n": 0,
            "median_items_per_second": None,
            "p95_nearest_rank_items_per_second": None,
            "mad_items_per_second": None,
            "iqr_items_per_second": None,
            "max_items_per_second": None,
            "min_items_per_second": None,
        }
    ordered = sorted(samples)
    median = statistics.median(ordered)
    p95 = ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]
    quartiles = (
        statistics.quantiles(ordered, n=4, method="inclusive")
        if len(ordered) > 1
        else [ordered[0], ordered[0], ordered[0]]
    )
    return {
        "n": len(ordered),
        "median_items_per_second": median,
        "p95_nearest_rank_items_per_second": p95,
        "mad_items_per_second": statistics.median(abs(value - median) for value in ordered),
        "iqr_items_per_second": quartiles[2] - quartiles[0],
        "max_items_per_second": ordered[-1],
        "min_items_per_second": ordered[0],
    }


def _scratch_size_bytes(directory: Path) -> int:
    return sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())


def _init_isolated_db(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.execute(
        """CREATE TABLE code_chunks (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               project_key TEXT NOT NULL,
               file_path TEXT NOT NULL,
               symbol_name TEXT NOT NULL,
               symbol_type TEXT NOT NULL,
               start_line INTEGER NOT NULL,
               end_line INTEGER NOT NULL,
               content TEXT NOT NULL,
               embedding TEXT
           )"""
    )
    connection.execute(
        """CREATE VIRTUAL TABLE code_chunks_fts USING fts5(
               content, symbol_name, file_path,
               content='code_chunks', content_rowid='id'
           )"""
    )
    return connection


def _persist_batch(
    connection: sqlite3.Connection,
    texts: list[str],
    vectors: list[list[float]],
    first_index: int,
) -> int:
    start_ns = time.perf_counter_ns()
    for offset, (text, vector) in enumerate(zip(texts, vectors, strict=True)):
        index = first_index + offset
        file_path = f"isolated/{index // 32:05d}.py"
        symbol_name = f"chunk_{index:07d}"
        cursor = connection.execute(
            """INSERT INTO code_chunks (
                   project_key, file_path, symbol_name, symbol_type,
                   start_line, end_line, content, embedding
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "phase2e-isolated",
                file_path,
                symbol_name,
                "chunk",
                1,
                max(1, text.count("\n") + 1),
                text,
                json.dumps(vector, separators=(",", ":")) if vector else None,
            ),
        )
        connection.execute(
            "INSERT INTO code_chunks_fts (rowid, content, symbol_name, file_path) VALUES (?, ?, ?, ?)",
            (cursor.lastrowid, text, symbol_name, file_path),
        )
    connection.commit()
    return time.perf_counter_ns() - start_ns


def _persisted_digest(connection: sqlite3.Connection) -> tuple[int, str, str]:
    rows = connection.execute("SELECT id, embedding FROM code_chunks ORDER BY id").fetchall()
    vector_digest = hashlib.sha256()
    row_digest = hashlib.sha256()
    for row_id, encoded in rows:
        vector = json.loads(encoded) if encoded else []
        _update_vector_digest(vector_digest, vector)
        payload = json.dumps([row_id, encoded], separators=(",", ":"), ensure_ascii=True).encode(
            "ascii"
        )
        row_digest.update(struct.pack(">Q", len(payload)))
        row_digest.update(payload)
    return len(rows), vector_digest.hexdigest(), row_digest.hexdigest()


async def _pipeline(
    *,
    texts: list[str],
    variant: str,
    dimensions: int,
    batch_size: int,
    queue_capacity: int,
    workers: int,
    reference: Any,
    dispatcher: Any,
    expected_sha256: str,
    connection: sqlite3.Connection | None = None,
    executor: Any = None,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=max(1, queue_capacity))
    consumer_count = max(1, workers)
    unconsumed_window_capacity = queue.maxsize + consumer_count
    unconsumed_window = asyncio.Semaphore(unconsumed_window_capacity)
    digest = hashlib.sha256()
    pending: dict[int, tuple[list[str], list[list[float]]]] = {}
    call_samples: list[int] = []
    queue_wait_samples: list[int] = []
    persistence_samples: list[int] = []
    max_queue_depth = 0
    max_pending_results = 0
    unconsumed_batches = 0
    max_unconsumed_batches = 0
    next_sequence = 0
    input_count = len(texts)
    size = input_count if batch_size <= 0 else batch_size
    batch_count = math.ceil(input_count / size) if size else 0

    async def producer() -> None:
        nonlocal max_queue_depth, max_unconsumed_batches, unconsumed_batches
        for sequence, start in enumerate(range(0, input_count, size)):
            batch = texts[start : start + size]
            await unconsumed_window.acquire()
            unconsumed_batches += 1
            max_unconsumed_batches = max(max_unconsumed_batches, unconsumed_batches)
            try:
                await queue.put((sequence, start, batch, time.perf_counter_ns()))
            except BaseException:
                unconsumed_batches -= 1
                unconsumed_window.release()
                raise
            max_queue_depth = max(max_queue_depth, queue.qsize())
        for _ in range(max(1, workers)):
            await queue.put(None)
            max_queue_depth = max(max_queue_depth, queue.qsize())

    async def consumer() -> None:
        nonlocal max_pending_results, max_unconsumed_batches, next_sequence, unconsumed_batches
        while True:
            item = await queue.get()
            if item is None:
                queue.task_done()
                return
            sequence, first_index, batch, enqueued_ns = item
            queue_wait_index = len(queue_wait_samples)
            queue_wait_samples.append(0)
            if _variant_uses_worker(variant):
                if executor is None:
                    raise RuntimeError("worker variant requires an executor")
                vectors, started, finished = await loop.run_in_executor(
                    executor,
                    _timed_batch,
                    variant,
                    batch,
                    dimensions,
                    reference,
                    dispatcher,
                )
            else:
                vectors, started, finished = _timed_batch(
                    variant, batch, dimensions, reference, dispatcher
                )
            queue_wait_samples[queue_wait_index] = max(0, started - enqueued_ns)
            call_samples.append(max(0, finished - started))
            pending[sequence] = (batch, vectors)
            max_pending_results = max(max_pending_results, len(pending))
            while next_sequence in pending:
                ordered_texts, ordered_vectors = pending.pop(next_sequence)
                for vector in ordered_vectors:
                    _update_vector_digest(digest, vector)
                if connection is not None:
                    first = next_sequence * size
                    persistence_samples.append(
                        _persist_batch(connection, ordered_texts, ordered_vectors, first)
                    )
                next_sequence += 1
                unconsumed_batches -= 1
                unconsumed_window.release()
            queue.task_done()

    producer_task = asyncio.create_task(producer())
    consumers = [asyncio.create_task(consumer()) for _ in range(consumer_count)]
    try:
        await asyncio.gather(producer_task, *consumers)
        await queue.join()
    except BaseException:
        producer_task.cancel()
        for task in consumers:
            task.cancel()
        await asyncio.gather(producer_task, *consumers, return_exceptions=True)
        raise
    output_sha256 = digest.hexdigest()
    result: dict[str, Any] = {
        "input_count": input_count,
        "batch_count": batch_count,
        "batch_size": batch_size,
        "worker_count": workers if _variant_uses_worker(variant) else 0,
        "queue_capacity": queue.maxsize,
        "max_queue_depth": max_queue_depth,
        "unconsumed_batch_window_capacity": unconsumed_window_capacity,
        "max_unconsumed_batches": max_unconsumed_batches,
        "max_pending_result_batches": max_pending_results,
        "call_latency_ns": call_samples,
        "call_latency_summary": summarize_ns(call_samples),
        "queue_wait_ns": queue_wait_samples,
        "queue_wait_summary": summarize_ns(queue_wait_samples),
        "persistence_ns": persistence_samples,
        "persistence_summary": summarize_ns(persistence_samples),
        "embedding_bits_sha256": output_sha256,
        "expected_reference_bits_sha256": expected_sha256,
        "exact_reference_match": output_sha256 == expected_sha256,
    }
    if connection is not None:
        rows, persisted_vectors_sha256, persisted_rows_sha256 = _persisted_digest(connection)
        result.update(
            {
                "persisted_row_count": rows,
                "persisted_embedding_bits_sha256": persisted_vectors_sha256,
                "persisted_rows_sha256": persisted_rows_sha256,
                "persisted_vectors_exact": persisted_vectors_sha256 == output_sha256,
            }
        )
    return result


async def _run_with_heartbeat(
    *,
    pipeline_args: dict[str, Any],
    executor: Any,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    delays: list[int] = []
    finished = False
    scheduled: list[asyncio.TimerHandle] = []

    def schedule_tick() -> None:
        due = loop.time() + HEARTBEAT_SECONDS

        def tick() -> None:
            delays.append(max(0, int((loop.time() - due) * 1_000_000_000)))
            if not finished:
                schedule_tick()

        scheduled.append(loop.call_at(due, tick))

    counter_stop = threading.Event()
    counter = [0]

    def python_counter() -> None:
        while not counter_stop.is_set():
            counter[0] += 1

    counter_thread = threading.Thread(target=python_counter, name="phase2e-gil-probe")
    initial_counter = counter[0]
    counter_thread.start()
    schedule_tick()
    run_task = asyncio.create_task(_pipeline(**pipeline_args, executor=executor))
    result: dict[str, Any] = {}
    try:
        result = await run_task
        await asyncio.sleep(0)
    finally:
        finished = True
        counter_stop.set()
        counter_thread.join(timeout=2)
        for handle in scheduled:
            handle.cancel()
    result["event_loop_delay_ns"] = delays
    result["event_loop_delay_summary"] = summarize_ns(delays)
    result["python_thread_progress_ticks"] = counter[0] - initial_counter
    result["event_loop_heartbeat_interval_ns"] = int(HEARTBEAT_SECONDS * 1_000_000_000)
    result["heartbeat_is_instrumented"] = True
    return result


async def _run_gil_probe(
    *,
    pipeline_args: dict[str, Any],
    executor: Any,
) -> dict[str, Any]:
    """Measure Python-thread progress during embedding only, without index I/O."""
    loop = asyncio.get_running_loop()
    stop = threading.Event()
    started = threading.Event()
    ticks = [0]

    def count_python_progress() -> None:
        started.set()
        while not stop.is_set():
            ticks[0] += 1

    counter_thread = threading.Thread(target=count_python_progress, name="phase2e-gil-only-probe")
    counter_thread.start()
    try:
        while not started.is_set():
            await asyncio.sleep(0)
        ticks_before = ticks[0]
        if _variant_uses_worker(pipeline_args["variant"]):
            if executor is None:
                raise RuntimeError("worker GIL probe requires an executor")
            vectors, call_started_ns, call_finished_ns = await loop.run_in_executor(
                executor,
                _timed_batch,
                pipeline_args["variant"],
                pipeline_args["texts"],
                pipeline_args["dimensions"],
                pipeline_args["reference"],
                pipeline_args["dispatcher"],
            )
        else:
            vectors, call_started_ns, call_finished_ns = _timed_batch(
                pipeline_args["variant"],
                pipeline_args["texts"],
                pipeline_args["dimensions"],
                pipeline_args["reference"],
                pipeline_args["dispatcher"],
            )
        ticks_after = ticks[0]
    finally:
        stop.set()
        counter_thread.join(timeout=2)

    output_sha256 = vector_bits_sha256(vectors)
    return {
        "input_count": len(pipeline_args["texts"]),
        "batch_count": 1,
        "batch_size": pipeline_args["batch_size"],
        "embedding_bits_sha256": output_sha256,
        "expected_reference_bits_sha256": pipeline_args["expected_sha256"],
        "exact_reference_match": output_sha256 == pipeline_args["expected_sha256"],
        "gil_probe_python_thread_progress_ticks": max(0, ticks_after - ticks_before),
        "gil_probe_call_ns": max(0, call_finished_ns - call_started_ns),
        "gil_probe_is_compute_only": True,
        "gil_probe_excludes_sqlite_and_fts5": True,
        "gil_probe_is_instrumented": True,
    }


async def _run_saturation(
    *,
    pipeline_args: dict[str, Any],
    query: str,
    query_expected_sha256: str,
    executor: Any,
    reference: Any,
    dispatcher: Any,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    bulk_task = asyncio.create_task(_pipeline(**pipeline_args, executor=executor))
    await asyncio.sleep(0.01)
    requested_ns = time.perf_counter_ns()
    function = functools_partial_batch(
        pipeline_args["variant"],
        [query],
        pipeline_args["dimensions"],
        reference,
        dispatcher,
    )
    vectors, started_ns, finished_ns = await loop.run_in_executor(executor, function)
    bulk_result = await bulk_task
    query_sha = vector_bits_sha256(vectors)
    return {
        "bulk": bulk_result,
        "small_query": {
            "requested_at_ns": requested_ns,
            "worker_started_at_ns": started_ns,
            "finished_at_ns": finished_ns,
            "event_loop_to_submit_ns": max(0, started_ns - requested_ns),
            "service_ns": max(0, finished_ns - started_ns),
            "end_to_end_ns": max(0, finished_ns - requested_ns),
            "embedding_bits_sha256": query_sha,
            "expected_reference_bits_sha256": query_expected_sha256,
            "exact_reference_match": query_sha == query_expected_sha256,
        },
        "executor_max_workers": pipeline_args["workers"],
        "bounded_bulk_queue_capacity": pipeline_args["queue_capacity"],
        "one_additional_query_was_submitted": True,
    }


def functools_partial_batch(
    variant: str,
    texts: list[str],
    dimensions: int,
    reference: Any,
    dispatcher: Any,
) -> Any:
    def call() -> tuple[list[list[float]], int, int]:
        started = time.perf_counter_ns()
        result = _compute_batch(variant, texts, dimensions, reference, dispatcher)
        finished = time.perf_counter_ns()
        return result, started, finished

    return call


async def _run_cancel_probe(
    *,
    texts: list[str],
    variant: str,
    dimensions: int,
    batch_size: int,
    reference: Any,
    dispatcher: Any,
    executor: Any,
    cancel_after_seconds: float,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    cancel_signal = threading.Event()
    active_done = threading.Event()
    active_started = threading.Event()
    counters = {
        "completed_batches": 0,
        "completed_inputs": 0,
        "batches_completed_after_cancel": 0,
        "inputs_completed_after_cancel": 0,
    }
    completed_output_digest = hashlib.sha256()
    completed_batch_exact_matches: list[bool] = []
    completed_inputs = 0
    active_started_ns: int | None = None
    active_finished_ns: int | None = None
    worker_running_at_cancel = False
    task: asyncio.Task[Any]
    scheduled_ns = time.perf_counter_ns()
    callback_ns: int | None = None
    acknowledged_ns: int | None = None
    scheduled_handle: asyncio.TimerHandle | None = None

    def invoke(batch: list[str]) -> tuple[list[list[float]], int, int]:
        nonlocal active_started_ns, active_finished_ns
        active_started.set()
        started = time.perf_counter_ns()
        active_started_ns = started
        try:
            result = _compute_batch(variant, batch, dimensions, reference, dispatcher)
            for vector in result:
                _update_vector_digest(completed_output_digest, vector)
            completed_batch_exact_matches.append(
                vector_bits_sha256(result) == reference_bits_sha256(batch, dimensions)
            )
            return result, started, time.perf_counter_ns()
        finally:
            counters["completed_batches"] += 1
            counters["completed_inputs"] += len(batch)
            if cancel_signal.is_set():
                counters["batches_completed_after_cancel"] += 1
                counters["inputs_completed_after_cancel"] += len(batch)
            active_finished_ns = time.perf_counter_ns()
            active_done.set()

    async def run() -> int:
        nonlocal completed_inputs
        completed = 0
        size = max(1, batch_size)
        for start in range(0, len(texts), size):
            if cancel_signal.is_set():
                break
            active_done.clear()
            active_started.clear()
            batch = texts[start : start + size]
            if _variant_uses_worker(variant):
                if executor is None:
                    raise RuntimeError("worker variant requires an executor")
                await loop.run_in_executor(executor, invoke, batch)
            else:
                invoke(batch)
            completed += len(batch)
            completed_inputs = completed
            await asyncio.sleep(0)
        return completed

    task = asyncio.create_task(run())

    def request_cancel() -> None:
        nonlocal callback_ns, worker_running_at_cancel
        callback_ns = time.perf_counter_ns()
        worker_running_at_cancel = active_started.is_set() and not active_done.is_set()
        cancel_signal.set()
        if not task.done():
            task.cancel()

    scheduled_handle = loop.call_later(cancel_after_seconds, request_cancel)
    try:
        completed_before_cancel = await task
        outcome = "completed_before_cancel"
    except asyncio.CancelledError:
        acknowledged_ns = time.perf_counter_ns()
        completed_before_cancel = None
        outcome = "coroutine_cancelled"
    finally:
        if scheduled_handle is not None:
            scheduled_handle.cancel()

    # A cancelled asyncio Future does not stop a worker thread already in native code.
    stop_wait_start = time.perf_counter_ns()
    while worker_running_at_cancel and not active_done.is_set():
        await asyncio.sleep(0.001)
    actual_stop_ns = active_finished_ns if worker_running_at_cancel else None
    return {
        "outcome": outcome,
        "cancel_delay_requested_ns": int(cancel_after_seconds * 1_000_000_000),
        "cancel_callback_ns": callback_ns,
        "cancel_schedule_lag_ns": (
            max(0, callback_ns - (scheduled_ns + int(cancel_after_seconds * 1_000_000_000)))
            if callback_ns is not None
            else None
        ),
        "coroutine_cancel_ack_ns": acknowledged_ns,
        "cancel_to_coroutine_ack_ns": (
            max(0, acknowledged_ns - callback_ns)
            if acknowledged_ns is not None and callback_ns is not None
            else None
        ),
        "worker_was_running_at_cancel": worker_running_at_cancel,
        "actual_worker_stop_ns": actual_stop_ns,
        "cancel_to_worker_stop_ns": (
            max(0, actual_stop_ns - callback_ns)
            if callback_ns is not None and actual_stop_ns is not None
            else None
        ),
        "worker_stop_wait_ns": (
            max(0, actual_stop_ns - stop_wait_start) if actual_stop_ns is not None else 0
        ),
        "completed_inputs_before_cancel": (
            completed_before_cancel if completed_before_cancel is not None else completed_inputs
        ),
        "completed_batches": counters["completed_batches"],
        "completed_inputs_in_worker": counters["completed_inputs"],
        "batches_completed_after_cancel": counters["batches_completed_after_cancel"],
        "inputs_completed_after_cancel": counters["inputs_completed_after_cancel"],
        "completed_outputs_exact": all(completed_batch_exact_matches),
        "completed_batch_exact_match_count": sum(completed_batch_exact_matches),
        "completed_output_bits_sha256": completed_output_digest.hexdigest(),
        "active_call_stopped_cooperatively_at_batch_boundary": True,
        "threads_force_terminated": False,
    }


def _available_memory_bytes() -> int | None:
    return _phase2d_module()._available_memory_bytes()


def _rss_bytes(pid: int) -> int | None:
    return _phase2d_module()._rss_bytes(pid)


def _proc_thread_count(pid: int) -> int | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="ascii").splitlines():
            if line.startswith("Threads:"):
                return int(line.split()[1])
    except (OSError, ValueError):
        return None
    return None


def _atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    directory_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _git(command: list[str]) -> str | None:
    try:
        result = subprocess.run(command, cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    except OSError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _sha256(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def _environment_metadata() -> dict[str, Any]:
    from phase1b_hash_embed import load_real_workload

    workload = load_real_workload()
    try:
        import phase2c_native
        import phase2e_native

        extension_info = {}
        for module in (phase2c_native, phase2e_native):
            module_dir = Path(module.__path__[0]).resolve()
            binaries = sorted(module_dir.glob("*.so"))
            extension_info[module.__name__] = [
                {"path": str(path), "sha256": _sha256(path)} for path in binaries
            ]
    except ImportError as error:
        extension_info = {"error": f"experimental extension unavailable: {error}"}
    venv_python = REPO_ROOT / ".venv" / "bin" / "python"

    def tool_record(name: str, *args: str) -> dict[str, Any]:
        executable = shutil.which(name)
        if not executable:
            return {"available": False}
        try:
            version = subprocess.run(
                [executable, *args], capture_output=True, text=True, check=False, timeout=5
            )
            version_text = (version.stdout or version.stderr).strip().splitlines()
            version_text = version_text[0] if version_text else None
        except (OSError, subprocess.TimeoutExpired):
            version_text = None
        resolved = Path(executable).resolve()
        return {
            "available": True,
            "path": str(resolved),
            "version": version_text,
            "sha256": _sha256(resolved) if resolved.is_file() else None,
        }

    cpu_model = None
    try:
        cpu_model = next(
            line.split(":", 1)[1].strip()
            for line in Path("/proc/cpuinfo").read_text(encoding="ascii").splitlines()
            if line.startswith("model name")
        )
    except (OSError, StopIteration):
        pass
    try:
        load_average = [float(value) for value in Path("/proc/loadavg").read_text().split()[:3]]
    except (OSError, ValueError):
        load_average = None
    return {
        "commit": _git(["git", "rev-parse", "HEAD"]),
        "branch": _git(["git", "branch", "--show-current"]),
        "worktree_status_porcelain": _git(["git", "status", "--short"]),
        "python_executable": sys.executable,
        "python_version": sys.version,
        "python_unicode_version": __import__("unicodedata").unidata_version,
        "gil_disabled_build": __import__("sysconfig").get_config_var("Py_GIL_DISABLED"),
        "gil_enabled": not bool(__import__("sysconfig").get_config_var("Py_GIL_DISABLED")),
        "venv_python_executable": str(venv_python.resolve()) if venv_python.exists() else None,
        "tools": {
            "nix": tool_record("nix", "--version"),
            "rustc": tool_record("rustc", "--version"),
            "cargo": tool_record("cargo", "--version"),
            "rustfmt": tool_record("rustfmt", "--version"),
            "clippy": tool_record("cargo", "clippy", "--version"),
            "maturin": tool_record("maturin", "--version"),
            "python": tool_record(sys.executable, "--version"),
            "nixos_version": tool_record("nixos-version", "--version"),
        },
        "ordinary_shell_rustc_was_unavailable": True,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_model": cpu_model,
        "load_average_1_5_15m": load_average,
        "cpu_count": os.cpu_count(),
        "flake_nix_sha256": _sha256(EXPERIMENT_ROOT / "flake.nix"),
        "flake_lock_sha256": _sha256(EXPERIMENT_ROOT / "flake.lock"),
        "cargo_lock_sha256": _sha256(EXPERIMENT_ROOT / "Cargo.lock"),
        "pyo3_lock_entry": _pyo3_lock_record(),
        "pyo3_binding_api": "Python::detach; owned Rust String/Vec data crosses the detached closure; PyObjects remain attached",
        "worker_pool": "concurrent.futures.ThreadPoolExecutor",
        "real_corpus_sha256": workload["corpus"]["sha256"],
        "real_corpus_files": workload["file_count"],
        "real_corpus_chunks": workload["chunk_count"],
        "experimental_extensions": extension_info,
    }


def _pyo3_lock_record() -> dict[str, str] | None:
    lock = EXPERIMENT_ROOT / "Cargo.lock"
    if not lock.exists():
        return None
    lines = lock.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines[:-3]):
        if line == 'name = "pyo3"' and lines[index + 1].startswith("version = "):
            return {
                "version": lines[index + 1].split('"')[1],
                "checksum": lines[index + 3].split('"')[1],
            }
    return None


def _make_workloads() -> dict[str, tuple[list[str], dict[str, Any]]]:
    _add_import_paths()
    from phase1b_hash_embed import load_real_workload

    phase2d = _phase2d_module()

    real_data = load_real_workload()
    real = list(real_data["texts"])
    if len(real) != 814:
        raise ValueError(f"expected the original 814-chunk corpus, found {len(real)}")
    longest_index = max(range(len(real)), key=lambda index: len(real[index]))
    workloads: dict[str, list[str]] = {
        "short_queries": [
            "auth token",
            "find parse_file",
            "database cursor",
            "async task",
            "fix Unicode error",
            "search code",
            "login password",
            "SQLite FTS5",
        ],
        "largest_real_chunk": [real[longest_index]],
        "real_corpus_814": real,
        "replicated_real_1k": phase2d.make_replicated_real_texts(real, 1_000),
        "replicated_real_5k": phase2d.make_replicated_real_texts(real, 5_000),
        "replicated_real_10k": phase2d.make_replicated_real_texts(real, 10_000),
        "synthetic_repeated_1k": phase2d.make_synthetic_texts(
            real, size=1_000, mode="repeated", seed=SEED
        ),
        "synthetic_distinct_1k": phase2d.make_synthetic_texts(
            real, size=1_000, mode="distinct", seed=SEED + 1
        ),
    }
    result = {}
    for name, texts in workloads.items():
        digest = hashlib.sha256()
        input_bytes = 0
        lengths: list[int] = []
        for text in texts:
            encoded = text.encode("utf-8")
            input_bytes += len(encoded)
            lengths.append(len(text))
            digest.update(struct.pack(">Q", len(encoded)))
            digest.update(encoded)
        metadata = {
            "kind": (
                "real_source_corpus"
                if name == "real_corpus_814"
                else "largest_real_chunk"
                if name == "largest_real_chunk"
                else "fixed_short_queries"
                if name == "short_queries"
                else "replicated_real"
                if name.startswith("replicated_real")
                else "synthetic_repeated_tokens"
                if "repeated" in name
                else "synthetic_distinct_tokens"
            ),
            "count": len(texts),
            "input_utf8_bytes": input_bytes,
            "sha256_length_framed_utf8": digest.hexdigest(),
            "unique_texts": len(set(texts)),
            "length_min": min(lengths, default=0),
            "length_median": statistics.median(lengths) if lengths else 0,
            "length_p95_nearest_rank": sorted(lengths)[max(0, math.ceil(0.95 * len(lengths)) - 1)]
            if lengths
            else 0,
            "length_max": max(lengths, default=0),
        }
        if name == "largest_real_chunk":
            metadata["source_corpus_index"] = longest_index
        if name == "real_corpus_814":
            metadata["source_corpus_sha256"] = real_data["corpus"]["sha256"]
        result[name] = (texts, metadata)
    return result


def _write_workload_file(path: Path, texts: list[str]) -> int:
    encoded = json.dumps(texts, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    phase2d = _phase2d_module()
    if len(encoded) > phase2d.MAX_CASE_SCRATCH_BYTES:
        raise ValueError("workload JSON exceeds the existing per-case scratch cap")
    path.write_bytes(encoded)
    return len(encoded)


def _planned_cases(section: str) -> list[dict[str, Any]]:
    plan: list[dict[str, Any]] = []

    def add(
        name: str, variants: tuple[str, ...], mode: str, repetitions: int, **kwargs: Any
    ) -> None:
        for variant in variants:
            for repetition in range(repetitions):
                plan.append(
                    {
                        "workload": name,
                        "variant": variant,
                        "mode": mode,
                        "repetition": repetition,
                        "batch_size": kwargs.get("batch_size", 0),
                        "workers": kwargs.get("workers", 1 if _variant_uses_worker(variant) else 0),
                        "queue_capacity": kwargs.get(
                            "queue_capacity", max(1, 2 * kwargs.get("workers", 1))
                        ),
                        "index": kwargs.get("index", False),
                        "cancel_after_seconds": kwargs.get("cancel_after_seconds", 0.01),
                    }
                )

    if section in {"all", "matrix"}:
        for name, reps in (
            ("short_queries", 5),
            ("largest_real_chunk", 3),
            ("real_corpus_814", 3),
            ("replicated_real_1k", 3),
            ("replicated_real_5k", 2),
            ("replicated_real_10k", 1),
            ("synthetic_repeated_1k", 2),
            ("synthetic_distinct_1k", 2),
        ):
            add(name, VARIANTS, "timed", reps, batch_size=1 if name == "short_queries" else 0)
    if section in {"all", "microlots"}:
        for name in ("real_corpus_814", "replicated_real_1k", "replicated_real_5k"):
            for batch_size in (0, *MICROBATCHES):
                add(name, VARIANTS, "timed", 2, batch_size=batch_size)
    if section in {"all", "responsiveness"}:
        for name in ("real_corpus_814", "replicated_real_1k"):
            add(name, VARIANTS, "responsive", 1, batch_size=32, index=True)
    if section in {"all", "gil"}:
        add("real_corpus_814", VARIANTS, "gil", 3, batch_size=0)
    if section in {"all", "memory"}:
        for name in ("real_corpus_814", "replicated_real_1k", "replicated_real_5k"):
            for batch_size in (0, 32, 128, 512):
                add(name, VARIANTS, "memory", 1, batch_size=batch_size)
    if section in {"all", "saturation"}:
        for variant in ("E1", "E4", "E5"):
            for workers in WORKER_COUNTS:
                add(
                    "replicated_real_1k",
                    (variant,),
                    "saturation",
                    2,
                    batch_size=32,
                    workers=workers,
                    queue_capacity=2 * workers,
                )
    if section in {"all", "cancellation"}:
        for variant in VARIANTS:
            add("replicated_real_5k", (variant,), "cancel", 1, batch_size=64, workers=1)
    if section in {"all", "stages"}:
        add("real_corpus_814", ("E2", "E3"), "trace", 3, batch_size=64)
    return plan


def _randomized_plan(plan: list[dict[str, Any]], seed: int, section: str) -> list[dict[str, Any]]:
    rng = random.Random(seed)

    def shuffled_blocks(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
        blocks: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        for case in cases:
            key = (
                case["mode"],
                case["workload"],
                case["batch_size"],
                case["queue_capacity"],
                case["index"],
                case["cancel_after_seconds"],
                case["repetition"],
            )
            blocks.setdefault(key, []).append(case)
        values = list(blocks.values())
        rng.shuffle(values)
        for block in values:
            rng.shuffle(block)
        return [case for block in values for case in block]

    if section == "saturation":
        ordered: list[dict[str, Any]] = []
        for workers in WORKER_COUNTS:
            group = [case for case in plan if case["workers"] == workers]
            ordered.extend(shuffled_blocks(group))
        return ordered
    if section != "all":
        return shuffled_blocks(plan)

    ordinary = [case for case in plan if case["mode"] not in {"saturation", "cancel", "trace"}]
    saturation = [case for case in plan if case["mode"] == "saturation"]
    tail = [case for case in plan if case["mode"] in {"cancel", "trace"}]
    ordered = shuffled_blocks(ordinary)
    for workers in WORKER_COUNTS:
        ordered.extend(shuffled_blocks([case for case in saturation if case["workers"] == workers]))
    ordered.extend(shuffled_blocks(tail))
    return ordered


def _case_key(case: dict[str, Any], input_sha: str) -> str:
    parts = (
        case["mode"],
        case["workload"],
        case["variant"],
        str(case["batch_size"]),
        str(case["workers"]),
        str(case["queue_capacity"]),
        str(case["repetition"]),
        input_sha,
    )
    return ":".join(parts)


def _worker(spec_path: Path) -> int:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    runtime = _runtime()
    from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider

    variant = spec["variant"]
    dimensions = int(spec["dimensions"])
    release_gil = _variant_releases_gil(variant)
    reference = ReferenceFastLocalEmbeddingProvider(dimensions=dimensions)
    dispatcher = runtime["make_dispatcher"](release_gil)
    texts = json.loads(Path(spec["texts_path"]).read_text(encoding="utf-8"))
    input_bytes = sum(len(text.encode("utf-8")) for text in texts)
    if texts:
        _compute_batch(variant, [texts[0]], dimensions, reference, dispatcher)
    temp_dir = tempfile.TemporaryDirectory(
        prefix="phase2e-case-", dir=spec.get("scratch_dir") or None
    )
    connection = (
        _init_isolated_db(Path(temp_dir.name) / "index.sqlite") if spec.get("index") else None
    )
    ready = {
        "input_count": len(texts),
        "input_utf8_bytes": input_bytes,
        "rss_before_operation_bytes": _rss_bytes(os.getpid()),
        "thread_count_before_operation": _proc_thread_count(os.getpid()),
        "database_bytes_before_operation": (
            (Path(temp_dir.name) / "index.sqlite").stat().st_size if connection else 0
        ),
    }
    print("READY " + json.dumps(ready), flush=True)
    if sys.stdin.readline().strip() != "GO":
        raise RuntimeError("parent did not release the worker")

    executor = None
    workers = int(spec["workers"])
    if _variant_uses_worker(variant):
        from concurrent.futures import ThreadPoolExecutor

        executor = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="phase2e")
    wall_start = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    try:
        mode = spec["mode"]
        pipeline_args = {
            "texts": _select_mode_texts(texts, mode, int(spec.get("trace_count", len(texts)))),
            "variant": variant,
            "dimensions": dimensions,
            "batch_size": int(spec["batch_size"]),
            "queue_capacity": int(spec["queue_capacity"]),
            "workers": max(1, workers),
            "reference": reference,
            "dispatcher": dispatcher,
            "expected_sha256": spec["expected_sha256"],
            "connection": connection,
        }
        if mode == "timed":
            result = asyncio.run(_pipeline(**pipeline_args, executor=executor))
        elif mode == "responsive":
            result = asyncio.run(
                _run_with_heartbeat(pipeline_args=pipeline_args, executor=executor)
            )
        elif mode == "gil":
            result = asyncio.run(_run_gil_probe(pipeline_args=pipeline_args, executor=executor))
        elif mode == "memory":
            tracemalloc.start()
            baseline_current, _ = tracemalloc.get_traced_memory()
            result = asyncio.run(_pipeline(**pipeline_args, executor=executor))
            current, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            result["python_tracemalloc_current_delta_bytes"] = max(0, current - baseline_current)
            result["python_tracemalloc_peak_delta_bytes"] = max(0, peak - baseline_current)
            result["tracemalloc_is_separate_from_timed_samples"] = True
        elif mode == "saturation":
            query = spec["small_query"]
            result = asyncio.run(
                _run_saturation(
                    pipeline_args=pipeline_args,
                    query=query,
                    query_expected_sha256=spec["small_query_expected_sha256"],
                    executor=executor,
                    reference=reference,
                    dispatcher=dispatcher,
                )
            )
        elif mode == "cancel":
            result = asyncio.run(
                _run_cancel_probe(
                    texts=pipeline_args["texts"],
                    variant=variant,
                    dimensions=dimensions,
                    batch_size=int(spec["batch_size"]),
                    reference=reference,
                    dispatcher=dispatcher,
                    executor=executor,
                    cancel_after_seconds=float(spec["cancel_after_seconds"]),
                )
            )
        elif mode == "trace":
            native = runtime["native"]
            trace_texts = pipeline_args["texts"][: int(spec["batch_size"])]
            started = time.perf_counter_ns()
            trace = native._trace_embed_texts(trace_texts, dimensions, release_gil)
            outer_wall = time.perf_counter_ns() - started
            result = {
                "trace_input_count": len(trace_texts),
                "embedding_bits_sha256": vector_bits_sha256(trace["embeddings"]),
                "expected_reference_bits_sha256": reference_bits_sha256(trace_texts, dimensions),
                "exact_reference_match": vector_bits_sha256(trace["embeddings"])
                == reference_bits_sha256(trace_texts, dimensions),
                "outer_instrumented_call_ns": outer_wall,
                "input_conversion_ns": trace["input_conversion_ns"],
                "owned_copy_ns": trace["owned_copy_ns"],
                "native_call_ns": trace["native_call_ns"],
                "output_materialization_ns": trace["output_materialization_ns"],
                "timing_components_are_instrumented_and_non_additive": True,
                "gil_released": release_gil,
            }
        else:
            raise ValueError(f"unknown phase2e worker mode: {mode}")
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
        if connection is not None:
            connection.close()
    elapsed_ns = time.perf_counter_ns() - wall_start
    if spec["mode"] in {"timed", "responsive"}:
        exact = result.get("exact_reference_match") is True
    elif spec["mode"] in {"gil", "memory"}:
        exact = result.get("exact_reference_match") is True
    elif spec["mode"] == "saturation":
        bulk = result.get("bulk", {})
        exact = (
            bulk.get("exact_reference_match") is True
            and result.get("small_query", {}).get("exact_reference_match") is True
        )
    elif spec["mode"] == "trace":
        exact = result.get("exact_reference_match") is True
    else:
        exact = result.get("completed_outputs_exact") is True
    if not exact:
        raise RuntimeError(f"{spec['mode']} result failed differential correctness validation")
    result.update(
        {
            "status": "ok",
            "variant": variant,
            "mode": spec["mode"],
            "wall_ns": elapsed_ns,
            "process_cpu_ns": time.process_time_ns() - cpu_start,
            **_throughput_fields(spec["mode"], result, elapsed_ns),
            "rss_before_operation_bytes": ready["rss_before_operation_bytes"],
            "thread_count_before_operation": ready["thread_count_before_operation"],
            "database_bytes_after_operation": (
                (Path(temp_dir.name) / "index.sqlite").stat().st_size
                if spec.get("index") and (Path(temp_dir.name) / "index.sqlite").exists()
                else 0
            ),
        }
    )
    temp_dir.cleanup()
    print("RESULT " + json.dumps(result, sort_keys=True, allow_nan=False), flush=True)
    return 0


def _monitor_case(
    spec: dict[str, Any],
    *,
    scratch: Path,
    input_path: Path,
    deadline: float,
    max_wall_seconds: int,
    max_rss_bytes: int,
) -> dict[str, Any]:
    phase2d = _phase2d_module()
    available = _available_memory_bytes()
    free_disk = shutil.disk_usage(scratch).free
    allowed, reason = phase2d.resource_preflight(
        size=int(spec["input_count"]), available_memory=available, free_disk=free_disk
    )
    if not allowed:
        return {
            "status": "skipped_resource_preflight",
            "reason": reason,
            "available_memory_bytes": available,
            "free_disk_bytes": free_disk,
        }
    if time.monotonic() >= deadline:
        return {
            "status": "skipped_total_wall_limit",
            "reason": "Phase 2E invocation wall-time cap reached",
        }

    spec_path = scratch / f"case-{time.monotonic_ns()}.json"
    spec["texts_path"] = str(input_path)
    spec["scratch_dir"] = str(scratch)
    spec_path.write_text(json.dumps(spec, ensure_ascii=True), encoding="utf-8")
    if _scratch_size_bytes(scratch) > phase2d.MAX_CASE_SCRATCH_BYTES:
        spec_path.unlink(missing_ok=True)
        return {
            "status": "skipped_scratch_limit",
            "reason": "system-temporary scratch exceeds the existing per-case cap",
        }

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
    parent_rss_start = _rss_bytes(os.getpid()) or 0
    parent_cpu_start = time.process_time_ns()
    peak_worker_rss = 0
    peak_aggregate_rss = parent_rss_start
    peak_worker_threads = 0
    ready = None
    result = None
    limit_reason = None
    output_tail: list[str] = []
    assert process.stdout is not None
    assert process.stdin is not None

    try:
        while process.poll() is None:
            worker_rss = _rss_bytes(process.pid)
            if worker_rss is not None:
                thread_count = _proc_thread_count(process.pid)
                if thread_count is not None:
                    peak_worker_threads = max(peak_worker_threads, thread_count)
                peak_worker_rss = max(peak_worker_rss, worker_rss)
                aggregate = (_rss_bytes(os.getpid()) or 0) + worker_rss
                peak_aggregate_rss = max(peak_aggregate_rss, aggregate)
                if worker_rss > max_rss_bytes:
                    limit_reason = f"worker RSS exceeded existing {max_rss_bytes} byte cap"
                elif aggregate > max_rss_bytes:
                    limit_reason = (
                        f"aggregate harness and worker RSS exceeded {max_rss_bytes} byte cap"
                    )
            current_available = _available_memory_bytes()
            if current_available is not None and current_available < phase2d.MIN_AVAILABLE_BYTES:
                limit_reason = "MemAvailable dropped below the existing safety floor"
            scratch_bytes = _scratch_size_bytes(scratch)
            if scratch_bytes > phase2d.MAX_CASE_SCRATCH_BYTES:
                limit_reason = "aggregate temporary scratch exceeded the existing per-case cap"
            if time.monotonic() - started > max_wall_seconds:
                limit_reason = "case exceeded existing wall-time cap"
            if time.monotonic() > deadline:
                limit_reason = "invocation exceeded existing total wall-time cap"
            if limit_reason:
                break

            readable, _, _ = select.select([process.stdout], [], [], POLL_SECONDS)
            if readable:
                line = process.stdout.readline()
                if line:
                    output_tail.append(line.rstrip())
                    if line.startswith("READY ") and ready is None:
                        ready = json.loads(line[6:])
                        process.stdin.write("GO\n")
                        process.stdin.flush()
                    elif line.startswith("RESULT "):
                        result = json.loads(line[7:])
                        break

        if limit_reason and process.poll() is None:
            # Kill only the isolated case process after the existing watchdog trips.
            process.kill()
        process.wait(timeout=5)
        remaining_output = process.stdout.read()
        if remaining_output:
            for line in remaining_output.splitlines():
                output_tail.append(line)
                if line.startswith("READY ") and ready is None:
                    ready = json.loads(line[6:])
                elif line.startswith("RESULT "):
                    result = json.loads(line[7:])
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        limit_reason = limit_reason or "isolated worker did not exit within watchdog grace period"
    finally:
        if process.stdin:
            process.stdin.close()
        process.stdout.close()
        stderr_file.seek(0)
        stderr_tail = stderr_file.read()[-8192:].decode("utf-8", errors="replace")
        stderr_file.close()
        spec_path.unlink(missing_ok=True)

    parent_cpu_ns = max(0, time.process_time_ns() - parent_cpu_start)
    if result is not None and process.returncode == 0 and not limit_reason:
        result.update(
            {
                "status": "ok",
                "parent_cpu_ns": parent_cpu_ns,
                "process_tree_cpu_ns": parent_cpu_ns + int(result.get("process_cpu_ns", 0)),
                "parent_rss_start_bytes": parent_rss_start,
                "worker_rss_peak_bytes": peak_worker_rss,
                "aggregate_harness_worker_rss_peak_bytes": peak_aggregate_rss,
                "worker_thread_count_peak": peak_worker_threads,
                "rss_sampling_interval_seconds": POLL_SECONDS,
                "rss_measurement": "parent samples Linux /proc VmRSS; worker RSS includes all worker threads; brief peaks between samples may be missed",
                "wall_limit_seconds": max_wall_seconds,
                "worker_rss_limit_bytes": max_rss_bytes,
                "aggregate_rss_limit_bytes": max_rss_bytes,
            }
        )
        return result
    return {
        "status": "resource_limit" if limit_reason else "worker_error",
        "reason": limit_reason or f"isolated worker exit status {process.returncode}",
        "ready": ready,
        "stdout_tail": output_tail[-20:],
        "stderr_tail": stderr_tail,
        "parent_cpu_ns": parent_cpu_ns,
        "worker_rss_peak_bytes": peak_worker_rss,
        "aggregate_harness_worker_rss_peak_bytes": peak_aggregate_rss,
        "wall_limit_seconds": max_wall_seconds,
        "worker_rss_limit_bytes": max_rss_bytes,
        "aggregate_rss_limit_bytes": max_rss_bytes,
    }


def _save_initial_results(
    output_path: Path, metadata: dict[str, Any], limits: dict[str, Any]
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "started_at_utc": datetime.now(UTC).isoformat(),
        "status": "partial",
        "metadata": metadata,
        "limits": limits,
        "methodology": {
            "random_seed": SEED,
            "variant_order": "seeded shuffle within each repetition; raw order stored",
            "timed_runs": "no tracemalloc or trace instrumentation; fresh subprocess per sample",
            "memory_runs": "separate tracemalloc child run; native allocations are visible only through aggregate RSS",
            "p95": "nearest-rank; small n is descriptive rather than a stable tail estimate",
            "MAD": "median absolute deviation from sample median",
            "IQR": "inclusive quartiles, Q3 minus Q1",
            "checksums": "SHA-256 over length-prefixed f64 bit patterns in input order",
            "batch_mode": "0 means full batch; positive values stream in ordered microlots",
            "worker_queue": "bounded asyncio queue plus a sliding window limiting all queued, running, and reordered results to queue capacity plus consumer count",
            "cancellation": "coroutine cancellation and worker completion measured separately; no thread force termination",
            "gil_probe": "separate compute-only Python-thread progress probe without SQLite/FTS5; instrumented and excluded from timed comparisons",
        },
        "runs": [],
        "workloads": {},
        "samples": [],
        "summary": [],
        "completed_sections": [],
        "errors_and_skips": [],
    }


def _aggregate_summary(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for sample in samples:
        if sample.get("status") != "ok":
            continue
        key = (
            sample.get("mode"),
            sample.get("workload"),
            sample.get("variant"),
            sample.get("batch_size"),
            sample.get("worker_count_requested"),
            sample.get("queue_capacity_requested"),
            sample.get("index_simulation"),
        )
        groups.setdefault(key, []).append(sample)
    summaries = []
    for key, group in groups.items():
        row = {
            "mode": key[0],
            "workload": key[1],
            "variant": key[2],
            "batch_size": key[3],
            "worker_count_requested": key[4],
            "queue_capacity_requested": key[5],
            "index_simulation": key[6],
            "sample_count": len(group),
        }
        for source, target in (
            ("wall_ns", "wall"),
            ("process_cpu_ns", "process_cpu"),
            ("process_tree_cpu_ns", "process_tree_cpu"),
            ("throughput_items_per_second", "throughput_items_per_second"),
            ("worker_rss_peak_bytes", "worker_rss_peak"),
            ("aggregate_harness_worker_rss_peak_bytes", "aggregate_rss_peak"),
            ("python_tracemalloc_peak_delta_bytes", "python_tracemalloc_peak"),
        ):
            values = [sample[source] for sample in group if sample.get(source) is not None]
            if values:
                if source == "throughput_items_per_second":
                    row[target] = summarize_rates([float(value) for value in values])
                else:
                    row[target] = summarize_ns([int(value) for value in values])
        for source, target in (
            ("call_latency_ns", "call_latency"),
            ("queue_wait_ns", "queue_wait"),
            ("event_loop_delay_ns", "event_loop_delay"),
            ("persistence_ns", "persistence"),
        ):
            values = [int(value) for sample in group for value in sample.get(source, [])]
            if values:
                row[target] = summarize_ns(values)
        summaries.append(row)
    return summaries


def run_phase2e(
    output_path: Path,
    *,
    section: str = "all",
    resume: bool = False,
    max_case_wall_seconds: int = 600,
    max_run_wall_seconds: int = 1_800,
    max_rss_bytes: int = 384 * 1024 * 1024,
) -> dict[str, Any]:
    phase2d = _phase2d_module()
    metadata = _environment_metadata()
    if section not in {
        "all",
        "matrix",
        "microlots",
        "responsiveness",
        "gil",
        "memory",
        "saturation",
        "cancellation",
        "stages",
    }:
        raise ValueError(f"unknown Phase 2E section: {section}")
    if (
        max_case_wall_seconds > phase2d.MAX_CASE_WALL_SECONDS
        or max_run_wall_seconds > phase2d.MAX_RUN_WALL_SECONDS
    ):
        raise ValueError("Phase 2E limits may not exceed the established Phase 2D time limits")
    if max_rss_bytes > phase2d.MAX_RSS_BYTES:
        raise ValueError("Phase 2E RSS cap may not exceed the established Phase 2D cap")
    limits = {
        "max_case_wall_seconds": max_case_wall_seconds,
        "max_run_wall_seconds": max_run_wall_seconds,
        "max_worker_rss_bytes": max_rss_bytes,
        "max_aggregate_harness_worker_rss_bytes": max_rss_bytes,
        "minimum_available_memory_bytes": phase2d.MIN_AVAILABLE_BYTES,
        "max_scratch_bytes_per_case": phase2d.MAX_CASE_SCRATCH_BYTES,
        "rss_sample_interval_seconds": POLL_SECONDS,
        "temporary_data_location": "system temporary directory; no benchmark data or DB in the production storage path",
    }
    if resume:
        result = json.loads(output_path.read_text(encoding="utf-8"))
        if result.get("schema") != SCHEMA:
            raise ValueError("cannot resume an unsupported Phase 2E result schema")
        if result.get("metadata", {}).get("real_corpus_sha256") != metadata["real_corpus_sha256"]:
            raise ValueError("cannot resume against a different 814-chunk corpus hash")
    else:
        result = _save_initial_results(output_path, metadata, limits)

    workloads = _make_workloads()
    result["workloads"] = {name: info for name, (_, info) in workloads.items()}
    execution_seed = SEED + len(result["runs"])
    planned_cases = _planned_cases(section)
    planned_keys = {
        _case_key(case, workloads[case["workload"]][1]["sha256_length_framed_utf8"])
        for case in planned_cases
    }
    run = {
        "started_at_utc": datetime.now(UTC).isoformat(),
        "section": section,
        "seed": execution_seed,
        "planned_case_count": len(planned_cases),
        "planned_unique_case_count": len(planned_keys),
        "duplicate_plan_entry_count": len(planned_cases) - len(planned_keys),
        "status": "partial",
        "observed_execution_order": [],
    }
    result["runs"].append(run)
    _atomic_write_json(output_path, result)
    plan = _randomized_plan(planned_cases, execution_seed, section)
    started = time.monotonic()
    deadline = started + max_run_wall_seconds
    stop_after_limit = False

    with tempfile.TemporaryDirectory(prefix="phase2e-run-") as scratch_name:
        scratch = Path(scratch_name)
        workload_paths: dict[str, tuple[Path, str, int]] = {}
        reference_hashes: dict[str, str] = {}
        for name, (texts, info) in workloads.items():
            path = scratch / f"{name}.json"
            encoded_bytes = _write_workload_file(path, texts)
            workload_paths[name] = (path, info["sha256_length_framed_utf8"], encoded_bytes)
            reference_hashes[name] = reference_bits_sha256(texts)
            scratch_bytes = _scratch_size_bytes(scratch)
            if scratch_bytes > phase2d.MAX_CASE_SCRATCH_BYTES:
                raise RuntimeError("aggregate workload files exceed the existing scratch cap")
        small_query = workloads["short_queries"][0][0]
        small_query_hash = reference_bits_sha256([small_query])
        for ordinal, case in enumerate(plan):
            name = case["workload"]
            input_path, input_sha, input_file_bytes = workload_paths[name]
            key = _case_key(case, input_sha)
            previous = [sample for sample in result["samples"] if sample.get("case_key") == key]
            if any(sample.get("status") == "ok" for sample in previous):
                continue
            if time.monotonic() >= deadline:
                result["errors_and_skips"].append(
                    {
                        "case_key": key,
                        "status": "skipped_total_wall_limit",
                        "reason": "Phase 2E invocation cap reached",
                    }
                )
                stop_after_limit = True
                break
            texts, _ = workloads[name]
            spec = {
                **case,
                "dimensions": DIMENSIONS,
                "input_count": len(texts),
                "expected_sha256": reference_hashes[name],
                "small_query": small_query,
                "small_query_expected_sha256": small_query_hash,
                "trace_count": 128,
            }
            run["observed_execution_order"].append(key)
            sample = _monitor_case(
                spec,
                scratch=scratch,
                input_path=input_path,
                deadline=deadline,
                max_wall_seconds=max_case_wall_seconds,
                max_rss_bytes=max_rss_bytes,
            )
            sample.update(
                {
                    "case_key": key,
                    "workload": name,
                    "input_sha256": input_sha,
                    "input_json_bytes": input_file_bytes,
                    "variant": case["variant"],
                    "mode": case["mode"],
                    "batch_size": case["batch_size"],
                    "worker_count_requested": case["workers"],
                    "queue_capacity_requested": case["queue_capacity"],
                    "repetition": case["repetition"],
                    "index_simulation": case["index"],
                    "randomized_order_position": ordinal,
                }
            )
            result["samples"].append(sample)
            if sample["status"] != "ok":
                result["errors_and_skips"].append(sample)
                _atomic_write_json(output_path, result)
                if sample["status"] == "resource_limit" or case["mode"] == "saturation":
                    stop_after_limit = True
                    break
            else:
                result["errors_and_skips"] = [
                    error for error in result["errors_and_skips"] if error.get("case_key") != key
                ]
            _atomic_write_json(output_path, result)

    successful_keys = {
        sample["case_key"]
        for sample in result["samples"]
        if sample.get("status") == "ok" and sample.get("case_key")
    }
    section_complete = (
        all(
            _case_key(case, workload_paths[case["workload"]][1]) in successful_keys for case in plan
        )
        and not stop_after_limit
    )
    run["completed_at_utc"] = datetime.now(UTC).isoformat()
    run["elapsed_wall_seconds"] = time.monotonic() - started
    run["section_status"] = "complete" if section_complete else "partial"
    if section_complete:
        completed_sections = set(result.get("completed_sections", []))
        completed_sections.update(
            (
                "matrix",
                "microlots",
                "responsiveness",
                "gil",
                "memory",
                "saturation",
                "cancellation",
                "stages",
            )
            if section == "all"
            else (section,)
        )
        result["completed_sections"] = sorted(completed_sections)
    result["summary"] = _aggregate_summary(result["samples"])
    result["completed_at_utc"] = datetime.now(UTC).isoformat()
    result["elapsed_wall_seconds"] = time.monotonic() - started
    result["last_invocation_elapsed_wall_seconds"] = result["elapsed_wall_seconds"]
    result["sum_recorded_run_wall_seconds"] = sum(
        float(previous["elapsed_wall_seconds"])
        for previous in result["runs"]
        if previous.get("elapsed_wall_seconds") is not None
    )
    result["runs_without_completion_record"] = sum(
        previous.get("section_status") is None for previous in result["runs"]
    )
    successful_case_keys = {
        sample["case_key"]
        for sample in result["samples"]
        if sample.get("status") == "ok" and sample.get("case_key")
    }
    result["recovered_resource_attempts"] = [
        {
            "case_key": sample["case_key"],
            "initial_status": sample["status"],
            "reason": sample.get("reason"),
            "retried_successfully": sample["case_key"] in successful_case_keys,
        }
        for sample in result["samples"]
        if sample.get("status") == "resource_limit" and sample.get("case_key")
    ]
    all_sections = {
        "matrix",
        "microlots",
        "responsiveness",
        "gil",
        "memory",
        "saturation",
        "cancellation",
        "stages",
    }
    result["status"] = (
        "complete"
        if all_sections.issubset(set(result.get("completed_sections", [])))
        and not result["errors_and_skips"]
        else "partial"
    )
    result["next_action"] = (
        "Resume with --resume after checking available resources."
        if not section_complete
        else "Continue the remaining sections with --resume; do not integrate without user approval."
        if result["status"] == "partial"
        else "Review the report; do not integrate without user approval."
    )
    _atomic_write_json(output_path, result)
    return result


def _cli() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ARTIFACT_DIR / "results.json")
    parser.add_argument(
        "--section",
        choices=(
            "all",
            "matrix",
            "microlots",
            "responsiveness",
            "gil",
            "memory",
            "saturation",
            "cancellation",
            "stages",
        ),
        default="all",
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        return _worker(args.worker)
    result = run_phase2e(args.output, section=args.section, resume=args.resume)
    latest_section = result["runs"][-1].get("section_status")
    print(
        json.dumps(
            {
                "status": result["status"],
                "section_status": latest_section,
                "samples": len(result["samples"]),
                "output": str(args.output),
            }
        )
    )
    return 0 if latest_section == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(_cli())
