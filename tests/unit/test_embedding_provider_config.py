from pathlib import Path
from unittest.mock import patch

import pytest

from cli_agent.config import load_config


@pytest.mark.unit
def test_embedding_provider_defaults_to_python(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("CLI_AGENT_EMBEDDING_PROVIDER", raising=False)
    with patch("subprocess.run", side_effect=RuntimeError("gcloud missing")):
        config = load_config(tmp_path / "missing.toml")
    assert config.embedding_provider == "python"


@pytest.mark.unit
def test_embedding_provider_loads_from_toml_and_environment_overrides(tmp_path: Path, monkeypatch):
    config_path = tmp_path / "config.toml"
    config_path.write_text('[embeddings]\nprovider = "rust"\n', encoding="utf-8")
    monkeypatch.delenv("CLI_AGENT_EMBEDDING_PROVIDER", raising=False)
    with patch("subprocess.run", side_effect=RuntimeError("gcloud missing")):
        assert load_config(config_path).embedding_provider == "rust"

    monkeypatch.setenv("CLI_AGENT_EMBEDDING_PROVIDER", "shadow")
    with patch("subprocess.run", side_effect=RuntimeError("gcloud missing")):
        assert load_config(config_path).embedding_provider == "shadow"


@pytest.mark.unit
@pytest.mark.parametrize("provider", ["", "native", "RUSTY", "python-rust"])
def test_embedding_provider_rejects_unknown_mode(tmp_path: Path, monkeypatch, provider: str):
    monkeypatch.setenv("CLI_AGENT_EMBEDDING_PROVIDER", provider)
    with patch("subprocess.run", side_effect=RuntimeError("gcloud missing")):
        with pytest.raises(ValueError, match="CLI_AGENT_EMBEDDING_PROVIDER"):
            load_config(tmp_path / "missing.toml")
