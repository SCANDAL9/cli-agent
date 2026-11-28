from __future__ import annotations

import json
import math
import sqlite3
import struct
import sys
from pathlib import Path
from typing import Any

import pytest

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "performance"))
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(EXPERIMENT_ROOT / "bench"))

import phase2c_native  # noqa: E402
from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider  # noqa: E402
from phase2d_compat_dispatch import Phase2DDispatcher  # noqa: E402


def vector_bits(values: list[float]) -> tuple[str, ...]:
    return tuple(struct.pack(">d", value).hex() for value in values)


def run_reference(text: Any, dimensions: Any) -> Any:
    return ReferenceFastLocalEmbeddingProvider(dimensions=dimensions)._hash_embed(text)


def outcome(call: Any) -> tuple[str, Any, str | None]:
    try:
        return "return", call(), None
    except BaseException as error:  # Compare reference errors without hiding their type/message.
        return "raise", type(error), str(error)


def assert_same_outcome(
    expected: tuple[str, Any, str | None], actual: tuple[str, Any, str | None]
) -> None:
    assert actual[0] == expected[0]
    if expected[0] == "raise":
        assert actual[1:] == expected[1:]
    else:
        assert vector_bits(actual[1]) == vector_bits(expected[1])


PARITY_TEXTS = (
    "",
    "auth auth login",
    "myHTTPServer snake_case",
    "café 東京 Straße",
    "e\u0301 combining mark",
    "AΣ\u0897A and AΣ\u1c89",
    "\ud800 isolated surrogate",
    "authentication transaction",
)


def test_native_safe_integer_envelope_matches_every_dimension_and_text() -> None:
    dispatcher = Phase2DDispatcher(native_module=phase2c_native)

    for dimensions in range(1, 257):
        for text in PARITY_TEXTS:
            expected = run_reference(text, dimensions)
            actual = dispatcher.embed_text(text, dimensions)
            assert vector_bits(actual) == vector_bits(expected), (dimensions, repr(text))


class NativeMustNotRun:
    def embed_text(self, text: Any, dimensions: Any) -> list[float]:
        raise AssertionError("unvalidated input reached Rust embed_text")

    def embed_texts(self, texts: Any, dimensions: Any) -> list[list[float]]:
        raise AssertionError("unvalidated input reached Rust embed_texts")


class IndexOnlyDimension:
    def __index__(self) -> int:
        return 64


class OutOfRangeIndexDimension:
    def __index__(self) -> int:
        return sys.maxsize + 1


class RaisingIndexDimension:
    def __index__(self) -> int:
        raise LookupError("index hook failed")


class ArithmeticDimension:
    def __init__(self) -> None:
        self.index_calls = 0
        self.modulo_calls = 0

    def __index__(self) -> int:
        self.index_calls += 1
        return 64

    def __rmod__(self, value: int) -> int:
        self.modulo_calls += 1
        return value % 64


class RaisingArithmeticDimension:
    def __index__(self) -> int:
        return 64

    def __rmod__(self, value: int) -> int:
        raise LookupError(f"modulo hook received {value}")


class IntSubclass(int):
    pass


@pytest.mark.parametrize(
    ("text", "dimensions_factory"),
    [
        ("token", lambda: IntSubclass(64)),
        ("token", lambda: True),
        ("token", lambda: False),
        ("", lambda: IndexOnlyDimension()),
        ("token", lambda: IndexOnlyDimension()),
        ("token", lambda: OutOfRangeIndexDimension()),
        ("token", lambda: RaisingIndexDimension()),
        ("token", lambda: ArithmeticDimension()),
        ("token", lambda: RaisingArithmeticDimension()),
        ("token", lambda: 0),
        ("", lambda: 0),
        ("token", lambda: False),
        ("", lambda: False),
        ("", lambda: True),
        ("token", lambda: -1),
        ("", lambda: -1),
        ("token", lambda: 257),
        ("", lambda: sys.maxsize + 1),
        ("token", lambda: sys.maxsize + 1),
        ("token", lambda: 1.0),
        ("token", lambda: None),
        ("token", lambda: "64"),
    ],
)
def test_unvalidated_dimensions_fall_back_to_reference(text: Any, dimensions_factory: Any) -> None:
    dispatcher = Phase2DDispatcher(native_module=NativeMustNotRun())

    assert_same_outcome(
        outcome(lambda: run_reference(text, dimensions_factory())),
        outcome(lambda: dispatcher.embed_text(text, dimensions_factory())),
    )


@pytest.mark.parametrize("text", (None, 1, b"bytes", object()))
def test_unvalidated_text_inputs_preserve_reference_errors(text: Any) -> None:
    dispatcher = Phase2DDispatcher(native_module=NativeMustNotRun())
    assert_same_outcome(
        outcome(lambda: run_reference(text, 64)),
        outcome(lambda: dispatcher.embed_text(text, 64)),
    )


def test_native_path_is_used_only_for_exact_builtin_str_and_int() -> None:
    class Probe:
        def __init__(self) -> None:
            self.calls: list[tuple[str, Any, Any]] = []

        def embed_text(self, text: Any, dimensions: Any) -> list[float]:
            self.calls.append(("single", text, dimensions))
            return [1.0]

        def embed_texts(self, texts: Any, dimensions: Any) -> list[list[float]]:
            self.calls.append(("batch", texts, dimensions))
            return [[1.0] for _ in texts]

    class StrSubclass(str):
        pass

    probe = Probe()
    dispatcher = Phase2DDispatcher(native_module=probe)
    assert dispatcher.embed_text("token", 64) == [1.0]
    assert len(probe.calls) == 1

    expected = run_reference("token", IntSubclass(64))
    actual = dispatcher.embed_text("token", IntSubclass(64))
    assert vector_bits(actual) == vector_bits(expected)
    actual = dispatcher.embed_text(StrSubclass("token"), 64)
    assert vector_bits(actual) == vector_bits(run_reference("token", 64))
    assert len(probe.calls) == 1


def test_huge_but_rust_representable_dimensions_are_forwarded_to_reference() -> None:
    seen: list[tuple[Any, Any]] = []

    class ReferenceProbe:
        def __init__(self, *, dimensions: Any) -> None:
            self.dimensions = dimensions

        def _hash_embed(self, text: Any) -> list[float]:
            seen.append((text, self.dimensions))
            return [0.0]

    dispatcher = Phase2DDispatcher(
        native_module=NativeMustNotRun(),
        reference_factory=ReferenceProbe,
    )
    assert dispatcher.embed_text("token", sys.maxsize) == [0.0]
    assert seen == [("token", sys.maxsize)]


def test_batch_fast_path_requires_exact_container_strings_and_safe_dimensions() -> None:
    class Probe:
        def __init__(self) -> None:
            self.calls = 0

        def embed_text(self, text: Any, dimensions: Any) -> list[float]:
            raise AssertionError("single path should not be used for a safe batch")

        def embed_texts(self, texts: Any, dimensions: Any) -> list[list[float]]:
            self.calls += 1
            return [phase2c_native.embed_text(text, dimensions) for text in texts]

    class StringList(list[str]):
        pass

    probe = Probe()
    dispatcher = Phase2DDispatcher(native_module=probe)
    texts = ["authentication", "", "AΣ\u0897A"]
    actual = dispatcher.embed_texts(texts, 64)
    expected = [run_reference(text, 64) for text in texts]
    assert [vector_bits(vector) for vector in actual] == [
        vector_bits(vector) for vector in expected
    ]
    assert probe.calls == 1

    actual = dispatcher.embed_texts(StringList(texts), 64)
    assert [vector_bits(vector) for vector in actual] == [
        vector_bits(vector) for vector in expected
    ]
    assert probe.calls == 1


def test_persisted_vectors_and_ranked_results_match_reference(tmp_path: Path) -> None:
    texts = ["authentication token", "SQLite query", "async task", "", "Straße 東京"]
    dispatcher = Phase2DDispatcher(native_module=phase2c_native)
    expected = [run_reference(text, 64) for text in texts]
    actual = dispatcher.embed_texts(texts, 64)

    def json_rows(vectors: list[list[float]]) -> list[str]:
        return [
            json.dumps(vector, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
            for vector in vectors
        ]

    expected_json = json_rows(expected)
    actual_json = json_rows(actual)
    assert actual_json == expected_json

    db_path = tmp_path / "phase2d-dispatch.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "CREATE TABLE embeddings (provider TEXT, position INTEGER, vector_json TEXT)"
        )
        connection.executemany(
            "INSERT INTO embeddings VALUES ('reference', ?, ?)",
            enumerate(expected_json),
        )
        connection.executemany(
            "INSERT INTO embeddings VALUES ('dispatch', ?, ?)",
            enumerate(actual_json),
        )
        reference_rows = connection.execute(
            "SELECT vector_json FROM embeddings WHERE provider = 'reference' ORDER BY position"
        ).fetchall()
        dispatch_rows = connection.execute(
            "SELECT vector_json FROM embeddings WHERE provider = 'dispatch' ORDER BY position"
        ).fetchall()
    assert reference_rows == dispatch_rows

    query = expected[0]

    def cosine(left: list[float], right: list[float]) -> float:
        numerator = sum(a * b for a, b in zip(left, right, strict=True))
        denominator = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
        return numerator / denominator if denominator else 0.0

    def ranked(vectors: list[list[float]]) -> list[tuple[int, float]]:
        return sorted(
            enumerate(cosine(query, vector) for vector in vectors),
            key=lambda item: item[1],
            reverse=True,
        )

    persisted_dispatch = [json.loads(row[0]) for row in dispatch_rows]
    assert ranked(persisted_dispatch) == ranked(expected)
