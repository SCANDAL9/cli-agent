"""Conservative experimental dispatch between Rust B and the frozen Python reference.

The native fast path is limited to exact built-in strings and integer dimensions
in 1..=256. This is a measured experiment envelope, not a restriction on the
reference contract: every other input is evaluated by the original Python code.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from cli_agent.search import FastLocalEmbeddingProvider

try:
    import phase2c_native
except ModuleNotFoundError:
    phase2c_native = None

try:
    from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider
except ModuleNotFoundError:
    ReferenceFastLocalEmbeddingProvider = FastLocalEmbeddingProvider

MIN_NATIVE_DIMENSIONS = 1
MAX_NATIVE_DIMENSIONS = 256
_DEFAULT_NATIVE = object()


class Phase2DDispatcher:
    """Select Rust only for inputs inside the explicitly tested fast-path envelope."""

    def __init__(
        self,
        native_module: Any = _DEFAULT_NATIVE,
        reference_factory: Callable[..., Any] = ReferenceFastLocalEmbeddingProvider,
    ) -> None:
        self._native = phase2c_native if native_module is _DEFAULT_NATIVE else native_module
        self._reference_factory = reference_factory

    @staticmethod
    def _native_dimensions(dimensions: Any) -> bool:
        return (
            type(dimensions) is int and MIN_NATIVE_DIMENSIONS <= dimensions <= MAX_NATIVE_DIMENSIONS
        )

    def embed_text(self, text: Any, dimensions: Any = 64) -> list[float]:
        if self._native is not None and type(text) is str and self._native_dimensions(dimensions):
            return self._native.embed_text(text, dimensions)
        return self._reference_embed(text, dimensions)

    def _reference_embed(self, text: Any, dimensions: Any) -> list[float]:
        return self._reference_factory(dimensions=dimensions)._hash_embed(text)

    def embed_texts(self, texts: Iterable[Any], dimensions: Any = 64) -> list[list[float]]:
        if (
            type(texts) in (list, tuple)
            and self._native is not None
            and self._native_dimensions(dimensions)
            and all(type(text) is str for text in texts)
        ):
            return self._native.embed_texts(texts, dimensions)
        return [self._reference_embed(text, dimensions) for text in texts]
