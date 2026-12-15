from __future__ import annotations

import asyncio
import hashlib
import itertools
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Timer
from types import SimpleNamespace

import pytest

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(EXPERIMENT_ROOT / "bench"))

import phase2f_streaming as streaming  # noqa: E402
import run_phase2f  # noqa: E402
from phase2d_compat_dispatch import Phase2DDispatcher  # noqa: E402

from cli_agent.search import CodeChunker, FastLocalEmbeddingProvider  # noqa: E402


def test_microbatches_are_lazy_ordered_and_bounded_by_items_and_utf8_bytes() -> None:
    touched: list[int] = []

    def records():
        for index, text in enumerate(("aa", "東京", "b", "ccc")):
            touched.append(index)
            yield streaming.StreamRecord(str(index), text)

    batches = streaming.iter_microbatches(records(), max_items=3, max_input_bytes=8)
    first = next(batches)

    assert touched == [0, 1, 2]
    assert [record.record_id for record in first.records] == ["0", "1"]
    assert first.input_utf8_bytes == 8

    remaining = list(batches)
    assert [[record.record_id for record in batch.records] for batch in remaining] == [["2", "3"]]
    assert [record.record_id for batch in (first, *remaining) for record in batch.records] == [
        "0",
        "1",
        "2",
        "3",
    ]


def test_oversized_single_record_is_explicitly_rejected_without_splitting() -> None:
    source = iter((streaming.StreamRecord("large", "東京東京"),))
    batches = streaming.iter_microbatches(source, max_items=2, max_input_bytes=8)

    with pytest.raises(streaming.OversizedRecordError) as error:
        next(batches)

    assert error.value.record_id == "large"
    assert error.value.actual_bytes == 12
    assert error.value.limit_bytes == 8


def test_microbatch_generator_does_not_prefetch_a_later_record() -> None:
    seen: list[int] = []

    def source():
        for index in itertools.count():
            seen.append(index)
            yield streaming.StreamRecord(str(index), "x")

    batches = streaming.iter_microbatches(source(), max_items=2, max_input_bytes=2)
    batch = next(batches)

    assert [record.record_id for record in batch.records] == ["0", "1"]
    assert seen == [0, 1]


def test_stream_chunk_extraction_matches_the_production_chunker(tmp_path: Path) -> None:
    source = tmp_path / "module.py"
    source.write_text(
        "# header\nclass Outer:\n    def method(self):\n        def nested():\n            return 1\n        return nested()\n\ndef top():\n    return 2\n",
        encoding="utf-8",
    )
    expected = CodeChunker.chunk_python_file(source, "test-project")
    metrics = streaming.SourceMetrics()
    actual = list(streaming._iter_file_chunks(source, "test-project", metrics))

    assert [
        (
            item.file_path,
            item.symbol_name,
            item.symbol_type,
            item.start_line,
            item.end_line,
            item.content,
        )
        for item in actual
    ] == [
        (
            item.file_path,
            item.symbol_name,
            item.symbol_type,
            item.start_line,
            item.end_line,
            item.content,
        )
        for item in expected
    ]
    assert metrics.processed_files == 1
    assert metrics.emitted_records == len(expected)


def test_async_worker_pipeline_checksums_and_bounds_pending_batches() -> None:
    records = [streaming.StreamRecord(str(index), f"auth token {index}") for index in range(19)]
    expected = hashlib.sha256()
    for record in records:
        vector = FastLocalEmbeddingProvider()._hash_embed(record.text)
        streaming.update_vector_digest(expected, vector)

    def embed_batch(texts: list[str], dimensions: int) -> list[list[float]]:
        provider = FastLocalEmbeddingProvider(dimensions=dimensions)
        return [provider._hash_embed(text) for text in texts]

    async def run() -> tuple[dict[str, object], streaming.StreamState]:
        state = streaming.StreamState()
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = await streaming.run_embedding_stream(
                iter(records),
                embed_batch=embed_batch,
                max_batch_items=3,
                max_batch_bytes=128,
                queue_capacity=2,
                executor=executor,
                use_worker=True,
                state=state,
            )
        return result, state

    result, state = asyncio.run(run())

    assert result["input_count"] == 19
    assert result["output_vector_bits_sha256"] == expected.hexdigest()
    assert result["max_pending_batches"] <= 3
    assert result["max_queue_depth"] <= 2
    assert result["all_permits_released"] is True
    assert state.pending_input_bytes == 0


def test_worker_pipeline_accounts_for_live_output_and_ffi_input_bytes() -> None:
    state = streaming.StreamState()

    async def run() -> dict[str, object]:
        with ThreadPoolExecutor(max_workers=1) as executor:
            return await streaming.run_embedding_stream(
                [streaming.StreamRecord("one", "auth")],
                embed_batch=lambda texts, dimensions: [[0.25] * dimensions for _ in texts],
                dimensions=2,
                max_batch_items=1,
                max_batch_bytes=16,
                queue_capacity=2,
                executor=executor,
                use_worker=True,
                state=state,
            )

    result = asyncio.run(run())

    assert result["max_pending_input_bytes_including_lookahead"] == 4
    assert result["max_pending_output_object_bytes"] > 0
    assert result["max_pending_retained_bytes_estimate"] >= (
        result["max_pending_input_bytes_including_lookahead"]
        + result["max_pending_output_object_bytes"]
    )
    assert result["max_pending_retained_bytes_estimate"] >= (
        result["max_pending_input_bytes_including_lookahead"]
        + result["max_pending_worker_input_copy_bytes"]
    )
    assert result["max_pending_worker_input_copy_bytes"] == 4
    assert state.pending_output_object_bytes == 0
    assert state.pending_worker_input_copy_bytes == 0


def test_embedding_case_reports_total_wall_separately_from_pipeline_wall() -> None:
    records = [streaming.StreamRecord("one", "auth token")]
    dispatcher = SimpleNamespace(
        embed_texts=lambda texts, dimensions: [
            FastLocalEmbeddingProvider(dimensions=dimensions)._hash_embed(text) for text in texts
        ]
    )
    _, expected = streaming.reference_bits_sha256(
        records, dispatcher.embed_texts, dimensions=64, batch_items=1, batch_bytes=128
    )

    result = run_phase2f._run_embedding_case(
        factory=lambda: iter(records),
        dispatcher=dispatcher,
        variant="python_incremental",
        batch_items=1,
        batch_bytes=128,
        materialize=True,
        expected_sha256=expected,
    )

    assert result["exact_reference_match"] is True
    assert result["case_wall_ns"] >= result["pipeline_wall_ns"]
    assert result["wall_ns"] == result["case_wall_ns"]


def test_checkpoint_fingerprint_binds_extension_and_effective_environment() -> None:
    metadata = {
        "schema": "phase2f-test",
        "seed": 11,
        "phase2f_code_sha256": "code-a",
        "randomized_case_order": [{"index": 0}],
        "environment": {"python": "3.12", "nix": "2.30"},
        "git": {"head": "abc", "relevant_diff_sha256": "diff"},
        "prototype_b_extension": {"sha256": "extension-a"},
        "phase2f_source_inputs": {"source_sha256": "source-a"},
        "legacy_untracked_inputs_required_by_pre_phase2f_harnesses": [],
        "limits": {"queue_capacity": 2},
    }

    original = run_phase2f._checkpoint_fingerprint(metadata)
    changed = {
        **metadata,
        "prototype_b_extension": {"sha256": "extension-b"},
    }

    assert run_phase2f._checkpoint_fingerprint(changed) != original
    assert run_phase2f._checkpoint_fingerprint(metadata) == original


def test_git_metadata_preserves_leading_status_columns_in_first_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(arguments, **_kwargs):
        if arguments[1:3] == ["status", "--short"]:
            return SimpleNamespace(
                returncode=0,
                stdout=" M docs/plan/roadmap.md\n?? scripts/performance",
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(run_phase2f, "_run_version", lambda _arguments: "commit")
    monkeypatch.setattr(run_phase2f.subprocess, "run", fake_run)

    metadata = run_phase2f._git_metadata()

    assert metadata["dirty_paths"] == ["docs/plan/roadmap.md", "scripts/performance"]


def test_event_loop_monitor_starts_heartbeat_before_sync_blocking_operation() -> None:
    async def operation() -> str:
        time.sleep(0.04)
        return "done"

    async def query() -> None:
        return None

    value, measurements = asyncio.run(run_phase2f._monitor_async_operation(operation, query))

    assert value == "done"
    assert measurements["heartbeat_samples"] >= 1
    assert measurements["heartbeat_delay"]["max_ns"] >= 20_000_000


def test_oversized_record_is_classified_as_expected_rejection_not_mismatch() -> None:
    dispatcher = SimpleNamespace(
        embed_texts=lambda texts, dimensions: [
            FastLocalEmbeddingProvider(dimensions=dimensions)._hash_embed(text) for text in texts
        ]
    )
    records = [streaming.StreamRecord("too-large", "auth token")]
    _, expected = streaming.reference_bits_sha256(
        records, dispatcher.embed_texts, dimensions=64, batch_items=1, batch_bytes=128
    )

    result = run_phase2f._run_embedding_case(
        factory=lambda: iter(records),
        dispatcher=dispatcher,
        variant="python_incremental",
        batch_items=1,
        batch_bytes=1,
        materialize=False,
        expected_sha256=expected,
    )

    assert result["measurement_status"] == "expected_oversized_rejection"
    assert result["exact_reference_match"] is None
    assert "exceeding the microbatch limit" in result["error"]


def test_source_records_preserve_production_file_and_chunk_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "b.py").write_text("def second():\n    return 2\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("def first():\n    return 1\n", encoding="utf-8")
    production_order = [tmp_path / "b.py", tmp_path / "a.py"]
    monkeypatch.setattr(Path, "rglob", lambda _self, _pattern: iter(production_order))

    expected = []
    for path in production_order:
        expected.extend(
            (str(path), chunk.symbol_name, chunk.content)
            for chunk in CodeChunker.chunk_python_file(path, "test")
        )
    records = list(streaming.iter_source_records(tmp_path, project_key="test"))

    assert [
        (record.metadata["file_path"], record.metadata["symbol_name"], record.text)
        for record in records
    ] == expected
    assert [record.group_end for record in records] == [True, True]


def test_oversized_pipeline_fails_before_embedding_and_releases_permits() -> None:
    called = False
    state = streaming.StreamState()

    def embed_batch(texts: list[str], dimensions: int) -> list[list[float]]:
        nonlocal called
        called = True
        return [[0.0] * dimensions for _text in texts]

    async def run() -> None:
        await streaming.run_embedding_stream(
            [streaming.StreamRecord("large", "東京東京")],
            embed_batch=embed_batch,
            max_batch_items=4,
            max_batch_bytes=8,
            state=state,
        )

    with pytest.raises(ExceptionGroup) as error:
        asyncio.run(run())

    assert isinstance(error.value.exceptions[0], streaming.OversizedRecordError)
    assert called is False
    assert state.permits_in_use == 0
    assert state.pending_batches == 0


def test_cancelled_native_call_is_joined_before_stream_returns() -> None:
    started = Event()
    release = Event()
    finished = Event()
    state = streaming.StreamState()

    def embed_batch(texts: list[str], dimensions: int) -> list[list[float]]:
        started.set()
        release.wait(timeout=2)
        finished.set()
        return [[0.0] * dimensions for _text in texts]

    async def run() -> None:
        with ThreadPoolExecutor(max_workers=1) as executor:
            task = asyncio.create_task(
                streaming.run_embedding_stream(
                    [streaming.StreamRecord("one", "auth token")],
                    embed_batch=embed_batch,
                    max_batch_items=1,
                    max_batch_bytes=128,
                    queue_capacity=2,
                    executor=executor,
                    use_worker=True,
                    state=state,
                )
            )
            while not started.is_set():
                await asyncio.sleep(0.001)
            task.cancel()
            await asyncio.sleep(0.01)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    assert finished.is_set()
    assert state.permits_in_use == 0
    assert state.pending_batches == 0


def test_sqlite_sink_rolls_back_failed_file_and_can_restart(tmp_path: Path) -> None:
    sink = streaming.IsolatedSQLiteSink(tmp_path / "isolated.sqlite")
    record = streaming.StreamRecord(
        "one",
        "authentication token",
        source_group="file-a",
        group_end=False,
        metadata={
            "file_path": "src/a.py",
            "symbol_name": "function_a",
            "symbol_type": "function",
            "start_line": 1,
            "end_line": 2,
            "project_key": "test",
        },
    )
    vector = FastLocalEmbeddingProvider()._hash_embed(record.text)

    class FailingSink:
        def __call__(self, records, vectors) -> None:
            sink(records, vectors)
            raise RuntimeError("simulated consumer failure")

        def abort(self) -> None:
            sink.abort()

    async def run_bad() -> None:
        await streaming.run_embedding_stream(
            [record],
            embed_batch=lambda texts, dimensions: [vector],
            max_batch_items=1,
            max_batch_bytes=128,
            consume_batch=FailingSink(),
        )

    with pytest.raises(ExceptionGroup):
        asyncio.run(run_bad())
    assert sink.connection.execute("SELECT count(*) FROM code_chunks").fetchone()[0] == 0

    complete = streaming.StreamRecord(
        record.record_id,
        record.text,
        source_group=record.source_group,
        group_end=True,
        metadata=record.metadata,
    )

    async def run_good() -> None:
        await streaming.run_embedding_stream(
            [complete],
            embed_batch=lambda texts, dimensions: [vector],
            max_batch_items=1,
            max_batch_bytes=128,
            consume_batch=sink,
        )

    asyncio.run(run_good())
    assert sink.content_digest()[0] == 1
    assert sink.fts_search("authentication") == [("src/a.py", "function_a", "authentication token")]
    sink.close()


def test_sqlite_sink_matches_production_wal_and_busy_timeout(tmp_path: Path) -> None:
    sink = streaming.IsolatedSQLiteSink(tmp_path / "storage-settings.sqlite")
    try:
        assert sink.connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert sink.connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert sink.connection.execute("PRAGMA busy_timeout").fetchone()[0] == 30_000
    finally:
        sink.close()


def test_cancel_request_during_synchronous_source_waits_for_source_stage() -> None:
    stage_started = Event()
    cancel_queued = Event()
    state = streaming.StreamState()

    def source():
        stage_started.set()
        time.sleep(0.05)
        yield streaming.StreamRecord("after-read-parse", "auth token")

    def embed_batch(texts: list[str], dimensions: int) -> list[list[float]]:
        return [[0.0] * dimensions for _text in texts]

    async def run() -> None:
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(
            streaming.run_embedding_stream(
                source(),
                embed_batch=embed_batch,
                max_batch_items=1,
                max_batch_bytes=128,
                state=state,
            )
        )

        def request_cancel() -> None:
            stage_started.wait(timeout=1)
            cancel_queued.set()
            loop.call_soon_threadsafe(task.cancel)

        timer = Timer(0.01, request_cancel)
        timer.start()
        with pytest.raises(asyncio.CancelledError):
            await task
        timer.join()

    asyncio.run(run())
    assert cancel_queued.is_set()
    assert state.permits_in_use == 0


def test_cancel_during_sync_persistence_observes_commit_then_releases_window(
    tmp_path: Path,
) -> None:
    sink = streaming.IsolatedSQLiteSink(tmp_path / "cancel-persist.sqlite")
    started = Event()
    cancel_queued = Event()
    state = streaming.StreamState()
    record = streaming.StreamRecord(
        "persisted",
        "database transaction",
        source_group="file-a",
        group_end=True,
        metadata={
            "file_path": "src/a.py",
            "symbol_name": "function_a",
            "symbol_type": "function",
            "start_line": 1,
            "end_line": 1,
            "project_key": "test",
        },
    )

    class SlowSyncSink:
        def __call__(self, records, vectors) -> None:
            sink(records, vectors)
            started.set()
            time.sleep(0.05)

        def abort(self) -> None:
            sink.abort()

    async def run() -> None:
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(
            streaming.run_embedding_stream(
                [record],
                embed_batch=lambda texts, dimensions: [[0.0] * dimensions],
                max_batch_items=1,
                max_batch_bytes=128,
                consume_batch=SlowSyncSink(),
                state=state,
            )
        )

        def cancel_when_persisting() -> None:
            started.wait(timeout=1)
            cancel_queued.set()
            loop.call_soon_threadsafe(task.cancel)

        timer = Timer(0.01, cancel_when_persisting)
        timer.start()
        with pytest.raises(asyncio.CancelledError):
            await task
        timer.join()

    asyncio.run(run())
    assert cancel_queued.is_set()
    assert sink.connection.execute("SELECT count(*) FROM code_chunks").fetchone()[0] == 1
    assert state.permits_in_use == 0
    sink.close()


def test_worker_error_propagates_and_releases_all_permits() -> None:
    state = streaming.StreamState()

    def broken_embedder(texts: list[str], dimensions: int) -> list[list[float]]:
        raise RuntimeError("simulated native worker failure")

    async def run() -> None:
        with ThreadPoolExecutor(max_workers=1) as executor:
            await streaming.run_embedding_stream(
                [streaming.StreamRecord("one", "auth token")],
                embed_batch=broken_embedder,
                max_batch_items=1,
                max_batch_bytes=128,
                executor=executor,
                use_worker=True,
                state=state,
            )

    with pytest.raises(ExceptionGroup) as error:
        asyncio.run(run())
    assert isinstance(error.value.exceptions[0], RuntimeError)
    assert str(error.value.exceptions[0]) == "simulated native worker failure"
    assert state.permits_in_use == 0
    assert state.pending_batches == 0


def test_producer_error_cancels_consumer_and_drains_queued_work() -> None:
    state = streaming.StreamState()
    calls = 0

    def source():
        yield streaming.StreamRecord("one", "auth token")
        raise LookupError("simulated producer failure")

    def embed_batch(texts: list[str], dimensions: int) -> list[list[float]]:
        nonlocal calls
        calls += len(texts)
        return [[0.0] * dimensions for _text in texts]

    async def run() -> None:
        await streaming.run_embedding_stream(
            source(),
            embed_batch=embed_batch,
            max_batch_items=1,
            max_batch_bytes=128,
            queue_capacity=1,
            state=state,
        )

    with pytest.raises(ExceptionGroup) as error:
        asyncio.run(run())
    assert isinstance(error.value.exceptions[0], LookupError)
    assert str(error.value.exceptions[0]) == "simulated producer failure"
    assert calls in {0, 1}
    assert state.permits_in_use == 0
    assert state.pending_batches == 0


def test_existing_dispatcher_falls_back_without_an_extension() -> None:
    dispatcher = Phase2DDispatcher(
        native_module=None,
        reference_factory=FastLocalEmbeddingProvider,
    )
    reference = FastLocalEmbeddingProvider()

    assert dispatcher.embed_text("auth token", 64) == reference._hash_embed("auth token")
    assert dispatcher.embed_texts(["auth token", "東京"], 64) == [
        reference._hash_embed("auth token"),
        reference._hash_embed("東京"),
    ]
