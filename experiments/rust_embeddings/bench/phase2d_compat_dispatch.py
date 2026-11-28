"""Conservative experimental dispatch between Rust B and the frozen Python reference.

The native fast path is limited to exact built-in strings and integer dimensions
in 1..=256. This is a measured experiment envelope, not a restriction on the
reference contract: every other input is evaluated by the original Python code.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

import phase2c_native
from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider

MIN_NATIVE_DIMENSIONS = 1
MAX_NATIVE_DIMENSIONS = 256


class Phase2DDispatcher:
    """Select Rust only for inputs inside the explicitly tested fast-path envelope."""

    def __init__(
        self,
        native_module: Any = phase2c_native,
        reference_factory: Callable[..., ReferenceFastLocalEmbeddingProvider] = (
            ReferenceFastLocalEmbeddingProvider
        ),
    ) -> None:
        self._native = native_module
        self._reference_factory = reference_factory

    @staticmethod
    def _native_dimensions(dimensions: Any) -> bool:
        return (
            type(dimensions) is int and MIN_NATIVE_DIMENSIONS <= dimensions <= MAX_NATIVE_DIMENSIONS
        )

    def embed_text(self, text: Any, dimensions: Any = 64) -> list[float]:
        if type(text) is str and self._native_dimensions(dimensions):
            return self._native.embed_text(text, dimensions)
        return self._reference_embed(text, dimensions)

    def _reference_embed(self, text: Any, dimensions: Any) -> list[float]:
        return self._reference_factory(dimensions=dimensions)._hash_embed(text)

    def embed_texts(self, texts: Iterable[Any], dimensions: Any = 64) -> list[list[float]]:
        if (
            type(texts) in (list, tuple)
            and self._native_dimensions(dimensions)
            and all(type(text) is str for text in texts)
        ):
            return self._native.embed_texts(texts, dimensions)
        return [self._reference_embed(text, dimensions) for text in texts]
