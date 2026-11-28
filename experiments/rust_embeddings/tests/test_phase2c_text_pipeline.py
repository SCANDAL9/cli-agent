from __future__ import annotations

import asyncio
import builtins
import hashlib
import json
import math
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

import phase2c_native  # noqa: E402
from phase1b_hash_embed import (  # noqa: E402
    ReferenceFastLocalEmbeddingProvider,
    load_golden_fixture,
)

from cli_agent.search import FastLocalEmbeddingProvider, HybridSearchEngine  # noqa: E402


def vector_bits(values: list[float]) -> tuple[str, ...]:
    return tuple(struct.pack(">d", value).hex() for value in values)


def reference_trace(text: str, dimensions: int) -> dict:
    split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    transformed = split_camel.lower()
    raw_tokens = re.findall(r"[a-zA-Z0-9]+", transformed)
    weighted = ReferenceFastLocalEmbeddingProvider._expand_tokens(text)
    vector = [0.0] * dimensions
    bucket_events = []

    for token, weight in weighted:
        digest = hashlib.md5(token.encode("utf-8")).digest()
        hash_value = int.from_bytes(digest, "big")
        bucket = hash_value % dimensions
        positive = ((hash_value >> 8) & 1) == 0
        contribution = weight if positive else weight * 0.85
        vector[bucket] += contribution
        bucket_events.append((token, digest.hex(), bucket, positive, weight, contribution))

    norm = math.sqrt(sum(value * value for value in vector))
    embedding = [value / norm for value in vector] if norm > 0.0 else vector.copy()
    return {
        "transformed_codepoints": [ord(character) for character in transformed],
        "raw_tokens": raw_tokens,
        "weighted_tokens": weighted,
        "bucket_events": bucket_events,
        "unnormalized": vector,
        "norm": norm,
        "embedding": embedding,
    }


UNICODE_CASES = (
    "myHTTPServer loginToken",
    "snake_case and HTTPServer2",
    "café 東京 Straße",
    "İ",
    "e\u0301 combining-mark",
    "Ελληνικά кириллица العربية 中文",
    "AΣ\u0897A",
    "AΣ\u1c89",
    "AΣ\u0301A",
    "ΟΣ",
    "ΟΣΑ",
    "auth_auth login",
    "login\ud800Auth",
    "prefix\udfff suffix",
    "\ud800",
    "",
)


@pytest.mark.parametrize("text", UNICODE_CASES)
@pytest.mark.parametrize("dimensions", (1, 64))
def test_every_text_pipeline_stage_matches_cpython_reference(text: str, dimensions: int) -> None:
    actual = phase2c_native._trace_embed_text(text, dimensions)
    expected = reference_trace(text, dimensions)

    assert actual["transformed_codepoints"] == expected["transformed_codepoints"]
    assert actual["raw_tokens"] == expected["raw_tokens"]
    assert actual["weighted_tokens"] == expected["weighted_tokens"]
    assert actual["bucket_events"] == expected["bucket_events"]
    assert actual["unnormalized"] == expected["unnormalized"]
    assert struct.pack(">d", actual["norm"]) == struct.pack(">d", expected["norm"])
    assert vector_bits(actual["embedding"]) == vector_bits(expected["embedding"])
    assert vector_bits(phase2c_native.embed_text(text, dimensions)) == vector_bits(
        expected["embedding"]
    )


def test_golden_phase1b_embeddings_match_bitwise_and_json() -> None:
    for case in load_golden_fixture()["golden_vectors"]:
        actual = phase2c_native.embed_text(case["text"], case["dimensions"])
        assert vector_bits(actual) == vector_bits(case["vector"]), case["case"]
        assert (
            json.dumps(actual, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
            == case["serialized_json"]
        ), case["case"]


def test_batch_keeps_order_and_matches_individual_for_heterogeneous_texts() -> None:
    texts = ["", *UNICODE_CASES, "authentication transaction", "myHTTPServer"]
    actual = phase2c_native.embed_texts(texts, 64)
    expected = [phase2c_native.embed_text(text, 64) for text in texts]
    assert [vector_bits(vector) for vector in actual] == [
        vector_bits(vector) for vector in expected
    ]
    assert phase2c_native.embed_texts([], 64) == []


@pytest.mark.parametrize("behavior", load_golden_fixture()["invalid_dimension_behavior"])
def test_invalid_dimensions_preserve_reference_exceptions(behavior: dict) -> None:
    reference = ReferenceFastLocalEmbeddingProvider(dimensions=behavior["dimensions"])
    if behavior["exception"]:
        exception_type = getattr(builtins, behavior["exception"])
        with pytest.raises(exception_type, match=re.escape(behavior["message"])):
            reference._hash_embed(behavior["text"])
        with pytest.raises(exception_type, match=re.escape(behavior["message"])):
            phase2c_native.embed_text(behavior["text"], behavior["dimensions"])
    else:
        expected = reference._hash_embed(behavior["text"])
        actual = phase2c_native.embed_text(behavior["text"], behavior["dimensions"])
        assert vector_bits(actual) == vector_bits(expected)


@pytest.mark.parametrize("text", (None, 1, b"bytes", object()))
def test_invalid_text_types_match_reference_exception(text: object) -> None:
    reference = ReferenceFastLocalEmbeddingProvider()
    with pytest.raises(TypeError) as reference_error:
        reference._hash_embed(text)  # type: ignore[arg-type]
    with pytest.raises(TypeError) as rust_error:
        phase2c_native.embed_text(text, 64)
    assert type(rust_error.value) is type(reference_error.value)
    assert str(rust_error.value) == str(reference_error.value)


def test_bool_and_index_dimensions_follow_python_integer_semantics() -> None:
    for dimensions in (True,):
        expected = ReferenceFastLocalEmbeddingProvider(dimensions=dimensions)._hash_embed("token")
        actual = phase2c_native.embed_text("token", dimensions)
        assert vector_bits(actual) == vector_bits(expected)


def test_custom_index_dimension_is_a_known_reference_incompatibility() -> None:
    class IndexDimension:
        def __index__(self) -> int:
            return 1

    dimension = IndexDimension()
    reference = ReferenceFastLocalEmbeddingProvider(dimensions=dimension)
    with pytest.raises(
        TypeError,
        match=r"unsupported operand type\(s\) for %: 'int' and 'IndexDimension'",
    ):
        reference._hash_embed("token")

    # PyO3 normalizes __index__ to isize before hashing; Python keeps the
    # original object for `%`. Pin this known edge instead of claiming parity.
    assert phase2c_native.embed_text("token", dimension) == [1.0]


def test_reproducible_generated_unicode_texts_match_exactly() -> None:
    rng = random.Random(0x2C0B)
    alphabet = (
        "a",
        "Z",
        "0",
        "_",
        "-",
        "İ",
        "ß",
        "Σ",
        "ς",
        "\u0897",
        "\u1c89",
        "\u0301",
        "\u200d",
        "é",
        "東京",
        "Ж",
        "क",
        "\ud800",
        "\udfff",
    )
    dimensions_set = (1, 32, 64, 128)
    for _ in range(128):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randrange(0, 96)))
        dimensions = rng.choice(dimensions_set)
        expected = ReferenceFastLocalEmbeddingProvider(dimensions=dimensions)._hash_embed(text)
        actual = phase2c_native.embed_text(text, dimensions)
        assert vector_bits(actual) == vector_bits(expected), (text, dimensions)


class RustBProvider(FastLocalEmbeddingProvider):
    async def embed_query(self, text: str) -> list[float]:
        return phase2c_native.embed_text(text, self.dimensions)

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return phase2c_native.embed_texts(texts, self.dimensions)


def test_persisted_vectors_and_full_search_match_python_reference(tmp_path: Path) -> None:
    fixture = load_golden_fixture()["search_fixture"]
    source_path = tmp_path / "golden_fixture.py"
    source_path.write_text(fixture["source_code"], encoding="utf-8", newline="\n")
    db_paths = {
        "python": tmp_path / "python.sqlite3",
        "rust_b": tmp_path / "rust_b.sqlite3",
    }
    providers = {
        "python": ReferenceFastLocalEmbeddingProvider(),
        "rust_b": RustBProvider(),
    }

    async def index_all() -> dict[str, HybridSearchEngine]:
        engines = {}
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

    assert persisted_rows(db_paths["rust_b"]) == persisted_rows(db_paths["python"])

    async def collect_results(engine: HybridSearchEngine) -> dict[str, list[dict]]:
        return {
            query: await engine.search(query, project_key=fixture["project_key"], limit=5)
            for query in fixture["queries"]
        }

    expected = {
        query: [{**row, "file_path": Path(row["file_path"]).name} for row in rows]
        for query, rows in fixture["results"].items()
    }
    actual = asyncio.run(collect_results(engines["rust_b"]))
    actual = {
        query: [{**row, "file_path": Path(row["file_path"]).name} for row in rows]
        for query, rows in actual.items()
    }
    assert actual == expected
