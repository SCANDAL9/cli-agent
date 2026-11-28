#!/usr/bin/env python3
"""Run paired Phase 1B re-measurements and the shared-database search control."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
RUST_ROOT = HERE.parent
REPO_ROOT = RUST_ROOT.parents[1]
OUTPUT_PATH = REPO_ROOT / "artifacts" / "performance" / "phase2b" / "methodology.json"
PHASE1B_RESULTS = REPO_ROOT / "artifacts" / "performance" / "phase1b" / "results.json"
PHASE1B_REPORT = REPO_ROOT / "artifacts" / "performance" / "phase1b" / "report.md"

sys.path.insert(0, str(REPO_ROOT / "scripts" / "performance"))
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(RUST_ROOT))

from phase1b_hash_embed import (  # noqa: E402
    ReferenceFastLocalEmbeddingProvider,
    _result_digest,
    load_real_workload,
    variant_hash_cache,
)
from cli_agent.search import FastLocalEmbeddingProvider, HybridSearchEngine  # noqa: E402
from bench.phase2b_methodology import (  # noqa: E402
    benchmark_interleaved,
    snapshot_environment,
)


SEEDS = {"embedding": 0x2B2026, "expansion": 0x2B2027, "search": 0x2B2028}
REPETITIONS = 30
WARMUPS = 3
PROJECT_KEY = "phase2b-isolated"
QUERIES = [
    "authentication token",
    "SQLite database query",
    "async coroutine task",
    "pytest assertion regression",
]


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def read_git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()


def repository_metadata() -> dict[str, Any]:
    relevant_diff = read_git("diff", "--", "src/cli_agent/search.py")
    return {
        "commit": read_git("rev-parse", "HEAD"),
        "branch": read_git("branch", "--show-current"),
        "search_py_sha256": sha256_bytes((REPO_ROOT / "src/cli_agent/search.py").read_bytes()),
        "relevant_search_diff_sha256": sha256_bytes(relevant_diff.encode()),
        "relevant_search_diff_bytes": len(relevant_diff.encode()),
    }


class HashCacheProvider(ReferenceFastLocalEmbeddingProvider):
    def _hash_embed(self, text: str) -> list[float]:
        return variant_hash_cache(text, self.dimensions)


class PrecomputedQueryProvider(ReferenceFastLocalEmbeddingProvider):
    def __init__(self, vectors: dict[str, list[float]]) -> None:
        super().__init__()
        self.vectors = vectors

    async def embed_query(self, text: str) -> list[float]:
        return self.vectors[text]


def logical_database_digest(db_path: Path) -> str:
    import sqlite3

    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as connection:
        rows = connection.execute(
            """SELECT id, project_key, file_path, symbol_name, symbol_type,
                      start_line, end_line, content, embedding
               FROM code_chunks ORDER BY id"""
        ).fetchall()
    return _result_digest(rows)


async def seed_shared_database(files: list[Path], db_path: Path) -> dict[str, Any]:
    engine = HybridSearchEngine(
        db_path=db_path, embedding_provider=ReferenceFastLocalEmbeddingProvider()
    )
    start = time.perf_counter_ns()
    chunk_count = 0
    for path in files:
        chunk_count += await engine.index_file(path, PROJECT_KEY)
    elapsed = time.perf_counter_ns() - start
    return {
        "indexed_chunks": chunk_count,
        "setup_wall_ns": elapsed,
        "logical_content_sha256": logical_database_digest(db_path),
    }


async def search_bundle(db_path: Path, provider: FastLocalEmbeddingProvider) -> dict[str, Any]:
    engine = HybridSearchEngine(db_path=db_path, embedding_provider=provider)
    return {
        query: await engine.search(query, project_key=PROJECT_KEY, limit=5)
        for query in QUERIES
    }


async def run() -> dict[str, Any]:
    baseline_hashes = {
        str(path.relative_to(REPO_ROOT)): sha256_bytes(path.read_bytes())
        for path in (PHASE1B_RESULTS, PHASE1B_REPORT)
    }
    workload = load_real_workload()
    texts = workload["texts"]
    if len(texts) != 814:
        raise AssertionError(f"expected 814 chunks, got {len(texts)}")
    reference = ReferenceFastLocalEmbeddingProvider()
    cached = HashCacheProvider()

    before_environment = snapshot_environment()
    embedding = await benchmark_interleaved(
        "embed_texts:814-phase0-chunks",
        {
            "python_original": lambda: reference.embed_texts(texts),
            "python_hash_cache": lambda: cached.embed_texts(texts),
        },
        REPETITIONS,
        WARMUPS,
        SEEDS["embedding"],
    )

    expansion = await benchmark_interleaved(
        "expand_tokens:814-phase0-chunks",
        {
            "reference_schedule": lambda: asyncio.sleep(
                0, result=[reference._expand_tokens(text) for text in texts]
            ),
            "hash_cache_schedule": lambda: asyncio.sleep(
                0, result=[reference._expand_tokens(text) for text in texts]
            ),
        },
        REPETITIONS,
        WARMUPS,
        SEEDS["expansion"],
    )

    search_case: dict[str, Any]
    with tempfile.TemporaryDirectory(prefix="phase2b-shared-search-") as directory:
        db_path = Path(directory) / "shared-golden.sqlite3"
        setup = await seed_shared_database(workload["files"], db_path)
        if setup["indexed_chunks"] != 814:
            raise AssertionError(f"shared DB has {setup['indexed_chunks']} chunks, expected 814")

        query_vectors = {query: reference._hash_embed(query) for query in QUERIES}
        providers: dict[str, FastLocalEmbeddingProvider] = {
            "python_original_query": reference,
            "python_hash_cache_query": cached,
            "precomputed_query_control": PrecomputedQueryProvider(query_vectors),
        }
        before_db_digest = logical_database_digest(db_path)
        if before_db_digest != setup["logical_content_sha256"]:
            raise AssertionError("shared search database changed immediately after setup")

        search_result = await benchmark_interleaved(
            "full_search:shared_814_golden_vectors",
            {
                name: (lambda provider=provider: search_bundle(db_path, provider))
                for name, provider in providers.items()
            },
            REPETITIONS,
            WARMUPS,
            SEEDS["search"],
        )
        after_db_digest = logical_database_digest(db_path)
        if after_db_digest != before_db_digest:
            raise AssertionError("search control mutated the shared golden-vector database")
        search_case = {
            "setup": setup,
            "queries": QUERIES,
            "search": search_result,
            "database_logical_sha256_before": before_db_digest,
            "database_logical_sha256_after": after_db_digest,
            "database_unchanged": before_db_digest == after_db_digest,
            "database_shared_by_all_variants": True,
            "golden_vectors_seeded_by": "Phase 1B frozen Python reference",
        }

    after_environment = snapshot_environment()
    after_hashes = {
        str(path.relative_to(REPO_ROOT)): sha256_bytes(path.read_bytes())
        for path in (PHASE1B_RESULTS, PHASE1B_REPORT)
    }
    if baseline_hashes != after_hashes:
        raise AssertionError("historical Phase 1B artifacts changed during methodology run")

    return {
        "schema_version": "2.0",
        "captured_at_utc": datetime.now(UTC).isoformat(),
        "methodology": {
            "seed": SEEDS,
            "repetitions": REPETITIONS,
            "warmups": WARMUPS,
            "paired_randomized_interleaving": True,
            "timing_instrumentation": "perf_counter_ns + process_time_ns only; digest checks outside timed intervals",
            "environment_before": before_environment,
            "environment_after": after_environment,
            "python": sys.version,
            "python_executable": sys.executable,
            "os": platform.platform(),
            "repository": repository_metadata(),
        },
        "workload": {
            "file_count": workload["file_count"],
            "chunk_count": workload["chunk_count"],
            "corpus_sha256": workload["corpus"]["sha256"],
            "phase0_commit": workload["phase0_commit"],
            "phase0_corpus_sha256": workload["phase0_corpus_sha256"],
        },
        "python_variant_comparison": {
            "embedding": embedding,
            "unchanged_expansion_function_schedule_control": expansion,
            "interpretation": (
                "Expansion runs the same frozen function in both schedule labels; differences are ordering/system noise, not a code change."
            ),
        },
        "search_regression_control": search_case,
        "historical_artifacts": {
            "sha256_before": baseline_hashes,
            "sha256_after": after_hashes,
            "unchanged": baseline_hashes == after_hashes,
        },
        "limitations": [
            "Thermal/frequency/load sensors are sampled only around the batch and may be unavailable or coarse.",
            "The event loop is single-threaded; process CPU time includes only this process and does not identify Python versus native time.",
            "Database setup is timed separately and excluded from full-search samples; all search variants share the same seeded database.",
            "The precomputed query provider removes embedding computation but still pays Python async dispatch and the complete SQLite/JSON/vector/ranking path.",
        ],
    }


def main() -> None:
    result = asyncio.run(run())
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH.relative_to(REPO_ROOT)}")
    print(f"Corpus: {result['workload']['file_count']} files / {result['workload']['chunk_count']} chunks")
    print(f"Search DB unchanged: {result['search_regression_control']['database_unchanged']}")


if __name__ == "__main__":
    main()
