from __future__ import annotations

import importlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cli_agent import search
from cli_agent.rust_embedding_provider import RustEmbeddingProvider
from cli_agent.search import FastLocalEmbeddingProvider, HybridSearchEngine

app_main = importlib.import_module("cli_agent.main")


def test_python_mode_configures_and_logs_the_existing_provider_default(monkeypatch, caplog):
    configured = []
    monkeypatch.setattr(app_main, "configure_embedding_provider_factory", configured.append)

    with caplog.at_level("INFO", logger="cli_agent.main"):
        app_main._configure_embedding_provider(SimpleNamespace(embedding_provider="python"))

    assert configured == [None]
    assert any(
        record.embedding_event == {"event": "provider_selected", "provider": "python"}
        for record in caplog.records
    )


def test_opt_in_provider_factory_is_lazy(monkeypatch):
    configured = []
    created = []
    monkeypatch.setattr(app_main, "configure_embedding_provider_factory", configured.append)
    monkeypatch.setattr(
        "cli_agent.rust_embedding_provider.create_embedding_provider",
        lambda mode: created.append(mode) or object(),
    )

    app_main._configure_embedding_provider(SimpleNamespace(embedding_provider="rust"))

    assert created == []
    assert callable(configured[0])
    configured[0]()
    assert created == ["rust"]


@pytest.mark.asyncio
async def test_cli_cleanup_closes_the_engine_even_on_error(monkeypatch):
    closer = AsyncMock()
    monkeypatch.setattr(app_main, "close_hybrid_search_engine", closer)

    async def fail():
        raise RuntimeError("expected")

    with pytest.raises(RuntimeError, match="expected"):
        await app_main._run_cli_with_cleanup(fail())

    closer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_close_hybrid_search_engine_closes_provider_and_resets_factory(monkeypatch):
    provider = SimpleNamespace(aclose=AsyncMock())
    engine = SimpleNamespace(aclose=AsyncMock())
    monkeypatch.setattr(search, "_global_search_engine", engine)
    monkeypatch.setattr(search, "_embedding_provider_factory", lambda: provider)

    await search.close_hybrid_search_engine()

    engine.aclose.assert_awaited_once_with()
    assert search._global_search_engine is None
    assert search._embedding_provider_factory is None


@pytest.mark.asyncio
async def test_native_and_python_preserve_persisted_vectors_and_search(tmp_path):
    try:
        native = importlib.import_module("phase2c_native")
    except (ImportError, OSError) as exc:
        pytest.skip(f"optional Phase 2C extension is unavailable: {exc}")

    source = tmp_path / "source"
    source.mkdir()
    (source / "sample.py").write_text(
        "class AccountService:\n"
        "    def authenticate_user(self, username: str) -> bool:\n"
        "        return bool(username)\n\n"
        "def charge_payment(amount: float) -> float:\n"
        "    return amount\n",
        encoding="utf-8",
    )
    python_engine = HybridSearchEngine(
        db_path=tmp_path / "python.db",
        embedding_provider=FastLocalEmbeddingProvider(),
    )
    rust_engine = HybridSearchEngine(
        db_path=tmp_path / "rust.db",
        embedding_provider=RustEmbeddingProvider(native_loader=lambda: native),
    )

    try:
        python_count = await python_engine.index_directory(source, "phase3a")
        rust_count = await rust_engine.index_directory(source, "phase3a")
        assert python_count == rust_count > 0

        def stored_rows(engine):
            with engine.storage_engine.connect() as connection:
                return [
                    tuple(
                        row[key]
                        for key in (
                            "id",
                            "file_path",
                            "symbol_name",
                            "symbol_type",
                            "start_line",
                            "end_line",
                            "content",
                            "embedding",
                        )
                    )
                    for row in connection.execute(
                        "SELECT id, file_path, symbol_name, symbol_type, "
                        "start_line, end_line, content, embedding "
                        "FROM code_chunks ORDER BY id"
                    ).fetchall()
                ]

        python_rows = stored_rows(python_engine)
        rust_rows = stored_rows(rust_engine)
        assert python_rows == rust_rows
        assert all(row[-1] is not None and json.loads(row[-1]) for row in python_rows)

        python_results = await python_engine.search(
            "authenticate account", project_key="phase3a", limit=5
        )
        rust_results = await rust_engine.search(
            "authenticate account", project_key="phase3a", limit=5
        )
        assert python_results == rust_results
    finally:
        await python_engine.aclose()
        await rust_engine.aclose()
