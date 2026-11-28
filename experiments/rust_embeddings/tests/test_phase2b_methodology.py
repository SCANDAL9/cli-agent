from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bench.phase2b_methodology import (
    benchmark_interleaved,
    randomized_orders,
    summarize_samples,
)


def test_randomized_orders_are_seeded_balanced_and_not_global_stateful() -> None:
    import random

    random.seed(90210)
    before = random.getstate()
    first = randomized_orders(("python", "cache", "native"), repetitions=12, seed=44)
    after = random.getstate()

    assert first == randomized_orders(("python", "cache", "native"), 12, 44)
    assert before == after
    assert len(first) == 12
    assert all(sorted(order) == ["cache", "native", "python"] for order in first)
    assert len({order[0] for order in first}) == 3


def test_summary_reports_median_nearest_rank_p95_mad_and_iqr() -> None:
    stats = summarize_samples([10, 11, 12, 13, 100])

    assert stats == {
        "n": 5,
        "median": 12,
        "p95": 100,
        "mad": 1,
        "q1": 11,
        "q3": 13,
        "iqr": 2,
        "min": 10,
        "max": 100,
    }


def test_interleaved_runner_keeps_exact_outputs_and_records_order() -> None:
    calls: list[str] = []

    async def operation(value: str) -> list[str]:
        calls.append(value)
        await asyncio.sleep(0)
        return [value, "stable"]

    result = asyncio.run(
        benchmark_interleaved(
            "test",
            {"a": lambda: operation("a"), "b": lambda: operation("b")},
            repetitions=4,
            warmups=1,
            seed=8,
            require_equal_outputs=False,
        )
    )

    assert result["seed"] == 8
    assert len(result["measured_order"]) == 4
    assert len(result["warmup_order"]) == 1
    assert result["variants"]["a"]["wall_ns"]["n"] == 4
    assert result["variants"]["b"]["process_cpu_ns"]["n"] == 4
    assert result["paired_comparisons"]["b"]["candidate_was_first_blocks"] + result[
        "paired_comparisons"
    ]["b"]["baseline_was_first_blocks"] == 4
    assert result["paired_comparisons"]["b"]["candidate_minus_baseline_wall_ns"]["n"] == 4
    assert sorted(calls) == ["a"] * 5 + ["b"] * 5


def test_interleaved_runner_rejects_mismatched_outputs_by_default() -> None:
    async def a() -> list[int]:
        return [1]

    async def b() -> list[int]:
        return [2]

    with pytest.raises(AssertionError, match="outputs differ"):
        asyncio.run(benchmark_interleaved("mismatch", {"a": a, "b": b}, 2, 0, 1))
