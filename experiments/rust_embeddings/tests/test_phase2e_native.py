from __future__ import annotations

import random
import struct
import sys
from pathlib import Path

import pytest

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "performance"))

import phase2e_native  # noqa: E402
from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider, load_golden_fixture  # noqa: E402


def _bits(vector: list[float]) -> tuple[bytes, ...]:
    return tuple(struct.pack(">d", value) for value in vector)


@pytest.mark.parametrize("release_gil", (False, True))
def test_single_calls_match_python_golden_vectors(release_gil: bool) -> None:
    call = (
        phase2e_native.embed_text_gil_released
        if release_gil
        else phase2e_native.embed_text_gil_held
    )
    for case in load_golden_fixture()["golden_vectors"]:
        expected = case["vector"]
        assert _bits(call(case["text"], case["dimensions"])) == _bits(expected), case["case"]


@pytest.mark.parametrize("release_gil", (False, True))
def test_batch_calls_preserve_input_order_and_exact_bits(release_gil: bool) -> None:
    texts = ["login", "myHTTPServer", "東京", "", "token token auth"]
    call = (
        phase2e_native.embed_texts_gil_released
        if release_gil
        else phase2e_native.embed_texts_gil_held
    )
    actual = call(texts, 64)
    reference = ReferenceFastLocalEmbeddingProvider()
    expected = [reference._hash_embed(text) for text in texts]
    assert [_bits(vector) for vector in actual] == [_bits(vector) for vector in expected]
    assert call([], 64) == []


def test_seeded_concurrent_variants_keep_bitwise_results() -> None:
    rng = random.Random(0x2E202611)
    alphabet = "abcXYZ019_é東京İß🙂"
    texts = ["".join(rng.choice(alphabet) for _ in range(rng.randrange(160))) for _ in range(64)]
    reference = ReferenceFastLocalEmbeddingProvider()
    expected = [_bits(reference._hash_embed(text)) for text in texts]
    held = phase2e_native.embed_texts_gil_held(texts, 64)
    released = phase2e_native.embed_texts_gil_released(texts, 64)
    assert [_bits(vector) for vector in held] == expected
    assert [_bits(vector) for vector in released] == expected


@pytest.mark.parametrize("release_gil", (False, True))
def test_trace_keeps_values_and_reports_separate_stage_durations(release_gil: bool) -> None:
    trace = phase2e_native._trace_embed_text("authenticationToken", 64, release_gil)
    reference = ReferenceFastLocalEmbeddingProvider()._hash_embed("authenticationToken")
    assert _bits(trace["embedding"]) == _bits(reference)
    assert trace["input_conversion_ns"] >= 0
    assert trace["owned_copy_ns"] >= 0
    assert trace["native_call_ns"] >= 0
    assert trace["output_materialization_ns"] >= 0
    if not release_gil:
        assert trace["owned_copy_ns"] == 0
