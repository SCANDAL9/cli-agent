from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "performance"))
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(EXPERIMENT_ROOT / "bench"))

import phase2e_concurrency as harness  # noqa: E402
from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider  # noqa: E402
from phase2d_compat_dispatch import Phase2DDispatcher  # noqa: E402


def test_declared_matrix_batch_sizes_and_workers_match_phase_scope() -> None:
    assert harness.VARIANTS == ("E0", "E1", "E2", "E3", "E4", "E5")
    assert harness.MICROBATCHES == (8, 16, 32, 64, 128, 256, 512)
    assert harness.WORKER_COUNTS == (1, 2, 4)
    assert all(harness._variant_uses_worker(v) for v in ("E1", "E4", "E5"))
    assert all(not harness._variant_uses_worker(v) for v in ("E0", "E2", "E3"))
    assert all(harness._variant_releases_gil(v) for v in ("E3", "E5"))
    assert not any(harness._variant_releases_gil(v) for v in ("E0", "E1", "E2", "E4"))


def test_only_trace_profiling_uses_a_workload_prefix() -> None:
    texts = ["first", "second", "third"]
    assert harness._select_mode_texts(texts, "timed", 1) is texts
    assert harness._select_mode_texts(texts, "cancel", 1) is texts
    assert harness._select_mode_texts(texts, "trace", 2) == texts[:2]


def test_instrumented_profile_modes_do_not_report_performance_throughput() -> None:
    assert (
        harness._throughput_fields("timed", {"input_count": 10}, 2_000_000)[
            "throughput_items_per_second"
        ]
        == 5_000
    )
    assert (
        harness._throughput_fields("memory", {"input_count": 10}, 2_000_000)[
            "throughput_items_per_second"
        ]
        is None
    )
    assert (
        harness._throughput_fields("gil", {"input_count": 10}, 2_000_000)["measurement_input_count"]
        is None
    )
    saturated = harness._throughput_fields("saturation", {"bulk": {"input_count": 20}}, 2_000_000)
    assert saturated["throughput_items_per_second"] == 10_000


def test_statistics_use_nearest_rank_p95_and_mad() -> None:
    stats = harness.summarize_ns([1, 2, 3, 4, 100])
    assert stats["n"] == 5
    assert stats["median_ns"] == 3
    assert stats["p95_nearest_rank_ns"] == 100
    assert stats["mad_ns"] == 1
    assert stats["max_ns"] == 100


def test_throughput_summary_keeps_real_items_per_second_units() -> None:
    stats = harness.summarize_rates([10.5, 20.0, 30.25])
    assert stats["median_items_per_second"] == 20.0
    assert stats["p95_nearest_rank_items_per_second"] == 30.25
    assert stats["iqr_items_per_second"] == 9.875


def test_aggregate_scratch_guard_counts_nested_worker_files(tmp_path: Path) -> None:
    nested = tmp_path / "worker" / "index.sqlite"
    nested.parent.mkdir()
    nested.write_bytes(b"x" * 17)
    assert harness._scratch_size_bytes(tmp_path) == 17


def test_stream_digest_is_order_sensitive_and_reproducible() -> None:
    left = [[1.0, 2.0], [3.0]]
    right = [[3.0], [1.0, 2.0]]
    assert harness.vector_bits_sha256(left) == harness.vector_bits_sha256(left)
    assert harness.vector_bits_sha256(left) != harness.vector_bits_sha256(right)


class _FakeNative:
    def __init__(self) -> None:
        self.calls = 0

    def embed_text_gil_held(self, text: str, dimensions: int) -> list[float]:
        self.calls += 1
        return ReferenceFastLocalEmbeddingProvider(dimensions=dimensions)._hash_embed(text)

    def embed_text_gil_released(self, text: str, dimensions: int) -> list[float]:
        return self.embed_text_gil_held(text, dimensions)

    def embed_texts_gil_held(self, texts: list[str], dimensions: int) -> list[list[float]]:
        return [self.embed_text_gil_held(text, dimensions) for text in texts]

    def embed_texts_gil_released(self, texts: list[str], dimensions: int) -> list[list[float]]:
        return self.embed_texts_gil_held(texts, dimensions)


def test_dispatcher_fallback_covers_surrogates_and_duck_typed_dimensions() -> None:
    native = _FakeNative()
    facade = harness._NativeFacade(native, False, ReferenceFastLocalEmbeddingProvider)
    dispatcher = Phase2DDispatcher(native_module=facade)
    reference = ReferenceFastLocalEmbeddingProvider()

    class IndexOnly:
        def __index__(self) -> int:
            return 64

    def capture(call: Any) -> tuple[str, Any, str | None]:
        try:
            return "return", call(), None
        except Exception as error:
            return "raise", type(error), str(error)

    assert dispatcher.embed_text("isolated \ud800 surrogate", 64) == reference._hash_embed(
        "isolated \ud800 surrogate"
    )
    assert capture(lambda: dispatcher.embed_text("auth token", IndexOnly())) == capture(
        lambda: reference.__class__(dimensions=IndexOnly())._hash_embed("auth token")
    )
    assert dispatcher.embed_texts(["login", "\udfff"], 64) == [
        reference._hash_embed("login"),
        reference._hash_embed("\udfff"),
    ]
    assert native.calls == 1
    assert dispatcher.embed_text("auth token", 64) == reference._hash_embed("auth token")
    assert native.calls == 2


def test_async_pipeline_streams_in_order_and_matches_reference() -> None:
    texts = ["token auth", "", "myHTTPServer", "東京", "token token"]
    expected = harness.reference_bits_sha256(texts)
    runtime = harness._runtime()
    reference = runtime["reference_type"]()
    dispatcher = runtime["make_dispatcher"](False)
    result = asyncio.run(
        harness._pipeline(
            texts=texts,
            variant="E0",
            dimensions=64,
            batch_size=2,
            queue_capacity=2,
            workers=1,
            reference=reference,
            dispatcher=dispatcher,
            expected_sha256=expected,
        )
    )
    assert result["exact_reference_match"] is True
    assert result["input_count"] == len(texts)
    assert result["batch_count"] == 3
    assert result["max_queue_depth"] <= 2
    assert result["max_pending_result_batches"] <= 1


def test_all_six_variants_preserve_order_during_repeated_concurrent_runs() -> None:
    texts = ["token auth", "東京", "", "myHTTPServer", "token token", "ßİ"]
    expected = harness.reference_bits_sha256(texts)

    def run(variant: str, repetition: int) -> tuple[str, int]:
        runtime = harness._runtime()
        reference = runtime["reference_type"]()
        dispatcher = runtime["make_dispatcher"](harness._variant_releases_gil(variant))
        with ThreadPoolExecutor(max_workers=1) as worker_executor:
            result = asyncio.run(
                harness._pipeline(
                    texts=texts,
                    variant=variant,
                    dimensions=64,
                    batch_size=2,
                    queue_capacity=2,
                    workers=1 if harness._variant_uses_worker(variant) else 0,
                    reference=reference,
                    dispatcher=dispatcher,
                    expected_sha256=expected,
                    executor=worker_executor,
                )
            )
        assert result["exact_reference_match"] is True
        assert result["input_count"] == len(texts)
        return result["embedding_bits_sha256"], repetition

    jobs = [(variant, repetition) for repetition in range(2) for variant in harness.VARIANTS]
    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(lambda job: run(*job), jobs))
    assert all(checksum == expected for checksum, _ in results)


def test_pipeline_surfaces_worker_setup_errors_instead_of_hanging() -> None:
    runtime = harness._runtime()
    reference = runtime["reference_type"]()
    dispatcher = runtime["make_dispatcher"](False)
    expected = harness.reference_bits_sha256(["token auth"])

    async def run() -> None:
        await harness._pipeline(
            texts=["token auth"],
            variant="E1",
            dimensions=64,
            batch_size=1,
            queue_capacity=1,
            workers=1,
            reference=reference,
            dispatcher=dispatcher,
            expected_sha256=expected,
            executor=None,
        )

    try:
        asyncio.run(asyncio.wait_for(run(), timeout=1))
    except RuntimeError as error:
        assert "requires an executor" in str(error)
    else:
        raise AssertionError("missing worker executor was not surfaced")


def test_out_of_order_worker_results_obey_a_bounded_in_flight_window(
    monkeypatch: Any,
) -> None:
    texts = ["slow-first", *(f"token-{index}" for index in range(31))]
    expected = harness.reference_bits_sha256(texts)
    runtime = harness._runtime()
    reference = runtime["reference_type"]()
    dispatcher = runtime["make_dispatcher"](True)
    original_timed_batch = harness._timed_batch

    def delayed_first_batch(
        variant: str,
        batch: list[str],
        dimensions: int,
        reference: Any,
        dispatcher: Any,
    ) -> tuple[list[list[float]], int, int]:
        if batch and batch[0] == "slow-first":
            time.sleep(0.1)
        return original_timed_batch(variant, batch, dimensions, reference, dispatcher)

    monkeypatch.setattr(harness, "_timed_batch", delayed_first_batch)

    async def run() -> dict[str, Any]:
        with ThreadPoolExecutor(max_workers=2) as executor:
            return await harness._pipeline(
                texts=texts,
                variant="E5",
                dimensions=64,
                batch_size=1,
                queue_capacity=2,
                workers=2,
                reference=reference,
                dispatcher=dispatcher,
                expected_sha256=expected,
                executor=executor,
            )

    result = asyncio.run(run())
    assert result["exact_reference_match"] is True
    assert result["max_pending_result_batches"] <= 4
    assert result["max_pending_result_batches"] < len(texts)
    assert result["max_unconsumed_batches"] <= 4
    assert result["unconsumed_batch_window_capacity"] == 4


def test_index_simulation_persists_exact_ordered_vectors_in_isolated_sqlite() -> None:
    texts = ["token auth", "", "myHTTPServer"]
    expected = harness.reference_bits_sha256(texts)
    runtime = harness._runtime()
    reference = runtime["reference_type"]()
    dispatcher = runtime["make_dispatcher"](False)
    with tempfile.TemporaryDirectory(prefix="phase2e-test-") as directory:
        connection = harness._init_isolated_db(Path(directory) / "test.sqlite")
        try:
            result = asyncio.run(
                harness._pipeline(
                    texts=texts,
                    variant="E0",
                    dimensions=64,
                    batch_size=2,
                    queue_capacity=2,
                    workers=1,
                    reference=reference,
                    dispatcher=dispatcher,
                    expected_sha256=expected,
                    connection=connection,
                )
            )
            assert result["persisted_row_count"] == len(texts)
            assert result["persisted_vectors_exact"] is True
            assert result["persisted_embedding_bits_sha256"] == expected
        finally:
            connection.close()


def test_result_checkpoint_replaces_json_atomically(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "results.json"
    harness._atomic_write_json(path, {"status": "partial", "count": 1})
    assert json.loads(path.read_text(encoding="utf-8")) == {"status": "partial", "count": 1}
    assert list(path.parent.glob("*.tmp")) == []


def test_cancel_probe_distinguishes_coroutine_cancel_from_worker_stop() -> None:
    class SlowReference(ReferenceFastLocalEmbeddingProvider):
        def _hash_embed(self, text: str) -> list[float]:
            time.sleep(0.03)
            return super()._hash_embed(text)

    runtime = harness._runtime()
    reference = SlowReference()
    dispatcher = runtime["make_dispatcher"](False)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = asyncio.run(
            harness._run_cancel_probe(
                texts=["first", "second"],
                variant="E1",
                dimensions=64,
                batch_size=1,
                reference=reference,
                dispatcher=dispatcher,
                executor=executor,
                cancel_after_seconds=0.005,
            )
        )
    assert result["outcome"] == "coroutine_cancelled"
    assert result["worker_was_running_at_cancel"] is True
    assert result["cancel_to_coroutine_ack_ns"] >= 0
    assert result["cancel_to_worker_stop_ns"] > 0
    assert result["inputs_completed_after_cancel"] == 1
    assert result["completed_outputs_exact"] is True
    assert result["completed_batch_exact_match_count"] == 1
    assert result["threads_force_terminated"] is False


def test_saturation_experiment_orders_worker_counts_from_one_upward() -> None:
    plan = harness._planned_cases("saturation")
    ordered = harness._randomized_plan(plan, harness.SEED, "saturation")
    worker_counts = [case["workers"] for case in ordered]
    assert worker_counts == sorted(worker_counts)


def test_suite_has_index_heartbeat_cancellation_memory_and_trace_probes() -> None:
    all_cases = harness._planned_cases("all")
    microlot_cases = harness._planned_cases("microlots")
    memory_cases = harness._planned_cases("memory")
    assert any(case["index"] and case["mode"] == "responsive" for case in all_cases)
    assert any(case["mode"] == "cancel" for case in all_cases)
    assert any(case["mode"] == "memory" for case in all_cases)
    assert any(case["mode"] == "trace" for case in all_cases)
    assert any(case["mode"] == "gil" for case in all_cases)
    assert {case["workers"] for case in all_cases if case["mode"] == "saturation"} == {1, 2, 4}
    assert {case["variant"] for case in microlot_cases} == set(harness.VARIANTS)
    assert {case["variant"] for case in memory_cases} == set(harness.VARIANTS)


def test_compute_only_gil_probe_matches_reference_without_database_work() -> None:
    texts = ["token auth", "東京", "", "myHTTPServer"]
    expected = harness.reference_bits_sha256(texts)
    runtime = harness._runtime()
    reference = runtime["reference_type"]()
    dispatcher = runtime["make_dispatcher"](True)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = asyncio.run(
            harness._run_gil_probe(
                pipeline_args={
                    "texts": texts,
                    "variant": "E5",
                    "dimensions": 64,
                    "batch_size": 0,
                    "reference": reference,
                    "dispatcher": dispatcher,
                    "expected_sha256": expected,
                },
                executor=executor,
            )
        )
    assert result["exact_reference_match"] is True
    assert result["gil_probe_is_compute_only"] is True
    assert result["gil_probe_excludes_sqlite_and_fts5"] is True
    assert result["gil_probe_is_instrumented"] is True
    assert result["gil_probe_call_ns"] > 0
