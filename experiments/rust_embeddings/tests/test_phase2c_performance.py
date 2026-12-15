from __future__ import annotations

import sys
from pathlib import Path

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
sys.path.insert(0, str(EXPERIMENT_ROOT))

from bench.run_phase2c_performance import (  # noqa: E402
    batch_sizes_for,
    decode_native_workload,
    encode_native_workload,
    merge_observed_rss,
    randomized_orders_for,
)


def test_native_workload_codec_round_trips_utf8_and_empty_texts() -> None:
    texts = ["AΣ\u0897A", "café 東京", "", "snake_case"]
    assert decode_native_workload(encode_native_workload(texts)) == texts
    assert decode_native_workload(encode_native_workload([])) == []


def test_batch_sizes_include_individual_microbatches_and_full_batch() -> None:
    assert batch_sizes_for(814) == [1, 8, 16, 32, 64, 814]
    assert batch_sizes_for(4) == [1, 4]
    assert batch_sizes_for(1) == [1]


def test_interleaving_order_is_seeded_and_each_block_pairs_every_variant() -> None:
    names = ["python", "a", "b", "rust-core"]
    first = randomized_orders_for(names, repetitions=12, seed=0x2C01)
    second = randomized_orders_for(names, repetitions=12, seed=0x2C01)
    assert first == second
    assert len(first) == 12
    assert all(set(order) == set(names) and len(order) == len(names) for order in first)


def test_observed_rss_uses_fresh_operation_baseline_not_process_high_water() -> None:
    sample = {
        "baseline_current_rss_bytes": 80 * 1024 * 1024,
        "final_current_rss_bytes": 86 * 1024 * 1024,
        "ru_maxrss_highwater_bytes": 110 * 1024 * 1024,
    }
    merged = merge_observed_rss(sample, observed_peak_bytes=91 * 1024 * 1024)
    assert merged["peak_rss_bytes"] == 91 * 1024 * 1024
    assert merged["increment_over_baseline_current_rss_bytes"] == 11 * 1024 * 1024
    assert merged["ru_maxrss_highwater_bytes"] == 110 * 1024 * 1024
