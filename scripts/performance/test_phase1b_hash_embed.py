"""Golden contract tests for the isolated Phase 1B embedding experiment."""

from __future__ import annotations

import builtins
import hashlib
import json
import math
from pathlib import Path

import phase1b_hash_embed as harness
import pytest
from phase1b_hash_embed import (
    GOLDEN_PATH,
    ReferenceFastLocalEmbeddingProvider,
    load_golden_fixture,
    load_production_provider,
)


@pytest.fixture(scope="module")
def golden() -> dict:
    return load_golden_fixture()


@pytest.mark.parametrize("case_index", range(10))
def test_reference_and_production_match_exact_golden_vectors(golden: dict, case_index: int) -> None:
    case = golden["golden_vectors"][case_index]
    reference = ReferenceFastLocalEmbeddingProvider(dimensions=case["dimensions"])
    production = load_production_provider()(dimensions=case["dimensions"])

    expected = case["vector"]
    assert reference._hash_embed(case["text"]) == expected
    actual = production._hash_embed(case["text"])
    assert actual == expected
    assert actual == reference._hash_embed(case["text"])
    assert len(actual) == case["dimensions"]
    assert json.dumps(actual, separators=(",", ":"), ensure_ascii=True, allow_nan=False) == case["serialized_json"]
    norm = math.sqrt(sum(value * value for value in actual))
    assert norm == 0.0 if not any(expected) else math.isclose(norm, 1.0, rel_tol=0.0, abs_tol=1e-15)


@pytest.mark.parametrize("case_index", range(10))
def test_token_expansion_matches_exact_golden_pairs(golden: dict, case_index: int) -> None:
    case = golden["golden_vectors"][case_index]
    expected = [tuple(item) for item in case["weighted_tokens"]]
    assert ReferenceFastLocalEmbeddingProvider._expand_tokens(case["text"]) == expected
    assert load_production_provider()._expand_tokens(case["text"]) == expected


def test_reference_copy_and_golden_fixture_bind_to_phase0_source(golden: dict) -> None:
    source = Path("src/cli_agent/search.py").read_bytes()
    assert hashlib.sha256(source).hexdigest() == golden["search_py_sha256"]
    assert GOLDEN_PATH.is_file()
    assert golden["source_corpus_sha256"] == "f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc"


@pytest.mark.parametrize("behavior", load_golden_fixture()["invalid_dimension_behavior"])
def test_invalid_dimension_behavior_is_not_silently_changed(behavior: dict) -> None:
    provider_type = load_production_provider()
    provider = provider_type(dimensions=behavior["dimensions"])
    if behavior.get("exception"):
        with pytest.raises(getattr(builtins, behavior["exception"])):
            provider._hash_embed(behavior["text"])
    else:
        assert provider._hash_embed(behavior["text"]) == behavior["result"]


def test_collision_fixture_really_maps_distinct_tokens_to_same_bucket(golden: dict) -> None:
    collision = golden["collision"]
    provider = ReferenceFastLocalEmbeddingProvider(dimensions=collision["dimensions"])
    vectors = [provider._hash_embed(token) for token in (collision["left"], collision["right"])]
    assert collision["left"] != collision["right"]
    assert vectors[0] == vectors[1]
    assert int.from_bytes(hashlib.md5(collision["left"].encode()).digest(), "big") % collision["dimensions"] == collision["bucket"]
    assert int.from_bytes(hashlib.md5(collision["right"].encode()).digest(), "big") % collision["dimensions"] == collision["bucket"]


@pytest.mark.asyncio
async def test_search_results_match_original_golden_contract(golden: dict, tmp_path: Path) -> None:
    from cli_agent.search import FastLocalEmbeddingProvider, HybridSearchEngine

    fixture = golden["search_fixture"]
    source_path = tmp_path / "golden_fixture.py"
    source_path.write_text(fixture["source_code"], encoding="utf-8", newline="\n")
    engine = HybridSearchEngine(
        db_path=tmp_path / "isolated.sqlite3",
        embedding_provider=FastLocalEmbeddingProvider(),
    )
    await engine.index_file(source_path, fixture["project_key"])
    actual = {
        query: await engine.search(query, project_key=fixture["project_key"], limit=5)
        for query in fixture["queries"]
    }
    for rows in actual.values():
        for row in rows:
            row["file_path"] = Path(row["file_path"]).name
    expected = {
        query: [
            {**row, "file_path": Path(row["file_path"]).name}
            for row in rows
        ]
        for query, rows in fixture["results"].items()
    }
    assert actual == expected


@pytest.mark.asyncio
async def test_provider_batch_keeps_input_order_and_exact_values(golden: dict) -> None:
    from cli_agent.search import FastLocalEmbeddingProvider

    cases = [case for case in golden["golden_vectors"] if case["dimensions"] == 64]
    texts = [case["text"] for case in cases]
    expected = [case["vector"] for case in cases]
    assert await FastLocalEmbeddingProvider().embed_texts(texts) == expected


def test_characterization_counts_repeated_hashes_per_call_exactly() -> None:
    stats = harness.characterize_texts(["auth auth", "login"])
    assert stats["totals"] == {
        "input_count": 2,
        "raw_token_occurrences": 3,
        "raw_unique_global": 2,
        "raw_duplicate_occurrences_global": 1,
        "raw_duplicates_within_calls": 1,
        "weighted_token_occurrences": 6,
        "weighted_unique_global": 4,
        "weighted_duplicate_occurrences_global": 2,
        "weighted_unique_within_calls": 5,
        "weighted_duplicates_within_calls": 1,
        "md5_calls_without_reuse": 6,
        "md5_calls_within_call_reuse": 5,
        "avoidable_md5_calls": 1,
    }


def test_frequency_histogram_uses_bounded_non_sensitive_buckets() -> None:
    histogram = harness._frequency_histogram({
        "one": 1, "two": 2, "three": 3, "five": 5, "six": 6,
        "ten": 10, "eleven": 11, "fifty": 50, "fifty_one": 51,
        "hundred": 100, "many": 101,
    })
    assert histogram == {"1": 1, "2": 1, "3-5": 2, "6-10": 2, "11-50": 2, "51-100": 2, "101+": 1}


def test_reconstructed_real_corpus_matches_phase0_chunk_baseline() -> None:
    workload = harness.load_real_workload()
    assert workload["file_count"] == 44
    assert workload["chunk_count"] == 814
    assert workload["corpus"]["sha256"] == "f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc"


def test_reference_microbenchmark_reports_uninstrumented_statistics() -> None:
    results = harness.benchmark_reference(["token authentication", "database query", "auth auth"], repetitions=2, warmups=1)
    assert len(results) == 9
    assert all(not item["instrumented"] for item in results)
    assert all(item["wall_ns"]["n"] == 2 for item in results)
    assert all(item["process_cpu_ns"]["n"] == 2 for item in results)
    assert all(len({sample["output_sha256"] for sample in item["raw_samples"]}) == 1 for item in results)


def test_five_isolated_variants_match_every_golden_vector(golden: dict) -> None:
    expected_names = {
        "digest_bytes",
        "hash_cache",
        "isdisjoint",
        "inplace_normalization",
        "progressive",
    }
    assert set(harness.VARIANTS) == expected_names
    for case in golden["golden_vectors"]:
        expected = case["vector"]
        for variant in harness.VARIANTS.values():
            assert variant(case["text"], case["dimensions"]) == expected


def test_combined_experimental_components_preserve_every_golden_vector(golden: dict) -> None:
    combined = harness._combined_variant(tuple(harness.VARIANTS))
    for case in golden["golden_vectors"]:
        assert combined(case["text"], case["dimensions"]) == case["vector"]


@pytest.mark.parametrize("behavior", load_golden_fixture()["invalid_dimension_behavior"])
def test_all_variants_preserve_invalid_dimension_behavior(behavior: dict) -> None:
    for variant in harness.VARIANTS.values():
        if behavior.get("exception"):
            with pytest.raises(getattr(builtins, behavior["exception"])):
                variant(behavior["text"], behavior["dimensions"])
        else:
            assert variant(behavior["text"], behavior["dimensions"]) == behavior["result"]


@pytest.mark.parametrize("behavior", load_golden_fixture()["invalid_dimension_behavior"])
def test_combined_variant_preserves_invalid_dimension_behavior(behavior: dict) -> None:
    combined = harness._combined_variant(tuple(harness.VARIANTS))
    if behavior.get("exception"):
        with pytest.raises(getattr(builtins, behavior["exception"])):
            combined(behavior["text"], behavior["dimensions"])
    else:
        assert combined(behavior["text"], behavior["dimensions"]) == behavior["result"]


def test_progressive_expansion_keeps_exact_order_and_weights(golden: dict) -> None:
    for case in golden["golden_vectors"]:
        actual = list(harness.progressive_weighted_tokens(case["text"]))
        assert actual == [tuple(item) for item in case["weighted_tokens"]]


def test_variant_benchmark_matrix_checks_deterministic_outputs() -> None:
    matrix = harness.benchmark_variant_matrix(
        ["auth auth token", "database query", "empty"], repetitions=1, warmups=0
    )
    assert set(matrix) == {"reference", *harness.VARIANTS}
    assert all(case["wall_ns"]["n"] == 1 for row in matrix.values() for case in row["cases"])
    assert all(case["process_cpu_ns"]["n"] == 1 for row in matrix.values() for case in row["cases"])
    assert all(case["exact_output"] for row in matrix.values() for case in row["cases"])
