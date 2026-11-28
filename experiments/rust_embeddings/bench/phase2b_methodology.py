"""Reproducible paired benchmark helpers for Phase 2B.

Timing runs intentionally collect no allocation/profile instrumentation. Sensor
snapshots are taken around batches, never inside individual timed operations.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import os
import platform
import random
import statistics
import time
from pathlib import Path
from typing import Any, Callable, Iterable


Operation = Callable[[], Any]


def randomized_orders(
    variant_names: Iterable[str], repetitions: int, seed: int
) -> list[list[str]]:
    """Return seeded, independently shuffled paired blocks without global RNG use."""
    names = list(variant_names)
    if not names or len(set(names)) != len(names):
        raise ValueError("variant_names must be non-empty and unique")
    if repetitions < 1:
        raise ValueError("repetitions must be positive")
    rng = random.Random(seed)
    orders: list[list[str]] = []
    for _ in range(repetitions):
        order = names.copy()
        rng.shuffle(order)
        orders.append(order)
    return orders


def _quantile_linear(sorted_values: list[int], fraction: float) -> float:
    """Linear-interpolated quantile (the sample median is exact for odd n)."""
    if not sorted_values:
        raise ValueError("cannot calculate a quantile of an empty sample")
    position = (len(sorted_values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    fraction_above = position - lower
    return sorted_values[lower] * (1 - fraction_above) + sorted_values[upper] * fraction_above


def summarize_samples(values: Iterable[int]) -> dict[str, int | float]:
    """Summarize integer nanosecond samples using nearest-rank p95 and MAD/IQR."""
    samples = sorted(values)
    if not samples:
        raise ValueError("at least one sample is required")
    median = statistics.median(samples)
    deviations = sorted(abs(value - median) for value in samples)
    p95_index = max(0, math.ceil(0.95 * len(samples)) - 1)
    q1 = _quantile_linear(samples, 0.25)
    q3 = _quantile_linear(samples, 0.75)
    return {
        "n": len(samples),
        "median": median,
        "p95": samples[p95_index],
        "mad": statistics.median(deviations),
        "q1": q1,
        "q3": q3,
        "iqr": q3 - q1,
        "min": samples[0],
        "max": samples[-1],
    }


def _digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


async def _invoke(operation: Operation) -> Any:
    value = operation()
    return await value if inspect.isawaitable(value) else value


async def benchmark_interleaved(
    case: str,
    variants: dict[str, Operation],
    repetitions: int,
    warmups: int,
    seed: int,
    *,
    require_equal_outputs: bool = True,
) -> dict[str, Any]:
    """Run randomized paired warmup/measurement blocks with exact digest checks."""
    if not variants or len(variants) != len(set(variants)):
        raise ValueError("variants must contain at least one uniquely named operation")
    if repetitions < 1 or warmups < 0:
        raise ValueError("repetitions must be positive and warmups non-negative")

    names = list(variants)
    warmup_order = randomized_orders(names, warmups, seed) if warmups else []
    measured_order = randomized_orders(names, repetitions, seed ^ 0x9E3779B9)
    expected_by_variant: dict[str, str] = {}
    common_expected: str | None = None
    samples: dict[str, list[dict[str, Any]]] = {name: [] for name in names}

    async def check_output(name: str, value: Any) -> str:
        nonlocal common_expected
        output_sha256 = _digest(value)
        expected = expected_by_variant.setdefault(name, output_sha256)
        if output_sha256 != expected:
            raise AssertionError(f"{case}/{name}: output changed across repetitions")
        if require_equal_outputs:
            if common_expected is None:
                common_expected = output_sha256
            elif output_sha256 != common_expected:
                raise AssertionError(f"{case}: variant outputs differ")
        return output_sha256

    for order in warmup_order:
        for name in order:
            value = await _invoke(variants[name])
            await check_output(name, value)

    for order in measured_order:
        for name in order:
            wall_start = time.perf_counter_ns()
            cpu_start = time.process_time_ns()
            value = await _invoke(variants[name])
            cpu_ns = time.process_time_ns() - cpu_start
            wall_ns = time.perf_counter_ns() - wall_start
            output_sha256 = await check_output(name, value)
            samples[name].append(
                {"wall_ns": wall_ns, "process_cpu_ns": cpu_ns, "output_sha256": output_sha256}
            )

    baseline_name = names[0]
    paired_comparisons: dict[str, Any] = {}
    for candidate_name in names[1:]:
        baseline_samples = samples[baseline_name]
        candidate_samples = samples[candidate_name]
        wall_deltas = [
            candidate["wall_ns"] - baseline["wall_ns"]
            for baseline, candidate in zip(baseline_samples, candidate_samples, strict=True)
        ]
        cpu_deltas = [
            candidate["process_cpu_ns"] - baseline["process_cpu_ns"]
            for baseline, candidate in zip(baseline_samples, candidate_samples, strict=True)
        ]
        ratios = [
            baseline["wall_ns"] / candidate["wall_ns"]
            for baseline, candidate in zip(baseline_samples, candidate_samples, strict=True)
            if candidate["wall_ns"] > 0
        ]
        paired_comparisons[candidate_name] = {
            "interpretation": "negative candidate_minus_baseline means candidate is faster",
            "candidate_minus_baseline_wall_ns": summarize_samples(wall_deltas),
            "candidate_minus_baseline_process_cpu_ns": summarize_samples(cpu_deltas),
            "baseline_over_candidate_speedup_ratio": summarize_samples(ratios),
            "candidate_was_first_blocks": sum(
                order.index(candidate_name) < order.index(baseline_name)
                for order in measured_order
            ),
            "baseline_was_first_blocks": sum(
                order.index(baseline_name) < order.index(candidate_name)
                for order in measured_order
            ),
        }

    return {
        "case": case,
        "seed": seed,
        "repetitions": repetitions,
        "warmups": warmups,
        "warmup_order": warmup_order,
        "measured_order": measured_order,
        "require_equal_outputs": require_equal_outputs,
        "expected_output_sha256": common_expected,
        "paired_baseline_variant": baseline_name,
        "paired_comparisons": paired_comparisons,
        "variants": {
            name: {
                "output_sha256": expected_by_variant[name],
                "wall_ns": summarize_samples(sample["wall_ns"] for sample in samples[name]),
                "process_cpu_ns": summarize_samples(
                    sample["process_cpu_ns"] for sample in samples[name]
                ),
                "raw_samples": samples[name],
            }
            for name in names
        },
    }


def snapshot_environment() -> dict[str, Any]:
    """Capture host/load/frequency/thermal indicators where Linux exposes them."""
    result: dict[str, Any] = {
        "platform": platform.platform(),
        "processor": platform.processor() or None,
        "load_average_1_5_15": None,
        "cpu_frequency_khz": None,
        "cpu_governor": None,
        "thermal_celsius": [],
    }
    try:
        result["load_average_1_5_15"] = os.getloadavg()
    except (AttributeError, OSError):
        pass

    cpu_root = Path("/sys/devices/system/cpu/cpu0/cpufreq")
    try:
        result["cpu_frequency_khz"] = int((cpu_root / "scaling_cur_freq").read_text().strip())
    except (OSError, ValueError):
        pass
    try:
        result["cpu_governor"] = (cpu_root / "scaling_governor").read_text().strip()
    except OSError:
        pass

    for sensor in sorted(Path("/sys/class/thermal").glob("thermal_zone*/temp")):
        try:
            value = int(sensor.read_text().strip())
            celsius = value / 1000 if abs(value) > 1000 else float(value)
            result["thermal_celsius"].append({"sensor": sensor.parent.name, "value": celsius})
        except (OSError, ValueError):
            continue
    return result
