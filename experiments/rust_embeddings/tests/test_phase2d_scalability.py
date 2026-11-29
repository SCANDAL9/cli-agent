from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

EXPERIMENT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENT_ROOT.parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(EXPERIMENT_ROOT / "bench"))

from phase2d_scalability import (  # noqa: E402
    describe_texts,
    hash_texts,
    make_replicated_real_texts,
    make_synthetic_texts,
    resource_preflight,
    run_optional_command,
    write_synthetic_index_files,
)


def test_replicated_real_workload_is_exact_size_and_preserves_cycle() -> None:
    real = ["real alpha", "real beta", "real gamma"]
    actual = make_replicated_real_texts(real, 8)
    assert actual == [real[index % len(real)] for index in range(8)]
    assert make_replicated_real_texts(real, 8) == actual


@pytest.mark.parametrize("mode", ("repeated", "distinct"))
def test_synthetic_workloads_are_seeded_length_matched_and_unicode_diverse(mode: str) -> None:
    real = ["short", "a longer source text", "the longest sample text in this small fixture"]
    first = make_synthetic_texts(real, size=12, mode=mode, seed=0x2D2026)
    second = make_synthetic_texts(real, size=12, mode=mode, seed=0x2D2026)
    assert first == second
    assert [len(text) for text in first] == [len(real[index % 3]) for index in range(12)]
    assert any(any(ord(character) > 127 for character in text) for text in first)
    assert len(hash_texts(first)) == 64


def test_workload_description_reports_lengths_tokens_unicode_and_dimensions() -> None:
    report = describe_texts(["auth token", "東京 auth", "e\u0301 token"], dimensions=128)
    assert report["input_count"] == 3
    assert report["dimensions"] == 128
    assert report["characters"]["total"] == len("auth token東京 authe\u0301 token")
    assert report["tokens"]["raw_occurrences"] > 0
    assert report["tokens"]["weighted_occurrences"] >= report["tokens"]["raw_occurrences"]
    assert report["unicode"]["non_ascii_codepoints"] > 0
    assert report["input_sha256"] == hash_texts(["auth token", "東京 auth", "e\u0301 token"])


def test_synthetic_code_files_index_to_the_requested_chunk_count(tmp_path: Path) -> None:
    from cli_agent.search import CodeChunker

    texts = [f"authentication token {index} café 東京" for index in range(23)]
    paths = write_synthetic_index_files(texts, tmp_path, max_functions_per_file=5)
    assert len(paths) > 1
    assert [path.name for path in paths] == sorted(path.name for path in paths)
    actual_chunks = sum(len(CodeChunker.chunk_python_file(path, "phase2d-test")) for path in paths)
    assert actual_chunks == len(texts)


def test_resource_preflight_fails_closed_below_memory_or_disk_reserve() -> None:
    allowed, reason = resource_preflight(
        size=50_000,
        available_memory=700 * 1024 * 1024,
        free_disk=1024 * 1024 * 1024,
    )
    assert not allowed
    assert "available memory" in (reason or "")

    allowed, reason = resource_preflight(
        size=814,
        available_memory=1024 * 1024 * 1024,
        free_disk=1024,
    )
    assert not allowed
    assert "temporary filesystem" in (reason or "")

    allowed, reason = resource_preflight(size=814, available_memory=None, free_disk=1024**3)
    assert not allowed
    assert "MemAvailable" in (reason or "")

    allowed, reason = resource_preflight(
        size=50_000,
        available_memory=704 * 1024 * 1024,
        free_disk=1024 * 1024 * 1024,
    )
    assert allowed, reason


def test_optional_tool_version_probe_handles_missing_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing_tool(*args: object, **kwargs: object) -> Any:
        raise FileNotFoundError("tool is not available in this shell")

    monkeypatch.setattr("phase2d_scalability.subprocess.run", missing_tool)
    assert run_optional_command("rustc", "--version") is None
