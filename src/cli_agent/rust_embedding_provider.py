"""Optional Prototype B adapter with conservative dispatch and bounded native work."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import logging
import struct
import time
from collections.abc import Callable
from concurrent.futures import Future as ConcurrentFuture
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from cli_agent.search import EmbeddingProvider, FastLocalEmbeddingProvider

logger = logging.getLogger(__name__)

DIMENSIONS = 64
DEFAULT_MAX_BATCH_ITEMS = 64
DEFAULT_MAX_BATCH_BYTES = 128 * 1024
DEFAULT_QUEUE_CAPACITY = 2
SHADOW_MAX_SAMPLE_ITEMS = 128
SHADOW_MAX_SAMPLE_BYTES = 128 * 1024
SHADOW_MAX_SAMPLE_CALLS = 1

EventSink = Callable[[dict[str, Any]], None]


def load_native_extension() -> Any:
    """Import the optional extension only after Rust or shadow mode is selected."""
    return importlib.import_module("phase2c_native")


def _utf8_size(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


def _vector_digest(vectors: list[list[float]]) -> str:
    digest = hashlib.sha256()
    for vector in vectors:
        for value in vector:
            digest.update(struct.pack(">d", float(value)))
    return digest.hexdigest()


def _vectors_bitwise_equal(left: list[list[float]], right: list[list[float]]) -> bool:
    if len(left) != len(right):
        return False
    for left_vector, right_vector in zip(left, right, strict=True):
        if len(left_vector) != len(right_vector):
            return False
        if any(
            struct.pack(">d", float(left_value)) != struct.pack(">d", float(right_value))
            for left_value, right_value in zip(left_vector, right_vector, strict=True)
        ):
            return False
    return True


class RustEmbeddingProvider(EmbeddingProvider):
    """Adapter for the optional Prototype B extension.

    One provider owns one single-thread executor. A semaphore bounds submitted
    native work to one running call plus the configured queue capacity.
    """

    def __init__(
        self,
        *,
        python_provider: EmbeddingProvider | None = None,
        native_loader: Callable[[], Any] | None = None,
        event_sink: EventSink | None = None,
        max_batch_items: int = DEFAULT_MAX_BATCH_ITEMS,
        max_batch_bytes: int = DEFAULT_MAX_BATCH_BYTES,
        queue_capacity: int = DEFAULT_QUEUE_CAPACITY,
    ) -> None:
        if max_batch_items < 1 or max_batch_bytes < 1 or queue_capacity < 0:
            raise ValueError("embedding worker limits must be positive")
        self.python_provider = python_provider or FastLocalEmbeddingProvider()
        self._native_loader = native_loader or load_native_extension
        self._event_sink = event_sink
        self.max_batch_items = max_batch_items
        self.max_batch_bytes = max_batch_bytes
        self.max_inflight = 1 + queue_capacity
        self._slots = asyncio.Semaphore(self.max_inflight)
        self._native_attempted = False
        self._native: Any | None = None
        self._load_failure: str | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._active_futures: set[asyncio.Future[Any]] = set()
        self._inflight = 0
        self._closing = False
        self._closed = False

    @property
    def active_native_calls(self) -> int:
        return len(self._active_futures)

    def _emit(self, event: str, **fields: Any) -> None:
        record: dict[str, Any] = {"event": event, "provider": "rust", **fields}
        logger.info("embedding provider event", extra={"embedding_event": record})
        if self._event_sink is not None:
            try:
                self._event_sink(record)
            except Exception:
                logger.exception("embedding event sink failed")

    def _load_native(self) -> Any | None:
        if self._native_attempted:
            return self._native
        if self._closing or self._closed:
            raise RuntimeError("Rust embedding provider is closing")

        self._native_attempted = True
        started_ns = time.perf_counter_ns()
        try:
            native = self._native_loader()
        except (ModuleNotFoundError, ImportError, OSError) as exc:
            self._load_failure = (
                "extension_missing"
                if isinstance(exc, ModuleNotFoundError)
                else "extension_incompatible"
            )
            self._emit(
                "fallback",
                reason=self._load_failure,
                error_type=type(exc).__name__,
                initialization_ns=time.perf_counter_ns() - started_ns,
            )
            return None

        required = ("embed_text_gil_released", "embed_texts_gil_released")
        if any(not callable(getattr(native, name, None)) for name in required):
            self._load_failure = "extension_api_incompatible"
            self._emit(
                "fallback",
                reason=self._load_failure,
                initialization_ns=time.perf_counter_ns() - started_ns,
            )
            return None

        self._native = native
        self._emit(
            "extension_loaded",
            initialization_ns=time.perf_counter_ns() - started_ns,
        )
        return native

    def _executor_for_call(self) -> ThreadPoolExecutor:
        if self._closing or self._closed:
            raise RuntimeError("Rust embedding provider is closing")
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="cli-agent-embeddings"
            )
        return self._executor

    async def _run_native(
        self,
        function: Callable[..., Any],
        args: tuple[Any, ...],
        *,
        item_count: int,
        input_bytes: int,
    ) -> Any:
        await self._slots.acquire()
        if self._closing or self._closed:
            self._slots.release()
            raise RuntimeError("Rust embedding provider is closing")

        loop = asyncio.get_running_loop()
        executor = self._executor_for_call()
        submitted_ns = time.perf_counter_ns()
        self._inflight += 1
        self._emit(
            "native_submitted",
            inflight=self._inflight,
            queue_capacity=self.max_inflight - 1,
            item_count=item_count,
            input_bytes=input_bytes,
        )

        def invoke() -> tuple[Any, int, int]:
            started_ns = time.perf_counter_ns()
            result = function(*args)
            finished_ns = time.perf_counter_ns()
            return result, started_ns - submitted_ns, finished_ns - started_ns

        concurrent_future: ConcurrentFuture[Any] | None = None
        future: asyncio.Future[Any] | None = None
        try:
            concurrent_future = executor.submit(invoke)
            future = asyncio.wrap_future(concurrent_future, loop=loop)
            self._active_futures.add(future)
            result, queue_wait_ns, worker_execution_ns = await asyncio.shield(future)
            self._emit(
                "native_complete",
                queue_wait_ns=queue_wait_ns,
                worker_execution_ns=worker_execution_ns,
                item_count=item_count,
                input_bytes=input_bytes,
            )
            return result
        except asyncio.CancelledError:
            self._emit("cancellation", item_count=item_count, input_bytes=input_bytes)
            if concurrent_future is not None and not concurrent_future.cancel():
                if future is not None:
                    while not future.done():
                        try:
                            await asyncio.shield(future)
                        except asyncio.CancelledError:
                            # A repeated Task.cancel() must not abandon native work.
                            continue
                        except BaseException as exc:
                            self._emit(
                                "native_error",
                                error_type=type(exc).__name__,
                                item_count=item_count,
                                input_bytes=input_bytes,
                                while_cancelling=True,
                            )
                            break
            raise
        except Exception as exc:
            self._emit(
                "native_error",
                error_type=type(exc).__name__,
                item_count=item_count,
                input_bytes=input_bytes,
            )
            raise
        finally:
            if future is not None:
                self._active_futures.discard(future)
            self._inflight -= 1
            self._slots.release()

    def _fallback_event(self, reason: str, *, item_count: int, input_bytes: int) -> None:
        self._emit(
            "fallback",
            reason=reason,
            item_count=item_count,
            input_bytes=input_bytes,
        )

    async def embed_query(self, text: str) -> list[float]:
        if type(text) is not str:
            self._fallback_event("unsupported_input", item_count=1, input_bytes=0)
            return await self.python_provider.embed_query(text)

        input_bytes = _utf8_size(text)
        if input_bytes > self.max_batch_bytes:
            self._fallback_event("oversized_input", item_count=1, input_bytes=input_bytes)
            return await self.python_provider.embed_query(text)

        native = self._load_native()
        if native is None:
            return await self.python_provider.embed_query(text)

        vector = await self._run_native(
            native.embed_text_gil_released,
            (text, DIMENSIONS),
            item_count=1,
            input_bytes=input_bytes,
        )
        return list(vector)

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if type(texts) not in (list, tuple):
            self._fallback_event("unsupported_batch", item_count=0, input_bytes=0)
            return await self.python_provider.embed_texts(texts)
        if any(type(text) is not str for text in texts):
            total_bytes = sum(_utf8_size(text) for text in texts if type(text) is str)
            self._fallback_event(
                "unsupported_input", item_count=len(texts), input_bytes=total_bytes
            )
            return await self.python_provider.embed_texts(texts)
        if not texts:
            return []

        sizes = [_utf8_size(text) for text in texts]
        if all(size > self.max_batch_bytes for size in sizes):
            self._fallback_event(
                "oversized_input",
                item_count=len(texts),
                input_bytes=sum(sizes),
            )
            return await self.python_provider.embed_texts(texts)

        native = self._load_native()
        if native is None:
            return await self.python_provider.embed_texts(texts)

        results: list[list[float]] = []
        pending: list[str] = []
        pending_bytes = 0

        async def flush() -> None:
            nonlocal pending, pending_bytes
            if not pending:
                return
            vectors = await self._run_native(
                native.embed_texts_gil_released,
                (pending, DIMENSIONS),
                item_count=len(pending),
                input_bytes=pending_bytes,
            )
            results.extend([list(vector) for vector in vectors])
            pending = []
            pending_bytes = 0

        for text, size in zip(texts, sizes, strict=True):
            if size > self.max_batch_bytes:
                await flush()
                self._fallback_event("oversized_input", item_count=1, input_bytes=size)
                fallback_vectors = await self.python_provider.embed_texts([text])
                results.extend(fallback_vectors)
                continue
            if pending and (
                len(pending) >= self.max_batch_items or pending_bytes + size > self.max_batch_bytes
            ):
                await flush()
            pending.append(text)
            pending_bytes += size
        await flush()
        return results

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closing = True
        active = tuple(self._active_futures)
        if active:
            await asyncio.gather(
                *(asyncio.shield(future) for future in active),
                return_exceptions=True,
            )
        executor = self._executor
        if executor is not None:
            started_ns = time.perf_counter_ns()
            executor.shutdown(wait=True, cancel_futures=True)
            self._executor = None
            self._emit("worker_shutdown", shutdown_ns=time.perf_counter_ns() - started_ns)
        self._closed = True


class ShadowEmbeddingProvider(EmbeddingProvider):
    """Python-authoritative, bounded Prototype B shadow comparison."""

    def __init__(
        self,
        *,
        python_provider: EmbeddingProvider,
        rust_provider: RustEmbeddingProvider,
        max_sample_items: int = SHADOW_MAX_SAMPLE_ITEMS,
        max_sample_bytes: int = SHADOW_MAX_SAMPLE_BYTES,
        max_sample_calls: int = SHADOW_MAX_SAMPLE_CALLS,
        event_sink: EventSink | None = None,
    ) -> None:
        if max_sample_items < 1 or max_sample_bytes < 1 or max_sample_calls < 1:
            raise ValueError("shadow limits must be positive")
        self.python_provider = python_provider
        self.rust_provider = rust_provider
        self.max_sample_items = max_sample_items
        self.max_sample_bytes = max_sample_bytes
        self.max_sample_calls = max_sample_calls
        self._event_sink = event_sink
        self._sample_calls = 0

    def _emit(self, event: str, **fields: Any) -> None:
        record: dict[str, Any] = {"event": event, "provider": "shadow", **fields}
        logger.info("embedding provider event", extra={"embedding_event": record})
        if self._event_sink is not None:
            try:
                self._event_sink(record)
            except Exception:
                logger.exception("shadow event sink failed")

    async def _compare(self, texts: list[str], python_vectors: list[list[float]]) -> None:
        if self._sample_calls >= self.max_sample_calls or not texts:
            return
        if any(type(text) is not str for text in texts):
            self._emit("shadow_skipped", reason="unsupported_input")
            return

        sample: list[str] = []
        total_bytes = 0
        for text in texts:
            size = _utf8_size(text)
            if size > self.max_sample_bytes:
                break
            if len(sample) >= self.max_sample_items or total_bytes + size > self.max_sample_bytes:
                break
            sample.append(text)
            total_bytes += size
        if not sample:
            self._emit("shadow_skipped", reason="oversized_input")
            return

        self._sample_calls += 1
        native = self.rust_provider._load_native()
        if native is None:
            self._emit(
                "shadow_skipped",
                reason=self.rust_provider._load_failure or "extension_unavailable",
                sample_count=len(sample),
                sample_bytes=total_bytes,
            )
            return

        try:
            rust_vectors = await self.rust_provider.embed_texts(sample)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._emit(
                "shadow_error",
                error_type=type(exc).__name__,
                sample_count=len(sample),
                sample_bytes=total_bytes,
            )
            return

        expected = python_vectors[: len(sample)]
        matches = _vectors_bitwise_equal(expected, rust_vectors)
        self._emit(
            "shadow_comparison",
            result="match" if matches else "mismatch",
            sample_count=len(sample),
            sample_bytes=total_bytes,
            python_digest=_vector_digest(expected),
            rust_digest=_vector_digest(rust_vectors),
        )

    async def embed_query(self, text: str) -> list[float]:
        python_vector = await self.python_provider.embed_query(text)
        await self._compare([text], [python_vector])
        return python_vector

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        python_vectors = await self.python_provider.embed_texts(texts)
        if type(texts) not in (list, tuple):
            self._emit("shadow_skipped", reason="unsupported_batch")
            return python_vectors
        await self._compare(list(texts), python_vectors)
        return python_vectors

    async def aclose(self) -> None:
        await self.rust_provider.aclose()


def create_embedding_provider(
    mode: str,
    *,
    event_sink: EventSink | None = None,
) -> EmbeddingProvider:
    """Construct a provider for the explicitly configured application mode."""
    if mode == "python":
        return FastLocalEmbeddingProvider()
    python_provider = FastLocalEmbeddingProvider()
    rust_provider = RustEmbeddingProvider(
        python_provider=python_provider,
        event_sink=event_sink,
    )
    if mode == "rust":
        return rust_provider
    if mode == "shadow":
        return ShadowEmbeddingProvider(
            python_provider=python_provider,
            rust_provider=rust_provider,
            event_sink=event_sink,
        )
    raise ValueError("embedding provider must be python, rust, or shadow")
