from __future__ import annotations

import hashlib
import json
import struct
import sys
from pathlib import Path

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "performance"))
sys.path.insert(0, str(EXPERIMENT_ROOT))

from bench.run_phase2b_performance import (  # noqa: E402
    native_checksum,
    python_embed_expanded,
    write_native_workload,
)
from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider, load_golden_fixture  # noqa: E402


def test_python_expanded_kernel_keeps_frozen_vector_bits() -> None:
    reference = ReferenceFastLocalEmbeddingProvider()
    for case in load_golden_fixture()["golden_vectors"]:
        weighted = reference._expand_tokens(case["text"])
        actual = python_embed_expanded(weighted, case["dimensions"])
        assert [struct.pack(">d", value) for value in actual] == [
            struct.pack(">d", value) for value in case["vector"]
        ]


def test_native_workload_format_round_trips_float64_text(tmp_path: Path) -> None:
    weighted = [[("auth", 1.0), ("stem:auth", 0.5), ("unicode-free", 2.2)]]
    path = tmp_path / "tokens.tsv"
    write_native_workload(path, weighted)
    assert (
        path.read_text(encoding="utf-8") == "1\n3\nauth\t1.0\nstem:auth\t0.5\nunicode-free\t2.2\n"
    )


def test_native_checksum_folds_the_f64_bit_pattern_in_order() -> None:
    vectors = [[0.0, 1.0, -0.5]]
    expected = 0xCBF29CE484222325
    for value in vectors[0]:
        bits = struct.unpack(">Q", struct.pack(">d", value))[0]
        expected = ((expected << 1) | (expected >> 63)) & 0xFFFFFFFFFFFFFFFF
        expected ^= bits
    assert native_checksum(vectors) == expected


def test_workload_digest_is_stable_for_canonical_json() -> None:
    payload = ["auth", "query"]
    expected = hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        ).encode("ascii")
    ).hexdigest()
    from bench.run_phase2b_performance import result_digest

    assert result_digest(payload) == expected
