from __future__ import annotations

import asyncio
import json
import random
import re
import sqlite3
import struct
import sys
from pathlib import Path

import pytest

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "performance"))
sys.path.insert(0, str(REPO_ROOT / "src"))

import phase2b_native  # noqa: E402
from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider, load_golden_fixture  # noqa: E402
from cli_agent.search import FastLocalEmbeddingProvider, HybridSearchEngine  # noqa: E402


def vector_bits(values: list[float]) -> tuple[str, ...]:
    return tuple(struct.pack(">d", value).hex() for value in values)


def test_frozen_vectors_match_bitwise_and_keep_json_serialization() -> None:
    reference = ReferenceFastLocalEmbeddingProvider()
    for case in load_golden_fixture()["golden_vectors"]:
        weighted_tokens = reference._expand_tokens(case["text"])
        actual = phase2b_native.embed_expanded(weighted_tokens, case["dimensions"])
        assert vector_bits(actual) == vector_bits(case["vector"]), case["case"]
        assert json.dumps(actual, separators=(",", ":")) == case["serialized_json"], case["case"]


def test_batch_matches_individual_vectors_for_heterogeneous_inputs() -> None:
    reference = ReferenceFastLocalEmbeddingProvider()
    texts = ["", "auth auth", "myHTTPServer", "café 東京 Straße", "pytest regression"]
    dimensions = 64
    expanded = [reference._expand_tokens(text) for text in texts]

    batched = phase2b_native.embed_expanded_batch(expanded, dimensions)
    individual = [phase2b_native.embed_expanded(tokens, dimensions) for tokens in expanded]

    assert [vector_bits(vector) for vector in batched] == [vector_bits(vector) for vector in individual]
    assert len(batched) == len(texts)
    assert phase2b_native.embed_expanded_batch([], dimensions) == []


def test_seeded_differential_inputs_preserve_exact_f64_bits() -> None:
    reference = ReferenceFastLocalEmbeddingProvider()
    rng = random.Random(0x2B2B)
    alphabet = "abcXYZ019_é東京İß"
    dimensions = (1, 32, 64, 128)

    for _ in range(128):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randrange(0, 160)))
        dims = rng.choice(dimensions)
        expanded = reference._expand_tokens(text)
        expected = ReferenceFastLocalEmbeddingProvider(dimensions=dims)._hash_embed(text)
        actual = phase2b_native.embed_expanded(expanded, dims)
        assert vector_bits(actual) == vector_bits(expected), (text, dims)


@pytest.mark.parametrize("behavior", load_golden_fixture()["invalid_dimension_behavior"])
def test_invalid_dimension_behavior_matches_golden_fixture(behavior: dict) -> None:
    reference = ReferenceFastLocalEmbeddingProvider()
    expanded = reference._expand_tokens(behavior["text"])
    if behavior["exception"] is None:
        assert phase2b_native.embed_expanded(expanded, behavior["dimensions"]) == behavior["result"]
        return

    exception_type = getattr(__import__("builtins"), behavior["exception"])
    with pytest.raises(exception_type, match=re.escape(behavior["message"])):
        phase2b_native.embed_expanded(expanded, behavior["dimensions"])


class RustSingleProvider(FastLocalEmbeddingProvider):
    async def embed_query(self, text: str) -> list[float]:
        return phase2b_native.embed_expanded(self._expand_tokens(text), self.dimensions)

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [
            phase2b_native.embed_expanded(self._expand_tokens(text), self.dimensions)
            for text in texts
        ]


class RustBatchProvider(FastLocalEmbeddingProvider):
    async def embed_query(self, text: str) -> list[float]:
        return phase2b_native.embed_expanded(self._expand_tokens(text), self.dimensions)

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        expanded = [self._expand_tokens(text) for text in texts]
        return phase2b_native.embed_expanded_batch(expanded, self.dimensions)


def test_persisted_vectors_and_full_search_match_python_golden_results(tmp_path: Path) -> None:
    fixture = load_golden_fixture()["search_fixture"]
    source_path = tmp_path / "golden_fixture.py"
    source_path.write_text(fixture["source_code"], encoding="utf-8", newline="\n")
    db_paths = {
        "python": tmp_path / "python.sqlite3",
        "rust_single": tmp_path / "rust_single.sqlite3",
        "rust_batch": tmp_path / "rust_batch.sqlite3",
    }
    providers: dict[str, FastLocalEmbeddingProvider] = {
        "python": ReferenceFastLocalEmbeddingProvider(),
        "rust_single": RustSingleProvider(),
        "rust_batch": RustBatchProvider(),
    }

    async def index_all() -> dict[str, HybridSearchEngine]:
        engines: dict[str, HybridSearchEngine] = {}
        for name, provider in providers.items():
            engine = HybridSearchEngine(db_path=db_paths[name], embedding_provider=provider)
            await engine.index_file(source_path, fixture["project_key"])
            engines[name] = engine
        return engines

    engines = asyncio.run(index_all())

    def persisted_rows(db_path: Path) -> list[tuple]:
        with sqlite3.connect(db_path) as connection:
            return connection.execute(
                """SELECT id, project_key, file_path, symbol_name, symbol_type,
                          start_line, end_line, content, embedding
                   FROM code_chunks ORDER BY id"""
            ).fetchall()

    python_rows = persisted_rows(db_paths["python"])
    assert persisted_rows(db_paths["rust_single"]) == python_rows
    assert persisted_rows(db_paths["rust_batch"]) == python_rows

    async def collect_results(engine: HybridSearchEngine) -> dict[str, list[dict]]:
        return {
            query: await engine.search(query, project_key=fixture["project_key"], limit=5)
            for query in fixture["queries"]
        }

    expected = {
        query: [{**row, "file_path": Path(row["file_path"]).name} for row in rows]
        for query, rows in fixture["results"].items()
    }
    for engine in engines.values():
        actual = asyncio.run(collect_results(engine))
        actual = {
            query: [{**row, "file_path": Path(row["file_path"]).name} for row in rows]
            for query, rows in actual.items()
        }
        assert actual == expected
