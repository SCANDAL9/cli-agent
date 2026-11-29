#!/usr/bin/env python3
"""Isolated end-to-end streaming primitives for the Phase 2F experiments."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import sqlite3
import statistics
import struct
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

END_OF_STREAM = object()
SQLITE_BUSY_TIMEOUT_MS = 30_000


@dataclass(frozen=True)
class StreamRecord:
    record_id: str
    text: str
    source_group: str | None = None
    group_end: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Microbatch:
    sequence: int
    records: tuple[StreamRecord, ...]
    input_utf8_bytes: int


class OversizedRecordError(ValueError):
    def __init__(self, record_id: str, actual_bytes: int, limit_bytes: int) -> None:
        super().__init__(
            f"record {record_id!r} is {actual_bytes} UTF-8 bytes, exceeding the "
            f"microbatch limit of {limit_bytes}; no truncation or dispatch was performed"
        )
        self.record_id = record_id
        self.actual_bytes = actual_bytes
        self.limit_bytes = limit_bytes


@dataclass
class SourceMetrics:
    discovered_files: int = 0
    processed_files: int = 0
    emitted_records: int = 0
    path_order_sha256: str = ""
    read_ns: int = 0
    decode_and_lines_ns: int = 0
    parse_ns: int = 0
    extraction_ns: int = 0
    source_utf8_bytes: int = 0
    max_source_file_bytes: int = 0
    max_file_records: int = 0
    file_errors: int = 0


@dataclass
class StreamState:
    window_capacity: int = 0
    permits_in_use: int = 0
    pending_batches: int = 0
    pending_records: int = 0
    pending_input_bytes: int = 0
    pending_worker_input_copy_bytes: int = 0
    pending_output_object_bytes: int = 0
    max_pending_batches: int = 0
    max_pending_records: int = 0
    max_pending_input_bytes: int = 0
    max_pending_worker_input_copy_bytes: int = 0
    max_pending_output_object_bytes: int = 0
    max_pending_retained_bytes_estimate: int = 0
    max_queue_depth: int = 0
    completed_batches: int = 0
    completed_records: int = 0
    worker_started_ns: list[int] = field(default_factory=list)
    queue_wait_ns: list[int] = field(default_factory=list)
    embedding_ns: list[int] = field(default_factory=list)
    consume_ns: list[int] = field(default_factory=list)
    output_sha256: str | None = None


def utf8_size(text: str) -> int:
    """Count UTF-8 bytes without rejecting strings routed to the Python fallback."""
    return len(text.encode("utf-8", errors="surrogatepass"))


def python_vector_bytes(vectors: Sequence[Sequence[float]]) -> int:
    """Estimate live Python storage for returned vectors, including float objects."""
    return sys.getsizeof(vectors) + sum(
        sys.getsizeof(vector) + sum(sys.getsizeof(value) for value in vector) for vector in vectors
    )


class MicrobatchIterator:
    """Build batches lazily and retain at most one overflow lookahead record."""

    def __init__(
        self,
        records: Iterable[StreamRecord],
        *,
        max_items: int,
        max_input_bytes: int,
    ) -> None:
        if max_items <= 0:
            raise ValueError("max_items must be positive")
        if max_input_bytes <= 0:
            raise ValueError("max_input_bytes must be positive")
        self._records = iter(records)
        self.max_items = max_items
        self.max_input_bytes = max_input_bytes
        self._lookahead: tuple[StreamRecord, int] | None = None
        self._sequence = 0
        self.lookahead_bytes = 0

    def __iter__(self) -> MicrobatchIterator:
        return self

    def __next__(self) -> Microbatch:
        batch: list[StreamRecord] = []
        batch_bytes = 0
        source_group: str | None = None

        while len(batch) < self.max_items:
            if self._lookahead is None:
                try:
                    record = next(self._records)
                except StopIteration:
                    break
                record_bytes = utf8_size(record.text)
            else:
                record, record_bytes = self._lookahead
                self._lookahead = None
                self.lookahead_bytes = 0

            if record_bytes > self.max_input_bytes:
                raise OversizedRecordError(record.record_id, record_bytes, self.max_input_bytes)

            if batch and (
                batch_bytes + record_bytes > self.max_input_bytes
                or record.source_group != source_group
            ):
                self._lookahead = (record, record_bytes)
                self.lookahead_bytes = record_bytes
                break

            if not batch:
                source_group = record.source_group
            batch.append(record)
            batch_bytes += record_bytes
            if record.group_end:
                break

        if not batch:
            raise StopIteration

        result = Microbatch(self._sequence, tuple(batch), batch_bytes)
        self._sequence += 1
        return result


def iter_microbatches(
    records: Iterable[StreamRecord], *, max_items: int, max_input_bytes: int
) -> Iterator[Microbatch]:
    return iter(MicrobatchIterator(records, max_items=max_items, max_input_bytes=max_input_bytes))


def iter_python_paths(source_root: Path) -> Iterator[Path]:
    """Yield Python paths in the same traversal order as production rglob."""
    from cli_agent.code_graph import EXCLUDED_DIRS

    for path in source_root.rglob("*.py"):
        if not any(part in EXCLUDED_DIRS for part in path.parts):
            yield path


def _iter_file_chunks(path: Path, project_key: str, metrics: SourceMetrics) -> Iterator[Any]:
    """Mirror CodeChunker.chunk_python_file while yielding chunks as AST traversal finds them."""
    from tree_sitter import Parser

    from cli_agent.code_graph import PY_LANGUAGE
    from cli_agent.search import CodeChunk

    try:
        start = time.perf_counter_ns()
        code_bytes = path.read_bytes()
        metrics.read_ns += time.perf_counter_ns() - start
    except Exception:
        metrics.file_errors += 1
        return

    metrics.source_utf8_bytes += len(code_bytes)
    metrics.max_source_file_bytes = max(metrics.max_source_file_bytes, len(code_bytes))

    start = time.perf_counter_ns()
    code_str = code_bytes.decode("utf-8", errors="replace")
    lines = code_str.splitlines()
    metrics.decode_and_lines_ns += time.perf_counter_ns() - start

    parser = Parser(PY_LANGUAGE)
    start = time.perf_counter_ns()
    tree = parser.parse(code_bytes)
    metrics.parse_ns += time.perf_counter_ns() - start

    covered_lines: set[int] = set()
    per_file_records = 0

    def visit(node: Any, enclosing_class: str = "") -> Iterator[Any]:
        nonlocal per_file_records
        if node.type in ("function_definition", "class_definition"):
            start_line = node.start_point[0] + 1
            end_line = node.end_point[0] + 1
            name_node = node.child_by_field_name("name")
            name = (
                name_node.text.decode("utf-8", errors="replace")
                if name_node and name_node.text
                else "anonymous"
            )
            symbol_type = "class" if node.type == "class_definition" else "function"
            if enclosing_class and symbol_type == "function":
                symbol_type = "method"
                name = f"{enclosing_class}.{name}"

            content = "\n".join(lines[start_line - 1 : end_line])
            covered_lines.update(range(start_line, end_line + 1))
            per_file_records += 1
            metrics.emitted_records += 1
            yield CodeChunk(
                file_path=str(path),
                symbol_name=name,
                symbol_type=symbol_type,
                start_line=start_line,
                end_line=end_line,
                content=content,
                project_key=project_key,
            )

            if node.type == "class_definition":
                body_node = node.child_by_field_name("body")
                if body_node:
                    for child in body_node.children:
                        yield from visit(child, enclosing_class=name)
                return

        for child in node.children:
            yield from visit(child, enclosing_class)

    yield from visit(tree.root_node)
    uncovered = [index for index in range(1, len(lines) + 1) if index not in covered_lines]
    if uncovered and lines:
        preamble_lines = lines[: min(uncovered[-1], 30)]
        if any(line.strip() and not line.strip().startswith("#") for line in preamble_lines):
            per_file_records += 1
            metrics.emitted_records += 1
            yield CodeChunk(
                file_path=str(path),
                symbol_name="<module_preamble>",
                symbol_type="module",
                start_line=1,
                end_line=len(preamble_lines),
                content="\n".join(preamble_lines),
                project_key=project_key,
            )
    metrics.processed_files += 1
    metrics.max_file_records = max(metrics.max_file_records, per_file_records)


def iter_source_records(
    source_root: Path,
    *,
    project_key: str = "phase2f-isolated",
    metrics: SourceMetrics | None = None,
) -> Iterator[StreamRecord]:
    """Stream one-file-at-a-time AST chunks in production traversal order."""
    metrics = metrics if metrics is not None else SourceMetrics()
    path_order = hashlib.sha256()
    record_index = 0
    for path in iter_python_paths(source_root):
        metrics.discovered_files += 1
        relative_path = path.relative_to(source_root).as_posix().encode("utf-8")
        path_order.update(len(relative_path).to_bytes(8, "big"))
        path_order.update(relative_path)
        group = path.as_posix()
        previous: Any | None = None
        file_chunks = iter(_iter_file_chunks(path, project_key, metrics))
        while True:
            extraction_start = time.perf_counter_ns()
            try:
                chunk = next(file_chunks)
            except StopIteration:
                metrics.extraction_ns += time.perf_counter_ns() - extraction_start
                break
            metrics.extraction_ns += time.perf_counter_ns() - extraction_start
            if previous is not None:
                yield StreamRecord(
                    record_id=str(record_index),
                    text=previous.content,
                    source_group=group,
                    metadata={
                        "file_path": previous.file_path,
                        "symbol_name": previous.symbol_name,
                        "symbol_type": previous.symbol_type,
                        "start_line": previous.start_line,
                        "end_line": previous.end_line,
                        "project_key": previous.project_key,
                    },
                )
                record_index += 1
            previous = chunk
        if previous is not None:
            yield StreamRecord(
                record_id=str(record_index),
                text=previous.content,
                source_group=group,
                group_end=True,
                metadata={
                    "file_path": previous.file_path,
                    "symbol_name": previous.symbol_name,
                    "symbol_type": previous.symbol_type,
                    "start_line": previous.start_line,
                    "end_line": previous.end_line,
                    "project_key": previous.project_key,
                },
            )
            record_index += 1
    metrics.path_order_sha256 = path_order.hexdigest()


def iter_replicated_records(
    factory: Callable[[], Iterable[StreamRecord]], count: int
) -> Iterator[StreamRecord]:
    """Repeat a one-pass source by reopening it; never cache its text records."""
    if count < 0:
        raise ValueError("count cannot be negative")
    produced = 0
    while produced < count:
        cycle_count = 0
        for record in factory():
            if produced >= count:
                return
            yield StreamRecord(
                record_id=str(produced),
                text=record.text,
                source_group=f"replica-{produced // 32:06d}",
                group_end=(produced % 32 == 31 or produced == count - 1),
                metadata={
                    "file_path": f"replicated/{produced // 32:06d}.py",
                    "symbol_name": f"chunk_{produced:07d}",
                    "symbol_type": "chunk",
                    "start_line": 1,
                    "end_line": max(1, record.text.count("\n") + 1),
                    "project_key": "phase2f-isolated",
                },
            )
            produced += 1
            cycle_count += 1
        if cycle_count == 0 and produced < count:
            raise ValueError("cannot replicate an empty source")


def iter_synthetic_records(
    lengths: Sequence[int], *, count: int, mode: str, seed: int
) -> Iterator[StreamRecord]:
    """Generate length-matched test text incrementally from a small length profile."""
    import random

    if mode not in {"repeated", "distinct"}:
        raise ValueError("mode must be 'repeated' or 'distinct'")
    if count < 0 or (count and not lengths):
        raise ValueError("count must be non-negative and lengths non-empty when count > 0")
    rng = random.Random(seed)
    unicode_tail = " café cafe\u0301 Ελληνικά кириллица العربية 東京 🙂 "
    repeated_pattern = unicode_tail + "authentication token database query async task pytest "
    for index in range(count):
        target_length = lengths[index % len(lengths)]
        if mode == "repeated":
            pattern = repeated_pattern
        else:
            serial = index * 1_000_003 + rng.randrange(1_000_000)
            pattern = (
                unicode_tail
                + f"module{serial:09d} authToken{serial:09d} databaseQuery{serial:09d} "
                f"feature{serial:09d} request{serial:09d}"
            )
        text = (pattern * math.ceil(target_length / len(pattern)))[:target_length]
        yield StreamRecord(
            record_id=str(index),
            text=text,
            source_group=f"synthetic-{index // 32:06d}",
            group_end=(index % 32 == 31 or index == count - 1),
            metadata={
                "file_path": f"synthetic/{index // 32:06d}.py",
                "symbol_name": f"chunk_{index:07d}",
                "symbol_type": "chunk",
                "start_line": 1,
                "end_line": max(1, text.count("\n") + 1),
                "project_key": "phase2f-isolated",
            },
        )


def update_vector_digest(digest: Any, vector: Sequence[float]) -> None:
    digest.update(struct.pack(">Q", len(vector)))
    for value in vector:
        digest.update(struct.pack(">d", value))


def summarize_ns(samples: Sequence[int]) -> dict[str, int | float | None]:
    if not samples:
        return {
            "n": 0,
            "median_ns": None,
            "p95_nearest_rank_ns": None,
            "mad_ns": None,
            "iqr_ns": None,
        }
    ordered = sorted(samples)
    median = statistics.median(ordered)
    quartiles = (
        statistics.quantiles(ordered, n=4, method="inclusive")
        if len(ordered) > 1
        else [ordered[0]] * 3
    )
    return {
        "n": len(ordered),
        "median_ns": median,
        "p95_nearest_rank_ns": ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)],
        "mad_ns": statistics.median(abs(value - median) for value in ordered),
        "iqr_ns": quartiles[2] - quartiles[0],
        "max_ns": ordered[-1],
    }


async def run_embedding_stream(
    records: Iterable[StreamRecord],
    *,
    embed_batch: Callable[[list[str], int], list[list[float]]],
    dimensions: int = 64,
    max_batch_items: int = 64,
    max_batch_bytes: int = 1_048_576,
    queue_capacity: int = 2,
    executor: Any = None,
    use_worker: bool = False,
    consume_batch: Callable[[tuple[StreamRecord, ...], list[list[float]]], None] | None = None,
    state: StreamState | None = None,
) -> dict[str, Any]:
    """Embed a lazy record stream with bounded queue, ordered consumption, and checksums."""
    if queue_capacity <= 0:
        raise ValueError("queue_capacity must be positive")
    if use_worker and executor is None:
        raise RuntimeError("worker stream requires an executor")

    state = state if state is not None else StreamState()
    batches = MicrobatchIterator(
        records, max_items=max_batch_items, max_input_bytes=max_batch_bytes
    )
    queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=queue_capacity)
    state.window_capacity = queue_capacity + 1
    window = asyncio.Semaphore(state.window_capacity)
    digest = hashlib.sha256()
    total_input_bytes = 0
    start_ns = time.perf_counter_ns()
    completed_worker_future: asyncio.Future[Any] | None = None

    def release_batch(batch: Microbatch) -> None:
        state.pending_batches -= 1
        state.pending_records -= len(batch.records)
        state.pending_input_bytes -= batch.input_utf8_bytes
        state.permits_in_use -= 1
        window.release()

    def update_max_retained_bytes() -> None:
        retained = (
            state.pending_input_bytes
            + batches.lookahead_bytes
            + state.pending_worker_input_copy_bytes
            + state.pending_output_object_bytes
        )
        state.max_pending_retained_bytes_estimate = max(
            state.max_pending_retained_bytes_estimate, retained
        )

    async def producer() -> None:
        nonlocal total_input_bytes
        sequence = 0
        while True:
            await window.acquire()
            state.permits_in_use += 1
            batch: Microbatch | None = None
            recorded = False
            enqueued = False
            try:
                try:
                    batch = next(batches)
                except StopIteration:
                    state.permits_in_use -= 1
                    window.release()
                    break
                state.pending_batches += 1
                recorded = True
                state.pending_records += len(batch.records)
                state.pending_input_bytes += batch.input_utf8_bytes
                total_input_bytes += batch.input_utf8_bytes
                state.max_pending_batches = max(state.max_pending_batches, state.pending_batches)
                state.max_pending_records = max(state.max_pending_records, state.pending_records)
                state.max_pending_input_bytes = max(
                    state.max_pending_input_bytes,
                    state.pending_input_bytes + batches.lookahead_bytes,
                )
                update_max_retained_bytes()
                await queue.put((sequence, batch, time.perf_counter_ns()))
                enqueued = True
                sequence += 1
                state.max_queue_depth = max(state.max_queue_depth, queue.qsize())
            except BaseException:
                if not enqueued:
                    if recorded and batch is not None:
                        state.pending_batches -= 1
                        state.pending_records -= len(batch.records)
                        state.pending_input_bytes -= batch.input_utf8_bytes
                    state.permits_in_use -= 1
                    window.release()
                raise
        await queue.put(END_OF_STREAM)

    async def embed_one(batch: Microbatch) -> tuple[list[list[float]], int, int, int]:
        nonlocal completed_worker_future
        texts = [record.text for record in batch.records]
        started = time.perf_counter_ns()
        if use_worker:
            copy_bytes = batch.input_utf8_bytes
            state.pending_worker_input_copy_bytes += copy_bytes
            state.max_pending_worker_input_copy_bytes = max(
                state.max_pending_worker_input_copy_bytes,
                state.pending_worker_input_copy_bytes,
            )
            update_max_retained_bytes()
            loop = asyncio.get_running_loop()
            completed_worker_future = loop.run_in_executor(executor, embed_batch, texts, dimensions)
            try:
                vectors = await asyncio.shield(completed_worker_future)
            except asyncio.CancelledError:
                # A coroutine cancellation cannot stop a running native call. Wait for it,
                # discard the result, and only then let TaskGroup release the worker owner.
                try:
                    await asyncio.shield(completed_worker_future)
                except BaseException:
                    pass
                raise
            finally:
                state.pending_worker_input_copy_bytes -= copy_bytes
        else:
            vectors = embed_batch(texts, dimensions)
        output_bytes = python_vector_bytes(vectors)
        state.pending_output_object_bytes += output_bytes
        state.max_pending_output_object_bytes = max(
            state.max_pending_output_object_bytes,
            state.pending_output_object_bytes,
        )
        update_max_retained_bytes()
        finished = time.perf_counter_ns()
        return vectors, started, finished, output_bytes

    async def consumer() -> None:
        while True:
            item = await queue.get()
            if item is END_OF_STREAM:
                queue.task_done()
                return
            _sequence, batch, enqueued_ns = item
            consume_started = time.perf_counter_ns()
            output_bytes = 0
            try:
                vectors, started, finished, output_bytes = await embed_one(batch)
                if len(vectors) != len(batch.records):
                    raise ValueError(
                        f"embedder returned {len(vectors)} vectors for {len(batch.records)} records"
                    )
                state.worker_started_ns.append(started)
                state.queue_wait_ns.append(max(0, started - enqueued_ns))
                state.embedding_ns.append(max(0, finished - started))
                for vector in vectors:
                    update_vector_digest(digest, vector)
                if consume_batch is not None:
                    consume_batch(batch.records, vectors)
                state.completed_batches += 1
                state.completed_records += len(batch.records)
            finally:
                state.pending_output_object_bytes -= output_bytes
                state.consume_ns.append(time.perf_counter_ns() - consume_started)
                release_batch(batch)
                queue.task_done()

    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(producer(), name="phase2f-producer")
            group.create_task(consumer(), name="phase2f-consumer")
        finish = getattr(consume_batch, "finish", None)
        if callable(finish):
            finish()
    except BaseException:
        # Release permits owned by queued batches. The active consumer releases its own
        # batch in `finally`; the producer releases any permit it had not enqueued.
        while not queue.empty():
            item = queue.get_nowait()
            queue.task_done()
            if item is not END_OF_STREAM:
                _sequence, batch, _enqueued_ns = item
                release_batch(batch)
        abort = getattr(consume_batch, "abort", None)
        if callable(abort):
            abort()
        raise

    state.output_sha256 = digest.hexdigest()
    if state.permits_in_use != 0 or state.pending_batches != 0:
        raise RuntimeError("stream ended with unreleased permits or pending batches")
    elapsed_ns = time.perf_counter_ns() - start_ns
    return {
        "input_count": state.completed_records,
        "batch_count": state.completed_batches,
        "input_utf8_bytes": total_input_bytes,
        "output_vector_bits_sha256": state.output_sha256,
        "wall_ns": elapsed_ns,
        "throughput_records_per_second": (
            state.completed_records / (elapsed_ns / 1_000_000_000) if elapsed_ns else None
        ),
        "window_capacity": state.window_capacity,
        "max_pending_batches": state.max_pending_batches,
        "max_pending_records": state.max_pending_records,
        "max_pending_input_bytes_including_lookahead": state.max_pending_input_bytes,
        "max_pending_worker_input_copy_bytes": state.max_pending_worker_input_copy_bytes,
        "max_pending_output_object_bytes": state.max_pending_output_object_bytes,
        "max_pending_retained_bytes_estimate": state.max_pending_retained_bytes_estimate,
        "max_queue_depth": state.max_queue_depth,
        "queue_wait": summarize_ns(state.queue_wait_ns),
        "embedding": summarize_ns(state.embedding_ns),
        "consume": summarize_ns(state.consume_ns),
        "all_permits_released": state.permits_in_use == 0,
        "all_batches_consumed": state.pending_batches == 0,
    }


class IsolatedSQLiteSink:
    """Thread-confined disposable SQLite/FTS5 sink with one transaction per source file."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(
            path,
            timeout=SQLITE_BUSY_TIMEOUT_MS / 1000,
        )
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.execute(
            """CREATE TABLE code_chunks (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   project_key TEXT NOT NULL,
                   file_path TEXT NOT NULL,
                   symbol_name TEXT NOT NULL,
                   symbol_type TEXT NOT NULL,
                   start_line INTEGER NOT NULL,
                   end_line INTEGER NOT NULL,
                   content TEXT NOT NULL,
                   embedding TEXT,
                   created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
               )"""
        )
        self.connection.execute(
            """CREATE VIRTUAL TABLE code_chunks_fts USING fts5(
                   content, symbol_name, file_path,
                   content='code_chunks', content_rowid='id'
               )"""
        )
        self.current_group: str | None = None
        self.row_insert_ns: list[int] = []
        self.vector_json_ns: list[int] = []
        self.commit_ns: list[int] = []
        self.fts_ns: list[int] = []

    def __call__(self, records: tuple[StreamRecord, ...], vectors: list[list[float]]) -> None:
        if len(records) != len(vectors):
            raise ValueError("SQLite sink received mismatched records and vectors")
        if not records:
            return
        group = records[0].source_group
        if group is None or any(record.source_group != group for record in records):
            raise ValueError("SQLite batches must contain one non-empty source group")
        if self.current_group is None:
            self.current_group = group
            metadata = records[0].metadata
            self.connection.execute(
                "DELETE FROM code_chunks WHERE project_key = ? AND file_path = ?",
                (metadata["project_key"], metadata["file_path"]),
            )
            self.connection.execute(
                "DELETE FROM code_chunks_fts WHERE file_path = ?",
                (metadata["file_path"],),
            )
        elif self.current_group != group:
            raise RuntimeError("file boundary was not committed before the next group")

        group_end_seen = False
        for record, vector in zip(records, vectors, strict=True):
            metadata = record.metadata
            json_start = time.perf_counter_ns()
            encoded_vector = json.dumps(vector) if vector else None
            self.vector_json_ns.append(time.perf_counter_ns() - json_start)
            row_start = time.perf_counter_ns()
            cursor = self.connection.execute(
                """INSERT INTO code_chunks (
                       project_key, file_path, symbol_name, symbol_type,
                       start_line, end_line, content, embedding
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    metadata["project_key"],
                    metadata["file_path"],
                    metadata["symbol_name"],
                    metadata["symbol_type"],
                    metadata["start_line"],
                    metadata["end_line"],
                    record.text,
                    encoded_vector,
                ),
            )
            self.row_insert_ns.append(time.perf_counter_ns() - row_start)
            fts_start = time.perf_counter_ns()
            self.connection.execute(
                "INSERT INTO code_chunks_fts (rowid, content, symbol_name, file_path) VALUES (?, ?, ?, ?)",
                (cursor.lastrowid, record.text, metadata["symbol_name"], metadata["file_path"]),
            )
            self.fts_ns.append(time.perf_counter_ns() - fts_start)
            group_end_seen = group_end_seen or record.group_end

        if group_end_seen:
            commit_start = time.perf_counter_ns()
            self.connection.commit()
            self.commit_ns.append(time.perf_counter_ns() - commit_start)
            self.current_group = None

    def abort(self) -> None:
        if self.connection.in_transaction:
            self.connection.rollback()
        self.current_group = None

    def finish(self) -> None:
        if self.current_group is not None or self.connection.in_transaction:
            raise RuntimeError("stream ended before the final source-file transaction boundary")

    def close(self) -> None:
        self.abort()
        self.connection.close()

    def content_digest(self) -> tuple[int, str]:
        digest = hashlib.sha256()
        count = 0
        cursor = self.connection.execute(
            """SELECT file_path, symbol_name, content, embedding FROM code_chunks
               ORDER BY file_path, symbol_name, content"""
        )
        for row in cursor:
            file_path, symbol, content, encoded = row
            vector = json.loads(encoded) if encoded else []
            payload = json.dumps(
                [file_path, symbol, content, vector],
                ensure_ascii=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("ascii")
            digest.update(struct.pack(">Q", len(payload)))
            digest.update(payload)
            count += 1
        return count, digest.hexdigest()

    def fts_search(self, query: str, limit: int = 10) -> list[tuple[str, str, str]]:
        from cli_agent.search import sanitize_fts5_query

        match = sanitize_fts5_query(query)
        if not match:
            return []
        rows = self.connection.execute(
            """SELECT code_chunks.file_path, code_chunks.symbol_name, code_chunks.content
               FROM code_chunks_fts JOIN code_chunks ON code_chunks.id = code_chunks_fts.rowid
               WHERE code_chunks_fts MATCH ? ORDER BY bm25(code_chunks_fts) LIMIT ?""",
            (match, limit),
        )
        return [(str(path), str(symbol), str(content)) for path, symbol, content in rows]


def file_hash_manifest(source_root: Path) -> dict[str, Any]:
    """Hash a source tree using the Phase 0 path/size/content framing."""
    digest = hashlib.sha256()
    files: list[dict[str, Any]] = []
    total_bytes = 0
    for path in sorted(iter_python_paths(source_root)):
        data = path.read_bytes()
        relative = path.relative_to(source_root.parent.parent).as_posix()
        file_digest = hashlib.sha256(data).hexdigest()
        files.append({"path": relative, "bytes": len(data), "sha256": file_digest})
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(data)).encode("ascii"))
        digest.update(b"\0")
        digest.update(bytes.fromhex(file_digest))
        digest.update(b"\n")
        total_bytes += len(data)
    return {
        "file_count": len(files),
        "total_bytes": total_bytes,
        "sha256": digest.hexdigest(),
        "files": files,
    }


def make_dispatcher(native_module: Any = None, *, release_gil: bool = True) -> Any:
    """Build the existing Phase 2D dispatcher around Prototype B or Python fallback."""
    from phase2d_compat_dispatch import Phase2DDispatcher

    from cli_agent.search import FastLocalEmbeddingProvider

    if native_module is None:
        return Phase2DDispatcher(
            native_module=None,
            reference_factory=FastLocalEmbeddingProvider,
        )

    from phase2e_concurrency import _NativeFacade

    facade = _NativeFacade(native_module, release_gil, FastLocalEmbeddingProvider)
    return Phase2DDispatcher(
        native_module=facade,
        reference_factory=FastLocalEmbeddingProvider,
    )


def reference_bits_sha256(
    records: Iterable[StreamRecord],
    embed_batch: Callable[[list[str], int], list[list[float]]],
    *,
    dimensions: int = 64,
    batch_items: int = 64,
    batch_bytes: int = 1_048_576,
) -> tuple[int, str]:
    """Compute the reference checksum online without retaining vectors or input texts."""
    digest = hashlib.sha256()
    count = 0
    for batch in iter_microbatches(records, max_items=batch_items, max_input_bytes=batch_bytes):
        vectors = embed_batch([record.text for record in batch.records], dimensions)
        if len(vectors) != len(batch.records):
            raise ValueError("reference embedder returned a mismatched vector count")
        for vector in vectors:
            update_vector_digest(digest, vector)
        count += len(vectors)
    return count, digest.hexdigest()
