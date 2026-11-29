import asyncio
import threading
from unittest.mock import Mock

import pytest

from cli_agent.search import FastLocalEmbeddingProvider


class FakePythonProvider:
    def __init__(self):
        self.query_calls = []
        self.batch_calls = []

    async def embed_query(self, text):
        self.query_calls.append(text)
        return [float(len(str(text)))]

    async def embed_texts(self, texts):
        self.batch_calls.append(list(texts))
        return [[float(len(str(text)))] for text in texts]


class FakeNative:
    def __init__(self):
        self.query_calls = []
        self.batch_calls = []

    def embed_text_gil_released(self, text, dimensions):
        self.query_calls.append((text, dimensions))
        return [float(len(text))]

    def embed_texts_gil_released(self, texts, dimensions):
        values = list(texts)
        self.batch_calls.append((values, dimensions))
        return [[float(len(text))] for text in values]


@pytest.mark.unit
def test_python_mode_does_not_load_native_extension(monkeypatch):
    from cli_agent import rust_embedding_provider as provider_module

    loader = Mock(side_effect=AssertionError("native extension must remain lazy"))
    monkeypatch.setattr(provider_module, "load_native_extension", loader)

    provider = provider_module.create_embedding_provider("python")
    assert isinstance(provider, FastLocalEmbeddingProvider)
    loader.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_missing_extension_falls_back_with_reason_event():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    python = FakePythonProvider()
    events = []

    def missing_extension():
        raise ModuleNotFoundError("phase2c_native")

    provider = RustEmbeddingProvider(
        python_provider=python,
        native_loader=missing_extension,
        event_sink=events.append,
    )
    expected = await python.embed_query("question")
    actual = await provider.embed_query("question")

    assert actual == expected
    assert python.query_calls == ["question", "question"]
    assert any(
        event["event"] == "fallback" and event["reason"] == "extension_missing" for event in events
    )
    await provider.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_incompatible_extension_api_falls_back_to_python():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    python = FakePythonProvider()
    events = []
    provider = RustEmbeddingProvider(
        python_provider=python,
        native_loader=lambda: object(),
        event_sink=events.append,
    )

    assert await provider.embed_query("fallback") == [8.0]
    assert python.query_calls == ["fallback"]
    assert any(
        event["event"] == "fallback" and event["reason"] == "extension_api_incompatible"
        for event in events
    )
    await provider.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_incompatible_extension_import_error_is_classified():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    python = FakePythonProvider()
    events = []

    def incompatible_extension():
        raise OSError("dynamic loader rejected extension")

    provider = RustEmbeddingProvider(
        python_provider=python,
        native_loader=incompatible_extension,
        event_sink=events.append,
    )

    assert await provider.embed_query("fallback") == [8.0]
    assert any(
        event["event"] == "fallback" and event["reason"] == "extension_incompatible"
        for event in events
    )
    await provider.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_unexpected_extension_loader_error_propagates():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    python = FakePythonProvider()

    def broken_loader():
        raise RuntimeError("unexpected loader defect")

    provider = RustEmbeddingProvider(
        python_provider=python,
        native_loader=broken_loader,
    )
    with pytest.raises(RuntimeError, match="unexpected loader defect"):
        await provider.embed_query("query")
    assert python.query_calls == []
    await provider.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_unexpected_native_compute_error_is_not_hidden():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    python = FakePythonProvider()

    class BrokenNative(FakeNative):
        def embed_text_gil_released(self, text, dimensions):
            raise RuntimeError("kernel bug")

    provider = RustEmbeddingProvider(python_provider=python, native_loader=lambda: BrokenNative())
    with pytest.raises(RuntimeError, match="kernel bug"):
        await provider.embed_query("query")
    assert python.query_calls == []
    await provider.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_non_builtin_string_falls_back_to_python():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    class CustomString(str):
        pass

    python = FakePythonProvider()
    native = FakeNative()
    provider = RustEmbeddingProvider(python_provider=python, native_loader=lambda: native)

    assert await provider.embed_query(CustomString("query")) == [5.0]
    assert python.query_calls == [CustomString("query")]
    assert native.query_calls == []
    await provider.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_batches_preserve_order_and_respect_item_limit():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    python = FakePythonProvider()
    native = FakeNative()
    provider = RustEmbeddingProvider(
        python_provider=python,
        native_loader=lambda: native,
        max_batch_items=2,
        max_batch_bytes=100,
    )

    assert await provider.embed_texts(["a", "bb", "ccc"]) == [[1.0], [2.0], [3.0]]
    assert native.batch_calls == [(["a", "bb"], 64), (["ccc"], 64)]
    await provider.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_oversized_item_uses_python_without_truncation():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    python = FakePythonProvider()
    native = FakeNative()
    events = []
    provider = RustEmbeddingProvider(
        python_provider=python,
        native_loader=lambda: native,
        max_batch_items=4,
        max_batch_bytes=2,
        event_sink=events.append,
    )

    texts = ["ok", "this is too large", "x"]
    assert await provider.embed_texts(texts) == [[2.0], [17.0], [1.0]]
    assert native.batch_calls == [(["ok"], 64), (["x"], 64)]
    assert python.batch_calls == [["this is too large"]]
    assert any(
        event["event"] == "fallback" and event["reason"] == "oversized_input" for event in events
    )
    await provider.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_native_submission_window_is_one_worker_plus_two_queued():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    started = threading.Event()
    release = threading.Event()

    class BlockingNative(FakeNative):
        def embed_text_gil_released(self, text, dimensions):
            started.set()
            if not release.wait(2):
                raise TimeoutError("test gate was not released")
            return [float(len(text))]

    events = []
    provider = RustEmbeddingProvider(
        python_provider=FakePythonProvider(),
        native_loader=lambda: BlockingNative(),
        queue_capacity=2,
        event_sink=events.append,
    )
    tasks = [asyncio.create_task(provider.embed_query(f"query-{index}")) for index in range(6)]
    assert await asyncio.to_thread(started.wait, 1.0)
    await asyncio.sleep(0.03)

    submitted = [event["inflight"] for event in events if event["event"] == "native_submitted"]
    assert max(submitted) == 3
    release.set()
    assert len(await asyncio.gather(*tasks)) == 6
    await provider.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancel_waits_for_active_native_call_and_releases_worker():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    started = threading.Event()
    release = threading.Event()

    class BlockingNative(FakeNative):
        def embed_text_gil_released(self, text, dimensions):
            started.set()
            if not release.wait(2):
                raise TimeoutError("test gate was not released")
            return [1.0]

    provider = RustEmbeddingProvider(native_loader=lambda: BlockingNative())
    task = asyncio.create_task(provider.embed_query("query"))
    assert await asyncio.to_thread(started.wait, 1.0)

    task.cancel()
    await asyncio.sleep(0.03)
    assert not task.done(), "cancellation must wait for running native work"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await provider.aclose()
    assert provider.active_native_calls == 0


@pytest.mark.unit
@pytest.mark.asyncio
async def test_repeated_cancel_still_waits_for_active_native_call():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    started = threading.Event()
    release = threading.Event()

    class BlockingNative(FakeNative):
        def embed_text_gil_released(self, text, dimensions):
            started.set()
            if not release.wait(2):
                raise TimeoutError("test gate was not released")
            return [1.0]

    provider = RustEmbeddingProvider(native_loader=lambda: BlockingNative())
    task = asyncio.create_task(provider.embed_query("query"))
    assert await asyncio.to_thread(started.wait, 1.0)

    task.cancel()
    await asyncio.sleep(0.03)
    assert not task.done(), "first cancellation must wait for running native work"
    task.cancel()
    await asyncio.sleep(0.03)
    assert not task.done(), "repeated cancellation must not abandon native work"
    assert provider.active_native_calls == 1

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await provider.aclose()
    assert provider.active_native_calls == 0


@pytest.mark.unit
@pytest.mark.asyncio
async def test_shadow_uses_python_output_and_limits_native_sample():
    from cli_agent.rust_embedding_provider import (
        RustEmbeddingProvider,
        ShadowEmbeddingProvider,
    )

    python = FakePythonProvider()
    native = FakeNative()
    events = []
    rust = RustEmbeddingProvider(
        python_provider=python,
        native_loader=lambda: native,
        event_sink=events.append,
    )
    shadow = ShadowEmbeddingProvider(
        python_provider=python,
        rust_provider=rust,
        max_sample_items=2,
        max_sample_bytes=64,
        max_sample_calls=1,
        event_sink=events.append,
    )

    assert await shadow.embed_texts(["a", "bb", "ccc"]) == [
        [1.0],
        [2.0],
        [3.0],
    ]
    assert native.batch_calls == [(["a", "bb"], 64)]
    assert any(
        event["event"] == "shadow_comparison" and event["result"] == "match" for event in events
    )
    await shadow.aclose()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_real_python_provider_remains_exact_fallback():
    from cli_agent.rust_embedding_provider import RustEmbeddingProvider

    python = FastLocalEmbeddingProvider()
    reference = await python.embed_query("camelCase and café")
    provider = RustEmbeddingProvider(
        python_provider=python,
        native_loader=lambda: (_ for _ in ()).throw(ModuleNotFoundError()),
    )
    assert await provider.embed_query("camelCase and café") == reference
    await provider.aclose()
