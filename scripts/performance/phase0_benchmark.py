#!/usr/bin/env python3
"""Isolated, dependency-free Phase 0 performance audit for cli-agent.

The harness reads production Python sources but writes all databases and worker
state to temporary directories. It deliberately does not load application
storage configuration or credentials and uses explicit temporary SQLite files.
"""

from __future__ import annotations

import argparse
import asyncio
import cProfile
import datetime as dt
import hashlib
import importlib.metadata
import json
import os
import platform
import pstats
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections import Counter
from pathlib import Path
from typing import Any, Callable


REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = REPO_ROOT / "src" / "cli_agent"
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

SCHEMA_VERSION = "cli-agent-phase0-performance/v1"
EXCLUDED_PARTS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "build",
    "dist",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "node_modules",
}
RELEVANT_DIFF_PATHS = (
    "src/cli_agent/main.py",
    "src/cli_agent/lsp.py",
    "src/cli_agent/search.py",
    "src/cli_agent/code_graph.py",
    "src/cli_agent/storage",
)


def _run_readonly(args: list[str], *, cwd: Path = REPO_ROOT) -> str | None:
    try:
        result = subprocess.run(
            args,
            cwd=cwd,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _source_files(root: Path = SOURCE_ROOT) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        path
        for path in root.rglob("*.py")
        if not any(part in EXCLUDED_PARTS for part in path.parts)
    )


def corpus_manifest() -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    aggregate = hashlib.sha256()
    byte_count = 0
    for path in _source_files():
        data = path.read_bytes()
        relative = path.relative_to(REPO_ROOT).as_posix()
        digest = _sha256(data)
        byte_count += len(data)
        files.append({"path": relative, "bytes": len(data), "sha256": digest})
        aggregate.update(relative.encode("utf-8"))
        aggregate.update(b"\0")
        aggregate.update(str(len(data)).encode("ascii"))
        aggregate.update(b"\0")
        aggregate.update(bytes.fromhex(digest))
        aggregate.update(b"\n")
    return {
        "root": "src/cli_agent",
        "policy": "sorted relative POSIX paths; exact file bytes; SHA-256(path NUL size NUL file-digest LF)",
        "file_count": len(files),
        "raw_bytes": byte_count,
        "sha256": aggregate.hexdigest(),
        "files": files,
    }


def _python_versions() -> list[dict[str, str]]:
    candidates = {sys.executable}
    for name in ("python3", "python"):
        located = shutil.which(name)
        if located:
            candidates.add(located)
    results: list[dict[str, str]] = []
    for executable in sorted(candidates):
        version = _run_readonly([executable, "--version"])
        results.append({"executable": _display_path(executable), "version": version or "unavailable"})
    return results


def _cpu_model() -> str | None:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        try:
            for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.lower().startswith(("model name", "hardware")) and ":" in line:
                    return line.split(":", 1)[1].strip()
        except OSError:
            return None
    return platform.processor() or None


def _total_memory_bytes() -> int | None:
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            for line in meminfo.read_text(encoding="ascii", errors="replace").splitlines():
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
        except (OSError, ValueError, IndexError):
            return None
    return None


def _diff_fingerprint() -> dict[str, Any]:
    paths = list(RELEVANT_DIFF_PATHS)
    unstaged = subprocess.run(
        ["git", "diff", "--binary", "--", *paths],
        cwd=REPO_ROOT,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    staged = subprocess.run(
        ["git", "diff", "--cached", "--binary", "--", *paths],
        cwd=REPO_ROOT,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    names = _run_readonly(["git", "diff", "--name-only", "--", *paths]) or ""
    staged_names = _run_readonly(["git", "diff", "--cached", "--name-only", "--", *paths]) or ""
    if unstaged.returncode != 0 or staged.returncode != 0:
        return {"available": False, "paths": paths}
    combined = b"UNSTAGED\0" + unstaged.stdout + b"\0STAGED\0" + staged.stdout
    return {
        "available": True,
        "paths": sorted(set(names.splitlines() + staged_names.splitlines())),
        "sha256": _sha256(combined),
        "patch_bytes": len(combined),
        "patch_contents_recorded": False,
    }


def _full_tracked_diff_fingerprint() -> dict[str, Any]:
    unstaged = subprocess.run(
        ["git", "diff", "--binary"], cwd=REPO_ROOT, check=False,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    staged = subprocess.run(
        ["git", "diff", "--cached", "--binary"], cwd=REPO_ROOT, check=False,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    names = _run_readonly(["git", "diff", "--name-only"]) or ""
    staged_names = _run_readonly(["git", "diff", "--cached", "--name-only"]) or ""
    if unstaged.returncode != 0 or staged.returncode != 0:
        return {"available": False}
    combined = b"UNSTAGED\0" + unstaged.stdout + b"\0STAGED\0" + staged.stdout
    return {
        "available": True,
        "paths": sorted(set(names.splitlines() + staged_names.splitlines())),
        "sha256": _sha256(combined),
        "patch_bytes": len(combined),
        "patch_contents_recorded": False,
    }


def _display_path(path: str | Path) -> str:
    value = str(path)
    try:
        return Path(path).resolve().relative_to(REPO_ROOT).as_posix()
    except (ValueError, OSError):
        return Path(value).name if value.startswith("/") else value


def _profile_name(filename: str) -> str:
    if filename == "~" or filename.startswith("~"):
        return filename
    return _display_path(filename)


def _is_application_python(filename: str) -> bool:
    normalized = filename.replace("\\", "/")
    return normalized.startswith("src/cli_agent/") or "/src/cli_agent/" in normalized


def _profile_summary(profiler: cProfile.Profile) -> dict[str, Any]:
    stats_obj = pstats.Stats(profiler)
    python_self = 0.0
    native_self = 0.0
    other_self = 0.0
    top: list[dict[str, Any]] = []
    for (filename, line, name), values in stats_obj.stats.items():
        _primitive, _calls, self_time, cumulative, _callers = values
        if filename == "~" or filename.startswith("~"):
            native_self += self_time
        elif _is_application_python(filename):
            python_self += self_time
        else:
            other_self += self_time
        top.append({
            "function": f"{_profile_name(filename)}:{line}({name})",
            "self_cpu_seconds": self_time,
            "cumulative_cpu_seconds": cumulative,
        })
    total = python_self + native_self + other_self
    return {
        "clock": "process CPU time",
        "python_application_self_cpu_seconds": python_self,
        "native_c_function_self_cpu_seconds": native_self,
        "other_profiled_self_cpu_seconds": other_self,
        "profiled_self_cpu_seconds": total,
        "python_application_cpu_share_percent": 100.0 * python_self / total if total else None,
        "native_c_function_cpu_share_percent": 100.0 * native_self / total if total else None,
        "top_functions": sorted(top, key=lambda entry: entry["self_cpu_seconds"], reverse=True)[:30],
        "warning": "Instrumented cProfile attribution; not raw performance timing and may not expose native internal frames.",
    }


class _GraphPhaseCounters:
    def __init__(self) -> None:
        self.values = {
            name: {"calls": 0, "wall_ns": 0, "process_cpu_ns": 0}
            for name in ("parse_python_source", "_extract_calls", "_extract_docstring", "_node_text")
        }

    def wrap(self, name: str, function: Callable[..., Any]) -> Callable[..., Any]:
        def measured(*args: Any, **kwargs: Any) -> Any:
            wall_start = time.perf_counter_ns()
            cpu_start = time.process_time_ns()
            try:
                return function(*args, **kwargs)
            finally:
                counters = self.values[name]
                counters["calls"] += 1
                counters["wall_ns"] += time.perf_counter_ns() - wall_start
                counters["process_cpu_ns"] += time.process_time_ns() - cpu_start

        measured.__name__ = getattr(function, "__name__", name)
        return measured


def _install_graph_phase_probes(counters: _GraphPhaseCounters) -> None:
    """Wrap Python graph helpers in profiling workers only; production files stay untouched."""
    import cli_agent.code_graph as code_graph

    for name in ("parse_python_source", "_extract_calls", "_extract_docstring"):
        original = getattr(code_graph.CodeGraphIndexer, name)
        setattr(code_graph.CodeGraphIndexer, name, counters.wrap(name, original))
    code_graph._node_text = counters.wrap("_node_text", code_graph._node_text)


def collect_metadata(repetitions: int, warmups: int, sampling_mode: str = "full") -> dict[str, Any]:
    status = _run_readonly(["git", "status", "--short", "--branch"])
    return {
        "captured_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "git": {
            "commit": _run_readonly(["git", "rev-parse", "HEAD"]),
            "branch": _run_readonly(["git", "branch", "--show-current"]),
            "status_short": status.splitlines() if status else None,
            "full_tracked_diff": _full_tracked_diff_fingerprint(),
            "relevant_diff": _diff_fingerprint(),
            "branch_updated_by_harness": False,
        },
        "hardware": {
            "os": platform.platform(),
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "processor": _cpu_model(),
            "logical_cpu_count": os.cpu_count(),
            "cpu_affinity_count": (
                len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
            ),
            "total_memory_bytes": _total_memory_bytes(),
        },
        "python": {
            "benchmark_executable": _display_path(sys.executable),
            "benchmark_version": sys.version,
            "implementation": platform.python_implementation(),
            "available_interpreters": _python_versions(),
        },
        "dependencies": {
            "installed_distributions": sorted(
                {dist.metadata.get("Name", "unknown"): dist.version for dist in importlib.metadata.distributions()}.items()
            ),
            "pyproject_sha256": (
                _sha256((REPO_ROOT / "pyproject.toml").read_bytes())
                if (REPO_ROOT / "pyproject.toml").is_file()
                else None
            ),
            "uv_lock_sha256": (
                _sha256((REPO_ROOT / "uv.lock").read_bytes())
                if (REPO_ROOT / "uv.lock").is_file()
                else None
            ),
        },
        "effective_benchmark_configuration": {
            "source_root": "src/cli_agent",
            "repetitions": repetitions,
            "warmups": warmups,
            "sampling_mode": sampling_mode,
            "storage": "explicit temporary SQLite database path; application default singleton/config is bypassed",
            "search_embeddings": "FastLocalEmbeddingProvider (deterministic local Python implementation)",
            "remote_calls": "disabled; no model, Turso Cloud, or remote service calls",
            "file_io_cache_policy": "warm OS page cache; per-file read timing runs after corpus preload; no privileged cache flush",
            "timing_cases": [
                "main-import", "graph-stages", "graph-index", "graph-noop", "graph-update",
                "graph-persistence", "search-index", "search-query",
            ],
            "profiling_cases": [
                "graph-phase-profile", "graph-profile", "graph-persistence-profile", "search-index-profile",
                "search-profile", "profile-graph", "allocations",
            ],
            "environment_values_recorded": False,
        },
    }


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise ValueError("cannot calculate percentile for an empty sample")
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def summarize(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"n": 0, "median": None, "p95": None, "min": None, "max": None,
                "stdev": None, "mad": None, "iqr": None}
    median = statistics.median(values)
    deviations = [abs(value - median) for value in values]
    q1 = _percentile(values, 0.25)
    q3 = _percentile(values, 0.75)
    return {
        "n": len(values),
        "median": median,
        "p95": _percentile(values, 0.95),
        "min": min(values),
        "max": max(values),
        "stdev": statistics.stdev(values) if len(values) > 1 else 0.0,
        "mad": statistics.median(deviations),
        "iqr": q3 - q1,
    }


def _rss_peak_bytes() -> int | None:
    try:
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (AttributeError, OSError, ValueError):
        return None
    # macOS reports bytes; Linux and the supported BSDs generally report KiB.
    return int(value if sys.platform == "darwin" else value * 1024)


def _measure(fn: Callable[[], Any]) -> tuple[Any, int, int]:
    wall_start = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    result = fn()
    cpu_ns = time.process_time_ns() - cpu_start
    wall_ns = time.perf_counter_ns() - wall_start
    return result, wall_ns, cpu_ns


class _ReplayParser:
    def __init__(self, tree: Any) -> None:
        self.tree = tree

    def parse(self, _source: bytes) -> Any:
        return self.tree


class _Counters:
    def __init__(self) -> None:
        self.active = False
        self.execute_calls = 0
        self.executemany_calls = 0
        self.connection_opens = 0
        self.sql_statements = 0
        self.commit_calls = 0
        self.transaction_commits = 0
        self.sql_wall_ns = 0
        self.commit_wall_ns = 0

    def reset(self) -> None:
        self.execute_calls = 0
        self.executemany_calls = 0
        self.connection_opens = 0
        self.sql_statements = 0
        self.commit_calls = 0
        self.transaction_commits = 0
        self.sql_wall_ns = 0
        self.commit_wall_ns = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "execute_calls": self.execute_calls,
            "executemany_calls": self.executemany_calls,
            "connection_opens": self.connection_opens,
            "sqlite_trace_statements": self.sql_statements,
            "commit_method_calls": self.commit_calls,
            "transaction_commits": self.transaction_commits,
            "sql_wrapper_wall_ns": self.sql_wall_ns,
            "commit_wrapper_wall_ns": self.commit_wall_ns,
        }


def _install_db_counters(counters: _Counters) -> None:
    """Instrument only profile/counter runs, never raw timing runs."""
    import sqlite3

    from cli_agent.storage.base import StorageConnection, StorageCursor

    connect_original = sqlite3.connect
    execute_original = StorageCursor.execute
    executemany_original = StorageCursor.executemany
    commit_original = StorageConnection.commit

    def counted_connect(*args: Any, **kwargs: Any) -> Any:
        connection = connect_original(*args, **kwargs)
        connection.set_trace_callback(
            lambda _sql: setattr(counters, "sql_statements", counters.sql_statements + 1)
            if counters.active
            else None
        )
        if counters.active:
            counters.connection_opens += 1
        return connection

    def counted_execute(self: Any, sql: str, parameters: Any = ()) -> Any:
        if not counters.active:
            return execute_original(self, sql, parameters)
        counters.execute_calls += 1
        start = time.perf_counter_ns()
        try:
            return execute_original(self, sql, parameters)
        finally:
            counters.sql_wall_ns += time.perf_counter_ns() - start

    def counted_executemany(self: Any, sql: str, parameters: Any) -> Any:
        if not counters.active:
            return executemany_original(self, sql, parameters)
        counters.executemany_calls += 1
        start = time.perf_counter_ns()
        try:
            return executemany_original(self, sql, parameters)
        finally:
            counters.sql_wall_ns += time.perf_counter_ns() - start

    def counted_commit(self: Any) -> None:
        if not counters.active:
            return commit_original(self)
        counters.commit_calls += 1
        connection = getattr(self, "_connection", None)
        if bool(getattr(connection, "in_transaction", False)):
            counters.transaction_commits += 1
        start = time.perf_counter_ns()
        try:
            commit_original(self)
        finally:
            counters.commit_wall_ns += time.perf_counter_ns() - start

    sqlite3.connect = counted_connect  # type: ignore[assignment]
    StorageCursor.execute = counted_execute  # type: ignore[method-assign]
    StorageCursor.executemany = counted_executemany  # type: ignore[method-assign]
    StorageConnection.commit = counted_commit  # type: ignore[method-assign]


def _db_counts(db_path: Path, tables: tuple[str, ...]) -> dict[str, int]:
    import sqlite3

    if not db_path.exists():
        return {name: 0 for name in tables}
    with sqlite3.connect(db_path) as connection:
        return {
            name: int(connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
            for name in tables
        }


def _sqlite_effective_configuration(db_path: Path) -> dict[str, Any]:
    import sqlite3

    if not db_path.exists():
        return {"backend": "SQLite", "database_created": False}
    pragmas = ("journal_mode", "synchronous", "cache_size", "page_size", "temp_store", "foreign_keys", "mmap_size")
    with sqlite3.connect(db_path) as connection:
        return {
            "backend": "SQLite",
            **{
                pragma: connection.execute(f"PRAGMA {pragma}").fetchone()[0]
                for pragma in pragmas
            },
        }


def _verify_persisted_graph_file(indexer: Any, db_path: Path, file_path: Path,
                                project_key: str = "phase0") -> dict[str, Any]:
    import sqlite3

    path = file_path.resolve()
    text = path.read_text(encoding="utf-8", errors="replace")
    expected = _canonical_parse_result(indexer.parse_python_source(text, str(path), project_key))
    actual: list[dict[str, Any]] = []
    with sqlite3.connect(db_path) as connection:
        rows = connection.execute(
            "SELECT id, symbol_name, symbol_type, signature, docstring, start_line, end_line "
            "FROM code_symbols WHERE project_key = ? AND file_path = ? ORDER BY id",
            (project_key, os.path.normpath(str(path))),
        ).fetchall()
        for row in rows:
            symbol_id = row[0]
            edges = connection.execute(
                "SELECT target_symbol_name, relationship_type FROM symbol_edges "
                "WHERE source_symbol_id = ? ORDER BY rowid",
                (symbol_id,),
            ).fetchall()
            actual.append(
                {
                    "symbol_name": row[1],
                    "symbol_type": row[2],
                    "start_line": row[5],
                    "end_line": row[6],
                    "signature": row[3] or "",
                    "docstring": row[4] or "",
                    "file_path": str(path),
                    "project_key": project_key,
                    "edges": [
                        {"target_symbol_name": edge[0], "relationship_type": edge[1]}
                        for edge in edges
                    ],
                }
            )
    return {
        "persisted_symbols_and_edges_match_parser": actual == expected,
        "expected_symbol_count": len(expected),
        "persisted_symbol_count": len(actual),
        "expected_edge_count": sum(len(item["edges"]) for item in expected),
        "persisted_edge_count": sum(len(item["edges"]) for item in actual),
    }


def _canonical_parse_result(items: list[Any]) -> list[dict[str, Any]]:
    canonical: list[dict[str, Any]] = []
    for symbol, edges in items:
        canonical.append(
            {
                "symbol_name": symbol.symbol_name,
                "symbol_type": symbol.symbol_type,
                "start_line": symbol.start_line,
                "end_line": symbol.end_line,
                "signature": symbol.signature,
                "docstring": symbol.docstring,
                "file_path": symbol.file_path,
                "project_key": symbol.project_key,
                "edges": [
                    {
                        "target_symbol_name": edge.target_symbol_name,
                        "relationship_type": edge.relationship_type,
                    }
                    for edge in edges
                ],
            }
        )
    return canonical


def _source_records(root: Path) -> list[tuple[Path, str, int]]:
    records: list[tuple[Path, str, int]] = []
    for path in sorted(root.rglob("*.py")):
        if any(part in EXCLUDED_PARTS for part in path.parts):
            continue
        raw_size = path.stat().st_size
        records.append((path, path.read_text(encoding="utf-8", errors="replace"), raw_size))
    return records


def _worker_graph_stages(root: Path, db_path: Path) -> dict[str, Any]:
    from tree_sitter import Parser

    import tree_sitter_python as tspython
    from cli_agent.code_graph import CodeGraphIndexer, CodeGraphStore, PY_LANGUAGE

    records = _source_records(root)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    indexer = CodeGraphIndexer(store=CodeGraphStore(db_path=db_path))
    direct_parser = Parser(PY_LANGUAGE)
    totals: Counter[str] = Counter()
    symbol_count = 0
    edge_count = 0
    output_equal = True
    parse_failures = 0
    parse_direct_cpu: list[int] = []
    parse_direct_wall: list[int] = []
    file_read_cpu: list[int] = []
    file_read_wall: list[int] = []
    encode_cpu: list[int] = []
    encode_wall_samples: list[int] = []
    full_cpu: list[int] = []
    full_wall_samples: list[int] = []
    replay_cpu: list[int] = []
    replay_wall_samples: list[int] = []

    for path, text, raw_size in records:
        totals["raw_bytes"] += raw_size
        _read_text, read_wall_ns, read_process = _measure(
            lambda: path.read_text(encoding="utf-8", errors="replace")
        )
        file_read_cpu.append(read_process)
        file_read_wall.append(read_wall_ns)
        totals["file_read_wall_ns"] += read_wall_ns
        totals["file_read_cpu_ns"] += read_process
        _, encode_wall, encode_process = _measure(lambda: text.encode("utf-8"))
        data = text.encode("utf-8")
        encode_cpu.append(encode_process)
        encode_wall_samples.append(encode_wall)
        totals["encode_cpu_ns"] += encode_process
        totals["utf8_input_bytes"] += len(data)
        totals["encode_wall_ns"] += encode_wall

        try:
            tree, parse_wall, parse_process = _measure(lambda: direct_parser.parse(data))
        except Exception:
            parse_failures += 1
            continue
        parse_direct_cpu.append(parse_process)
        parse_direct_wall.append(parse_wall)
        totals["tree_sitter_parse_wall_ns"] += parse_wall
        totals["tree_sitter_parse_cpu_ns"] += parse_process

        result, full_wall_ns, full_process = _measure(
            lambda: indexer.parse_python_source(text, str(path), "phase0")
        )
        full_cpu.append(full_process)
        full_wall_samples.append(full_wall_ns)
        totals["parse_python_source_wall_ns"] += full_wall_ns
        totals["parse_python_source_cpu_ns"] += full_process

        original_parser = indexer.parser
        indexer.parser = _ReplayParser(tree)  # type: ignore[assignment]
        try:
            replay, replay_wall_ns, replay_process = _measure(
                lambda: indexer.parse_python_source(text, str(path), "phase0")
            )
        finally:
            indexer.parser = original_parser
        replay_cpu.append(replay_process)
        replay_wall_samples.append(replay_wall_ns)
        totals["replay_extraction_including_encode_wall_ns"] += replay_wall_ns
        totals["replay_extraction_including_encode_cpu_ns"] += replay_process
        output_equal = output_equal and _canonical_parse_result(result) == _canonical_parse_result(replay)
        symbol_count += len(result)
        edge_count += sum(len(edges) for _symbol, edges in result)

    def stats(items: list[int]) -> dict[str, float | int | None]:
        return summarize([float(value) for value in items])

    return {
        "workload": {
            "root": _display_path(root),
            "file_count": len(records),
            "raw_bytes": totals["raw_bytes"],
            "utf8_input_bytes": totals["utf8_input_bytes"],
            "symbols": symbol_count,
            "edges": edge_count,
        },
        "phases": {
            "warm_file_read_wall_ns_sum": totals["file_read_wall_ns"],
            "warm_file_read_cpu_ns_sum": totals["file_read_cpu_ns"],
            "utf8_encode_cpu_ns_sum": totals["encode_cpu_ns"],
            "utf8_encode_wall_ns_sum": totals["encode_wall_ns"],
            "tree_sitter_parse_wall_ns_sum": totals["tree_sitter_parse_wall_ns"],
            "tree_sitter_parse_cpu_ns_sum": totals["tree_sitter_parse_cpu_ns"],
            "parse_python_source_wall_ns_sum": totals["parse_python_source_wall_ns"],
            "parse_python_source_cpu_ns_sum": totals["parse_python_source_cpu_ns"],
            "replay_extraction_including_encode_wall_ns_sum": totals[
                "replay_extraction_including_encode_wall_ns"
            ],
            "replay_extraction_including_encode_cpu_ns_sum": totals[
                "replay_extraction_including_encode_cpu_ns"
            ],
            "per_file_tree_sitter_parse_cpu_ns": stats(parse_direct_cpu),
            "per_file_tree_sitter_parse_wall_ns": stats(parse_direct_wall),
            "per_file_warm_read_cpu_ns": stats(file_read_cpu),
            "per_file_warm_read_wall_ns": stats(file_read_wall),
            "per_file_utf8_encode_cpu_ns": stats(encode_cpu),
            "per_file_utf8_encode_wall_ns": stats(encode_wall_samples),
            "per_file_parse_python_source_cpu_ns": stats(full_cpu),
            "per_file_parse_python_source_wall_ns": stats(full_wall_samples),
            "per_file_replay_extraction_cpu_ns": stats(replay_cpu),
            "per_file_replay_extraction_wall_ns": stats(replay_wall_samples),
        },
        "correctness": {
            "replay_output_matches_full_parser": output_equal,
            "parse_failures": parse_failures,
        },
        "db_counts": _db_counts(db_path, ("code_symbols", "symbol_edges", "file_metadata")),
        "rss_peak_bytes": _rss_peak_bytes(),
    }


def _worker_graph_phase_profile(root: Path, db_path: Path) -> dict[str, Any]:
    from cli_agent.code_graph import CodeGraphIndexer, CodeGraphStore

    records = _source_records(root)
    indexer = CodeGraphIndexer(store=CodeGraphStore(db_path=db_path))
    phase_counters = _GraphPhaseCounters()
    _install_graph_phase_probes(phase_counters)
    symbols = 0
    edges = 0
    wall_start = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    for path, text, _raw_size in records:
        parsed = indexer.parse_python_source(text, str(path), "phase0")
        symbols += len(parsed)
        edges += sum(len(items) for _symbol, items in parsed)
    wall_ns = time.perf_counter_ns() - wall_start
    process_cpu_ns = time.process_time_ns() - cpu_start
    return {
        "workload": {
            "file_count": len(records),
            "raw_bytes": sum(raw_size for _path, _text, raw_size in records),
            "symbols": symbols,
            "edges": edges,
        },
        "timing": {"wall_ns": wall_ns, "process_cpu_ns": process_cpu_ns},
        "graph_phase_probes": phase_counters.values,
        "rss_peak_bytes": _rss_peak_bytes(),
    }


def _worker_graph_index(root: Path, db_path: Path, *, noop: bool, update_file: Path | None,
                        instrument: bool) -> dict[str, Any]:
    from cli_agent.code_graph import CodeGraphIndexer, CodeGraphStore

    counters = _Counters()
    if instrument:
        _install_db_counters(counters)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = CodeGraphStore(db_path=db_path)
    indexer = CodeGraphIndexer(store=store)
    project_key = "phase0"
    source_paths = _source_files(root)

    if noop:
        indexer.index_directory(root, project_key=project_key)
    if update_file is not None:
        update_file.parent.mkdir(parents=True, exist_ok=True)
        update_file.write_bytes(update_file.read_bytes() if update_file.exists() else b"\n")
        indexer.index_file(update_file, project_key=project_key)
        update_file.write_text(
            update_file.read_text(encoding="utf-8", errors="replace") + "\n# phase0 isolated update\n",
            encoding="utf-8",
        )

    counters.reset()
    counters.active = instrument
    if noop:
        operation = lambda: indexer.index_directory(root, project_key=project_key)
    elif update_file is not None:
        operation = lambda: indexer.index_file(update_file, project_key=project_key)
    else:
        operation = lambda: indexer.index_directory(root, project_key=project_key)

    profiler = cProfile.Profile(timer=time.process_time) if instrument else None
    if profiler:
        profiler.enable()
    indexed, wall_ns, cpu_ns = _measure(operation)
    if profiler:
        profiler.disable()
    counters.active = False

    verification_path = update_file if update_file is not None else next(iter(source_paths), None)
    persisted_correctness = (
        _verify_persisted_graph_file(indexer, db_path, verification_path, project_key)
        if verification_path is not None
        else {"persisted_symbols_and_edges_match_parser": False}
    )

    profile_summary = _profile_summary(profiler) if profiler else None

    db_tables = ("code_symbols", "symbol_edges", "file_metadata")
    return {
        "workload": {
            "root": _display_path(root),
            "file_count": len(source_paths),
            "raw_bytes": sum(path.stat().st_size for path in source_paths),
            "indexed_files_returned": indexed,
            "noop_scan": noop,
            "update_file": update_file.name if update_file is not None else None,
        },
        "timing": {"wall_ns": wall_ns, "process_cpu_ns": cpu_ns},
        "db_counts": _db_counts(db_path, db_tables),
        "db_instrumentation": counters.as_dict() if instrument else None,
        "correctness": persisted_correctness,
        "profile": profile_summary,
        "rss_peak_bytes": _rss_peak_bytes(),
    }


def _worker_graph_persistence(input_file: Path, db_path: Path, *, instrument: bool) -> dict[str, Any]:
    from cli_agent.code_graph import CodeGraphIndexer, CodeGraphStore

    counters = _Counters()
    if instrument:
        _install_db_counters(counters)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = CodeGraphStore(db_path=db_path)
    indexer = CodeGraphIndexer(store=store)
    text = input_file.read_text(encoding="utf-8", errors="replace")
    records = indexer.parse_python_source(text, str(input_file), "phase0")
    store.save_file_symbols("phase0", str(input_file), records, mtime=input_file.stat().st_mtime)
    counters.reset()
    counters.active = instrument
    profiler = cProfile.Profile(timer=time.process_time) if instrument else None
    if profiler:
        profiler.enable()
    _result, wall_ns, cpu_ns = _measure(
        lambda: store.save_file_symbols("phase0", str(input_file), records, mtime=input_file.stat().st_mtime)
    )
    if profiler:
        profiler.disable()
    counters.active = False
    persisted_correctness = _verify_persisted_graph_file(indexer, db_path, input_file, "phase0")
    profile_summary = _profile_summary(profiler) if profiler else None
    return {
        "workload": {
            "file_count": 1,
            "raw_bytes": input_file.stat().st_size,
            "symbols": len(records),
            "edges": sum(len(edges) for _symbol, edges in records),
        },
        "timing": {"wall_ns": wall_ns, "process_cpu_ns": cpu_ns},
        "db_counts": _db_counts(db_path, ("code_symbols", "symbol_edges", "file_metadata")),
        "db_instrumentation": counters.as_dict() if instrument else None,
        "correctness": persisted_correctness,
        "profile": profile_summary,
        "rss_peak_bytes": _rss_peak_bytes(),
    }


def _worker_search(root: Path, db_path: Path, *, query: bool, instrument: bool = False) -> dict[str, Any]:
    from cli_agent.search import FastLocalEmbeddingProvider, HybridSearchEngine

    counters = _Counters()
    if instrument:
        _install_db_counters(counters)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = HybridSearchEngine(db_path=db_path, embedding_provider=FastLocalEmbeddingProvider())
    loop = asyncio.new_event_loop()
    try:
        chunks = 0
        if query:
            chunks = loop.run_until_complete(engine.index_directory(root, "phase0"))
        counters.reset()
        counters.active = instrument
        result_count = 0
        result_hash: str | None = None
        repeated_query_matches = True
        profiler = cProfile.Profile(timer=time.process_time) if instrument else None
        if profiler:
            profiler.enable()
        if query:
            results, wall_ns, cpu_ns = _measure(
                lambda: loop.run_until_complete(
                    engine.search("CodeGraphIndexer parse source symbols", project_key="phase0", limit=5)
                )
            )
            if profiler:
                profiler.disable()
            result_count = len(results)
            result_hash = _sha256(
                json.dumps(results, sort_keys=True, separators=(",", ":")).encode("utf-8")
            )
            repeated = loop.run_until_complete(
                engine.search("CodeGraphIndexer parse source symbols", project_key="phase0", limit=5)
            )
            repeated_hash = _sha256(
                json.dumps(repeated, sort_keys=True, separators=(",", ":")).encode("utf-8")
            )
            repeated_query_matches = result_hash == repeated_hash
            timing = {"wall_ns": wall_ns, "process_cpu_ns": cpu_ns}
        else:
            _chunks, wall_ns, cpu_ns = _measure(
                lambda: loop.run_until_complete(engine.index_directory(root, "phase0"))
            )
            chunks = _chunks
            timing = {"wall_ns": wall_ns, "process_cpu_ns": cpu_ns}
        if profiler:
            profiler.disable()
        counters.active = False
        counts = _db_counts(db_path, ("code_chunks", "code_chunks_fts"))
        profile_summary = _profile_summary(profiler) if profiler else None
        return {
            "workload": {
                "root": _display_path(root),
                "file_count": len(_source_files(root)),
                "raw_bytes": sum(path.stat().st_size for path in _source_files(root)),
                "indexed_chunks": chunks,
                "query_results": result_count,
                "search_calls_in_worker": 2 if query else 0,
                "query_result_sha256": result_hash,
                "query_case": query,
            "repeated_query_matches": repeated_query_matches,
                "embedding_provider": "FastLocalEmbeddingProvider",
            },
            "timing": timing,
            "db_counts": counts,
            "db_instrumentation": counters.as_dict() if instrument else None,
            "profile": profile_summary,
            "correctness": {
                "search_result_repeat_matches": repeated_query_matches,
                "indexed_chunks_match_table_count": counts["code_chunks"] == chunks,
                "fts_rows_match_chunk_count": counts["code_chunks_fts"] == chunks,
            },
            "rss_peak_bytes": _rss_peak_bytes(),
        }
    finally:
        loop.close()


def _worker_profile_or_alloc(root: Path, db_path: Path, *, allocations: bool) -> dict[str, Any]:
    from cli_agent.code_graph import CodeGraphIndexer, CodeGraphStore

    records = _source_records(root)
    indexer = CodeGraphIndexer(store=CodeGraphStore(db_path=db_path))
    if allocations:
        wall_start = time.perf_counter_ns()
        cpu_start = time.process_time_ns()
        tracemalloc.start()
        before_current, _before_peak = tracemalloc.get_traced_memory()
        baseline = tracemalloc.take_snapshot()
        symbols = 0
        edges = 0
        for path, text, _raw_size in records:
            results = indexer.parse_python_source(text, str(path), "phase0")
            symbols += len(results)
            edges += sum(len(items) for _sym, items in results)
        current, peak = tracemalloc.get_traced_memory()
        snapshot = tracemalloc.take_snapshot()
        top = [
            {
                "traceback": [
                    {"path": _profile_name(frame.filename), "line": frame.lineno}
                    for frame in stat.traceback
                ],
                "size_bytes": stat.size_diff,
                "blocks": stat.count_diff,
            }
            for stat in snapshot.compare_to(baseline, "lineno")[:15]
        ]
        tracemalloc.stop()
        return {
            "workload": {"file_count": len(records), "symbols": symbols, "edges": edges},
            "timing": {"wall_ns": time.perf_counter_ns() - wall_start,
                       "process_cpu_ns": time.process_time_ns() - cpu_start},
            "allocation_instrumentation": {
                "python_traced_current_bytes_delta": current - before_current,
                "python_traced_peak_bytes": peak,
                "top_net_live_allocations": top,
                "warning": "tracemalloc reports traced Python allocations, not total allocation events or native memory.",
            },
            "rss_peak_bytes": _rss_peak_bytes(),
        }

    wall_start = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    profiler = cProfile.Profile(timer=time.process_time)
    profiler.enable()
    symbols = 0
    edges = 0
    for path, text, _raw_size in records:
        results = indexer.parse_python_source(text, str(path), "phase0")
        symbols += len(results)
        edges += sum(len(items) for _sym, items in results)
    profiler.disable()
    wall_ns = time.perf_counter_ns() - wall_start
    cpu_ns = time.process_time_ns() - cpu_start
    stats_obj = pstats.Stats(profiler)
    python_app = 0.0
    native_self = 0.0
    other = 0.0
    top: list[dict[str, Any]] = []
    for (filename, line, name), values in stats_obj.stats.items():
        _primitive, _calls, self_time, cumulative, _callers = values
        normalized = filename.replace("\\", "/")
        if filename == "~" or filename.startswith("~"):
            native_self += self_time
        elif _is_application_python(filename):
            python_app += self_time
        else:
            other += self_time
        top.append({"function": f"{_profile_name(filename)}:{line}({name})", "self_cpu_seconds": self_time,
                    "cumulative_cpu_seconds": cumulative})
    total = python_app + native_self + other
    return {
        "workload": {"file_count": len(records), "symbols": symbols, "edges": edges},
        "timing": {"wall_ns": wall_ns, "process_cpu_ns": cpu_ns},
        "profile": {
            "clock": "process CPU time",
            "python_application_self_cpu_seconds": python_app,
            "native_c_function_self_cpu_seconds": native_self,
            "other_profiled_self_cpu_seconds": other,
            "profiled_self_cpu_seconds": total,
            "python_application_cpu_share_percent": 100 * python_app / total if total else None,
            "native_c_function_cpu_share_percent": 100 * native_self / total if total else None,
            "top_functions": sorted(top, key=lambda x: x["self_cpu_seconds"], reverse=True)[:30],
            "warning": "Instrumented cProfile attribution; not raw timing and native internals may be opaque.",
        },
        "rss_peak_bytes": _rss_peak_bytes(),
    }


def _worker(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.root).resolve()
    db_path = Path(args.db).resolve()
    if args.case == "graph-stages":
        result = _worker_graph_stages(root, db_path)
    elif args.case == "graph-index":
        result = _worker_graph_index(root, db_path, noop=False, update_file=None, instrument=False)
    elif args.case == "graph-phase-profile":
        result = _worker_graph_phase_profile(root, db_path)
    elif args.case == "graph-profile":
        result = _worker_graph_index(root, db_path, noop=False, update_file=None, instrument=True)
    elif args.case == "graph-noop":
        result = _worker_graph_index(root, db_path, noop=True, update_file=None, instrument=False)
    elif args.case == "graph-update":
        source = Path(args.update_file).resolve()
        result = _worker_graph_index(root, db_path, noop=False, update_file=source, instrument=False)
    elif args.case == "graph-persistence":
        result = _worker_graph_persistence(Path(args.update_file).resolve(), db_path, instrument=False)
    elif args.case == "graph-persistence-profile":
        result = _worker_graph_persistence(Path(args.update_file).resolve(), db_path, instrument=True)
    elif args.case == "search-index":
        result = _worker_search(root, db_path, query=False)
    elif args.case == "search-index-profile":
        result = _worker_search(root, db_path, query=False, instrument=True)
    elif args.case == "search-query":
        result = _worker_search(root, db_path, query=True)
    elif args.case == "search-profile":
        result = _worker_search(root, db_path, query=True, instrument=True)
    elif args.case == "allocations":
        result = _worker_profile_or_alloc(root, db_path, allocations=True)
    elif args.case == "profile-graph":
        result = _worker_profile_or_alloc(root, db_path, allocations=False)
    else:
        raise ValueError(f"unknown worker case: {args.case}")
    result["sqlite_effective_configuration"] = _sqlite_effective_configuration(db_path)
    return result


def _minimal_worker_env(home: Path) -> dict[str, str]:
    env: dict[str, str] = {
        "HOME": str(home),
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
    }
    for key in ("PATH", "LANG", "LC_ALL", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        value = os.environ.get(key)
        if value:
            env[key] = value
    return env


def _worker_command(case: str, root: Path, db_path: Path, extra: list[str] | None = None) -> list[str]:
    return [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "--case",
        case,
        "--root",
        str(root),
        "--db",
        str(db_path),
        *(extra or []),
    ]


def _run_worker_once(case: str, root: Path, *, extra: list[str] | None = None,
                     update_source: Path | None = None) -> dict[str, Any]:
    temp_path: Path | None = None
    payload: dict[str, Any] | None = None
    with tempfile.TemporaryDirectory(prefix="cli-agent-phase0-") as temp:
        temp_path = Path(temp)
        home = temp_path / "home"
        home.mkdir()
        db_path = temp_path / "audit.sqlite"
        if update_source is not None:
            update_target = temp_path / "input" / update_source.name
            update_target.parent.mkdir(parents=True)
            shutil.copyfile(update_source, update_target)
            extra = ["--update-file", str(update_target)]
        command = _worker_command(case, root, db_path, extra)
        result = subprocess.run(
            command,
            cwd=REPO_ROOT,
            env=_minimal_worker_env(home),
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=300,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"worker {case} failed with {result.returncode}: {result.stderr[-4000:]}"
            )
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        if not lines:
            raise RuntimeError(f"worker {case} returned no JSON output: {result.stderr[-1000:]}" )
        payload = json.loads(lines[-1])
        payload["isolation"] = {
            "database_path_inside_temp_root": db_path.is_relative_to(temp_path),
            "database_created": db_path.is_file(),
        }
    if payload is None or temp_path is None:
        raise RuntimeError(f"worker {case} produced no payload")
    payload["isolation"]["temporary_root_removed_after_worker"] = not temp_path.exists()
    return payload


def _run_import_sample() -> dict[str, Any]:
    source = (
        "import json,resource,sys,time;sys.path.insert(0,sys.argv[1]);"
        "t=time.perf_counter_ns();c=time.process_time_ns();import cli_agent.main;"
        "wall=time.perf_counter_ns()-t;cpu=time.process_time_ns()-c;"
        "rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss;"
        "rss_bytes=int(rss if sys.platform=='darwin' else rss*1024);"
        "print(json.dumps({'module_import_wall_ns':wall,'module_import_process_cpu_ns':cpu,'rss_peak_bytes':rss_bytes}))"
    )
    with tempfile.TemporaryDirectory(prefix="cli-agent-phase0-import-") as temp:
        home = Path(temp) / "home"
        home.mkdir()
        start = time.perf_counter_ns()
        result = subprocess.run(
            [sys.executable, "-c", source, str(REPO_ROOT / "src")],
            cwd=REPO_ROOT,
            env=_minimal_worker_env(home),
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=120,
        )
        process_wall_ns = time.perf_counter_ns() - start
        if result.returncode != 0:
            raise RuntimeError(f"main import failed: {result.stderr[-4000:]}" )
        return {
            **json.loads(result.stdout.splitlines()[-1]),
            "process_launch_plus_import_wall_ns": process_wall_ns,
        }


def _run_case(case: str, root: Path, *, extra: list[str] | None = None,
              update_source: Path | None = None) -> dict[str, Any]:
    if case == "main-import":
        return _run_import_sample()
    return _run_worker_once(case, root, extra=extra, update_source=update_source)


def _benchmark_case(case: str, root: Path, repetitions: int, warmups: int,
                    *, extra: list[str] | None = None,
                    update_source: Path | None = None) -> dict[str, Any]:
    for _ in range(warmups):
        _run_case(case, root, extra=extra, update_source=update_source)
    samples: list[dict[str, Any]] = []
    for _ in range(repetitions):
        samples.append(_run_case(case, root, extra=extra, update_source=update_source))

    timing_key = "timing"
    if case == "main-import":
        wall = [float(item["process_launch_plus_import_wall_ns"]) for item in samples]
        module = [float(item["module_import_wall_ns"]) for item in samples]
        return {
            "case": case,
            "instrumented": False,
            "repetitions": repetitions,
            "warmups": warmups,
            "process_launch_plus_import_wall_ns": summarize(wall),
            "module_import_wall_ns": summarize(module),
            "process_cpu_ns": summarize([float(item["module_import_process_cpu_ns"]) for item in samples]),
            "rss_peak_bytes": summarize([float(item["rss_peak_bytes"]) for item in samples]),
            "raw_samples": samples,
        }

    if case == "graph-stages":
        phase_keys = (
            "warm_file_read_wall_ns_sum",
            "utf8_encode_wall_ns_sum",
            "tree_sitter_parse_wall_ns_sum",
            "parse_python_source_wall_ns_sum",
            "replay_extraction_including_encode_wall_ns_sum",
        )
        phase_summaries = {
            key: summarize([float(item["phases"][key]) for item in samples])
            for key in phase_keys
        }
        cpu_phase_keys = (
            "warm_file_read_cpu_ns_sum",
            "utf8_encode_cpu_ns_sum",
            "tree_sitter_parse_cpu_ns_sum",
            "parse_python_source_cpu_ns_sum",
            "replay_extraction_including_encode_cpu_ns_sum",
        )
        cpu_phase_summaries = {
            key: summarize([float(item["phases"][key]) for item in samples])
            for key in cpu_phase_keys
        }
        return {
            "case": case,
            "instrumented": False,
            "repetitions": repetitions,
            "warmups": warmups,
            "phase_wall_ns": phase_summaries,
            "phase_process_cpu_ns": cpu_phase_summaries,
            "post_parse_python_work_estimate_wall_ns": summarize([
                float(item["phases"]["replay_extraction_including_encode_wall_ns_sum"])
                - float(item["phases"]["utf8_encode_wall_ns_sum"])
                for item in samples
            ]),
            "post_parse_python_work_estimate_process_cpu_ns": summarize([
                float(item["phases"]["replay_extraction_including_encode_cpu_ns_sum"])
                - float(item["phases"]["utf8_encode_cpu_ns_sum"])
                for item in samples
            ]),
            "rss_peak_bytes": summarize([
                float(item["rss_peak_bytes"]) for item in samples
                if item.get("rss_peak_bytes") is not None
            ]),
            "sample_metadata": samples[0] if samples else None,
            "raw_samples": samples,
        }
    wall = [float(item[timing_key]["wall_ns"]) for item in samples if timing_key in item]
    cpu = [float(item[timing_key]["process_cpu_ns"]) for item in samples if timing_key in item]
    rss = [float(item["rss_peak_bytes"]) for item in samples if item.get("rss_peak_bytes") is not None]
    return {
        "case": case,
        "instrumented": case in {
        "graph-phase-profile", "graph-profile", "profile-graph", "allocations", "graph-persistence-profile",
            "search-profile", "search-index-profile",
        },
        "repetitions": repetitions,
        "warmups": warmups,
        "wall_ns": summarize(wall),
        "process_cpu_ns": summarize(cpu),
        "rss_peak_bytes": summarize(rss),
        "sample_metadata": samples[0] if samples else None,
        "raw_samples": samples,
    }


def _validate_results(results: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    corpus = results.get("corpus", {})
    if not corpus.get("sha256") or not corpus.get("file_count"):
        errors.append("corpus manifest missing or empty")
    correctness = results.get("correctness", {})
    for check, value in correctness.items():
        if isinstance(value, bool):
            if check == "production_source_modified" and value:
                errors.append("audit correctness check failed: production source was modified")
            elif check != "production_source_modified" and not value:
                errors.append(f"audit correctness check failed: {check}")
    required_cases = {
        "main-import", "graph-stages", "graph-index", "graph-phase-profile", "graph-noop", "graph-update",
        "graph-persistence", "search-index", "search-query", "graph-profile",
        "graph-persistence-profile", "search-index-profile", "search-profile",
        "profile-graph", "allocations",
    }
    present_cases = {item.get("case") for item in results.get("benchmarks", [])}
    if required_cases - present_cases:
        errors.append(f"missing benchmark cases: {sorted(required_cases - present_cases)}")
    for benchmark in results.get("benchmarks", []):
        if int(benchmark.get("repetitions", 0)) < 1:
            errors.append(f"{benchmark.get('case')}: invalid repetitions")
        if int(benchmark.get("warmups", 0)) < 0:
            errors.append(f"{benchmark.get('case')}: invalid warmups")
        for sample in benchmark.get("raw_samples", []):
            timing = sample.get("timing", {})
            for metric in ("wall_ns", "process_cpu_ns"):
                if metric not in timing and benchmark.get("case") not in {"main-import", "graph-stages"}:
                    errors.append(f"{benchmark.get('case')}: missing {metric}")
            if "rss_peak_bytes" not in sample and benchmark.get("case") != "main-import":
                errors.append(f"{benchmark.get('case')}: missing rss_peak_bytes")
            if benchmark.get("case") == "main-import" and not all(
                key in sample for key in ("module_import_wall_ns", "module_import_process_cpu_ns", "rss_peak_bytes")
            ):
                errors.append("main-import: missing wall, CPU, or RSS sample")
            if benchmark.get("case") in {
                "graph-profile", "graph-persistence-profile", "search-index-profile",
                "search-profile", "profile-graph",
            } and not sample.get("profile"):
                errors.append(f"{benchmark.get('case')}: missing instrumented CPU profile")
            if benchmark.get("case") == "graph-phase-profile" and not sample.get("graph_phase_probes"):
                errors.append("graph-phase-profile: missing method-boundary probes")
            if sample.get("correctness", {}).get("replay_output_matches_full_parser") is False:
                errors.append(f"{benchmark.get('case')}: replay output mismatch")
            if sample.get("correctness", {}).get("parse_failures", 0) > 0:
                errors.append(f"{benchmark.get('case')}: parse failures")
            for check, value in sample.get("correctness", {}).items():
                if isinstance(value, bool) and not value:
                    errors.append(f"{benchmark.get('case')}: correctness check failed: {check}")
            isolation = sample.get("isolation", {})
            for check, value in isolation.items():
                if value is False:
                    errors.append(f"{benchmark.get('case')}: isolation check failed: {check}")
    return errors


def _write_exclusive(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def _markdown_report(results: dict[str, Any]) -> str:
    metadata = results["metadata"]
    corpus = results["corpus"]
    benchmarks = {item["case"]: item for item in results["benchmarks"]}

    def fmt(value: Any) -> str:
        return "n/a" if value is None else f"{value:,.0f}"

    def sample(case: str) -> dict[str, Any]:
        return benchmarks.get(case, {}).get("sample_metadata") or {}

    lines = [
        "# Phase 0 Performance Audit",
        "",
        "## Scope and reproducibility",
        "",
        f"- Commit: {metadata['git']['commit']} on {metadata['git']['branch']}.",
        f"- Relevant tracked-diff SHA-256: {metadata['git']['relevant_diff'].get('sha256', 'unavailable')}.",
        f"- Relevant modified paths: {', '.join(metadata['git']['relevant_diff'].get('paths', [])) or 'none'}.",
        f"- Corpus: {corpus['root']}, {corpus['file_count']} Python files, {corpus['raw_bytes']} raw bytes.",
        f"- Canonical corpus SHA-256: {corpus['sha256']}.",
        f"- OS and hardware: {metadata['hardware']['os']}; {metadata['hardware']['processor']}; "
        f"{metadata['hardware']['logical_cpu_count']} logical CPUs; "
        f"{metadata['hardware']['total_memory_bytes']} bytes RAM.",
        f"- Benchmark Python: {metadata['python']['benchmark_version'].splitlines()[0]}.",
        f"- Timing repetitions/warmups: {metadata['effective_benchmark_configuration']['repetitions']}/"
        f"{metadata['effective_benchmark_configuration']['warmups']}.",
        f"- Storage: {metadata['effective_benchmark_configuration']['storage']}.",
        "- No remote API or cloud database was contacted; no application credentials were read.",
        "",
        "## Measurement results",
        "",
        "Times are nanoseconds; RSS is bytes. cProfile/tracemalloc/SQL instrumentation cases are explicitly labeled and are not performance timings.",
        "",
        "| Case | n | Wall med | p95 | MAD | IQR | CPU med | p95 | MAD | RSS med | p95 | MAD | Instrumented |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for benchmark in results["benchmarks"]:
        wall = benchmark.get("wall_ns") or benchmark.get("process_launch_plus_import_wall_ns", {})
        cpu = benchmark.get("process_cpu_ns", {})
        rss = benchmark.get("rss_peak_bytes", {})
        lines.append(
            f"| {benchmark['case']} | {benchmark['repetitions']} | {fmt(wall.get('median'))} | "
            f"{fmt(wall.get('p95'))} | {fmt(wall.get('mad'))} | {fmt(wall.get('iqr'))} | "
            f"{fmt(cpu.get('median'))} | {fmt(cpu.get('p95'))} | {fmt(cpu.get('mad'))} | "
            f"{fmt(rss.get('median'))} | {fmt(rss.get('p95'))} | {fmt(rss.get('mad'))} | "
            f"{benchmark['instrumented']} |"
        )

    main_import = benchmarks.get("main-import", {})
    module_import = main_import.get("module_import_wall_ns", {})
    lines.extend([
        "",
        f"The main-import process launch plus import wall median is {fmt(main_import.get('process_launch_plus_import_wall_ns', {}).get('median'))} ns; module import alone is {fmt(module_import.get('median'))} ns (p95 {fmt(module_import.get('p95'))} ns, MAD {fmt(module_import.get('mad'))} ns).",
    ])

    stage_benchmark = benchmarks.get("graph-stages", {})
    lines.extend([
        "",
        "## 1. Where time and memory are spent",
        "",
        "### Graph parser phase measurements",
        "",
        "The phases below use independent loops. Full parse_python_source includes native parsing; parser replay bypasses that parse using the already-built Tree-sitter tree. These rows are not additive.",
        "",
        "| Phase over full source corpus | Wall median | p95 | MAD | IQR | Process CPU median |",
        "|---|---:|---:|---:|---:|---:|",
    ])
    phase_names = {
        "warm_file_read_wall_ns_sum": "Filesystem read after preload (warm cache)",
        "utf8_encode_wall_ns_sum": "UTF-8 encoding",
        "tree_sitter_parse_wall_ns_sum": "Tree-sitter parse (native engine)",
        "parse_python_source_wall_ns_sum": "Full parse_python_source path",
        "replay_extraction_including_encode_wall_ns_sum": "Replay: Python work plus input encoding",
    }
    cpu_phase_keys = {
        "warm_file_read_wall_ns_sum": "warm_file_read_cpu_ns_sum",
        "utf8_encode_wall_ns_sum": "utf8_encode_cpu_ns_sum",
        "tree_sitter_parse_wall_ns_sum": "tree_sitter_parse_cpu_ns_sum",
        "parse_python_source_wall_ns_sum": "parse_python_source_cpu_ns_sum",
        "replay_extraction_including_encode_wall_ns_sum": "replay_extraction_including_encode_cpu_ns_sum",
    }
    for key, label in phase_names.items():
        stats = stage_benchmark.get("phase_wall_ns", {}).get(key, {})
        cpu_stats = stage_benchmark.get("phase_process_cpu_ns", {}).get(cpu_phase_keys[key], {})
        lines.append(
            f"| {label} | {fmt(stats.get('median'))} | {fmt(stats.get('p95'))} | "
            f"{fmt(stats.get('mad'))} | {fmt(stats.get('iqr'))} | {fmt(cpu_stats.get('median'))} |"
        )
    post_parse = stage_benchmark.get("post_parse_python_work_estimate_wall_ns", {})
    post_parse_cpu = stage_benchmark.get("post_parse_python_work_estimate_process_cpu_ns", {})
    lines.extend([
        f"| Estimated post-parse Python work (replay minus separate encode sample) | {fmt(post_parse.get('median'))} | "
        f"{fmt(post_parse.get('p95'))} | {fmt(post_parse.get('mad'))} | {fmt(post_parse.get('iqr'))} | {fmt(post_parse_cpu.get('median'))} |",
        "",
        f"Estimated post-parse Python process CPU p95: {fmt(post_parse_cpu.get('p95'))} ns; CPU MAD: {fmt(post_parse_cpu.get('mad'))} ns.",
        "The post-parse estimate combines AST traversal, calls/relations extraction, symbol and edge allocation, and string conversion. The isolated graph-phase probes below time existing Python method boundaries; symbol and edge construction remains inline in parse_python_source, so its exclusive Python CPU time is the available proxy rather than an independently measured phase.",
        "",
        "### Instrumented CPU attribution",
        "",
        "| Workload | Application Python self CPU share, median | Native C self CPU share, median | Profile repetitions |",
        "|---|---:|---:|---:|",
    ])
    for case in ("graph-profile", "profile-graph", "graph-persistence-profile", "search-index-profile", "search-profile"):
        item = benchmarks.get(case)
        if not item:
            continue
        profile_rows = [row.get("profile") or {} for row in item.get("raw_samples", [])]
        py = [p.get("python_application_cpu_share_percent") for p in profile_rows
              if p.get("python_application_cpu_share_percent") is not None]
        native = [p.get("native_c_function_cpu_share_percent") for p in profile_rows
                  if p.get("native_c_function_cpu_share_percent") is not None]
        py_median = f"{statistics.median(py):.2f}%" if py else "n/a"
        native_median = f"{statistics.median(native):.2f}%" if native else "n/a"
        lines.append(f"| {case} | {py_median} | {native_median} | {len(py)} |")

    phase_probe_samples = [
        row.get("graph_phase_probes") or {}
        for row in benchmarks.get("graph-phase-profile", {}).get("raw_samples", [])
    ]
    lines.extend([
        "",
        "### Python graph extraction method probes (instrumented and inclusive; do not sum nested rows)",
        "",
        "| Method boundary | Calls (median) | Wall med | p95 | MAD | CPU med | p95 | MAD |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for name, label in (
        ("parse_python_source", "Full Python parser method (includes Tree-sitter parse and subcalls)"),
        ("_extract_calls", "Call-tree traversal and call-target extraction (relations input)"),
        ("_extract_docstring", "Docstring extraction"),
        ("_node_text", "Tree-sitter source-text conversion"),
    ):
        values = [row[name] for row in phase_probe_samples if name in row]
        calls = summarize([float(value.get("calls", 0)) for value in values])
        wall = summarize([float(value.get("wall_ns", 0)) for value in values])
        cpu = summarize([float(value.get("process_cpu_ns", 0)) for value in values])
        lines.append(
            f"| {label} | {fmt(calls.get('median'))} | {fmt(wall.get('median'))} | "
            f"{fmt(wall.get('p95'))} | {fmt(wall.get('mad'))} | {fmt(cpu.get('median'))} | "
            f"{fmt(cpu.get('p95'))} | {fmt(cpu.get('mad'))} |"
        )
    lines.append("Symbol and edge objects are constructed inline in parse_python_source; their exclusive Python CPU time is visible in its cProfile self-time, while the method probes above expose inclusive helper costs. Relation edge construction after call extraction is not an independent method boundary.")

    allocation_samples = [
        row.get("allocation_instrumentation") or {}
        for row in benchmarks.get("allocations", {}).get("raw_samples", [])
    ]
    allocation_peak = summarize([
        float(row["python_traced_peak_bytes"])
        for row in allocation_samples if row.get("python_traced_peak_bytes") is not None
    ])
    allocation_delta = summarize([
        float(row["python_traced_current_bytes_delta"])
        for row in allocation_samples if row.get("python_traced_current_bytes_delta") is not None
    ])
    lines.extend([
        "",
        f"Tracemalloc parser-work peak: median {fmt(allocation_peak.get('median'))} bytes, p95 {fmt(allocation_peak.get('p95'))}, MAD {fmt(allocation_peak.get('mad'))}; net traced live-byte delta: median {fmt(allocation_delta.get('median'))} bytes, p95 {fmt(allocation_delta.get('p95'))}, MAD {fmt(allocation_delta.get('mad'))}.",
        "",
        "### Files, data, SQL and commits",
        "",
        "| Case | Files | Bytes | Symbols | Edges | Chunks | Search calls | SQL trace statements | SQL wrapper ms | commit() calls | commit wrapper ms | transaction commits |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for case in ("graph-stages", "graph-phase-profile", "graph-profile", "graph-persistence-profile", "search-index-profile", "search-profile"):
        info = sample(case)
        workload = info.get("workload", {})
        counts = info.get("db_counts", {})
        counters = info.get("db_instrumentation") or {}
        lines.append(
            f"| {case} | {fmt(workload.get('file_count'))} | {fmt(workload.get('raw_bytes'))} | "
            f"{fmt(workload.get('symbols', counts.get('code_symbols')))} | "
            f"{fmt(workload.get('edges', counts.get('symbol_edges')))} | "
            f"{fmt(workload.get('indexed_chunks'))} | {fmt(workload.get('search_calls_in_worker'))} | "
            f"{fmt(counters.get('sqlite_trace_statements'))} | "
            f"{counters.get('sql_wrapper_wall_ns', 0) / 1_000_000:.3f} | "
            f"{fmt(counters.get('commit_method_calls'))} | "
            f"{counters.get('commit_wrapper_wall_ns', 0) / 1_000_000:.3f} | "
            f"{fmt(counters.get('transaction_commits'))} |"
        )
    graph_sqlite_config = sample("graph-profile").get("sqlite_effective_configuration", {})
    search_sqlite_config = sample("search-index-profile").get("sqlite_effective_configuration", {})
    lines.extend([
        "",
        f"Effective graph-worker SQLite PRAGMAs: {json.dumps(graph_sqlite_config, sort_keys=True)}.",
        f"Effective search-worker SQLite PRAGMAs: {json.dumps(search_sqlite_config, sort_keys=True)}.",
    ])

    def profile_rows(case: str) -> list[dict[str, Any]]:
        return [row.get("profile") or {} for row in benchmarks.get(case, {}).get("raw_samples", [])]

    graph_profiles = profile_rows("graph-profile")
    search_index_profiles = profile_rows("search-index-profile")
    graph_py_shares = [p.get("python_application_cpu_share_percent") for p in graph_profiles
                       if p.get("python_application_cpu_share_percent") is not None]
    search_py_shares = [p.get("python_application_cpu_share_percent") for p in search_index_profiles
                        if p.get("python_application_cpu_share_percent") is not None]
    paired_fractions = []
    for graph_row, search_row in zip(graph_profiles, search_index_profiles):
        total = graph_row.get("profiled_self_cpu_seconds", 0) + search_row.get("profiled_self_cpu_seconds", 0)
        python = graph_row.get("python_application_self_cpu_seconds", 0) + search_row.get("python_application_self_cpu_seconds", 0)
        if total > 0:
            paired_fractions.append(python / total)
    py_fraction = statistics.median(paired_fractions) if paired_fractions else None
    top_python = []
    for case in ("graph-profile", "search-index-profile", "profile-graph", "search-profile"):
        profile = sample(case).get("profile") or {}
        for function in profile.get("top_functions", []):
            if _is_application_python(function.get("function", "")):
                top_python.append({**function, "workload": case})
    top_python = sorted(top_python, key=lambda row: row["self_cpu_seconds"], reverse=True)[:8]

    lines.extend([
        "",
        "## 2. What percentage of time is Python?",
        "",
        (f"Application Python is a median {statistics.median(graph_py_shares):.2f}% of instrumented graph-index CPU self time and {statistics.median(search_py_shares):.2f}% of instrumented search-index CPU self time. These are cProfile attributions, not exact wall-time shares; there is no defensible single percentage for the full interactive application because network/model and UI workloads were not run." if graph_py_shares and search_py_shares
         else "A full graph/search Python percentage is unavailable because one of the required profiles is missing."),
        "",
        "## 3. What can be optimized without changing language?",
        "",
        "- Compare graph-noop, graph-update and graph-persistence timings with SQL and commit counts to determine whether repeated metadata checks or per-row persistence round trips are material.",
        "- Compare the separately measured warm-read, encoding, native parse and replay phases; avoid optimizing Tree-sitter if Python extraction or filesystem work dominates.",
        "- Search query instrumentation can reveal Python embedding decode/cosine-ranking cost separately from SQLite FTS work.",
        "- Code evidence: code_graph.py:421 parses bytes through Tree-sitter; code_graph.py:402 traverses call nodes; code_graph.py:868-920 coordinates reads, mtime checks, parse and persistence; search.py:147-170 computes the local embedding; search.py:431-458 persists chunks; search.py:484-562 performs hybrid search.",
        "- These are follow-up experiment candidates only; this audit implements no optimization.",
        "",
        "Top application-Python self-time entries from local graph/search indexing profiles:",
    ])
    if top_python:
        for entry in top_python:
            lines.append(f"- {entry['workload']} — {entry['function']}: {entry['self_cpu_seconds']:.6f} process CPU seconds.")
    else:
        lines.append("- Not available in the collected profile.")
    lines.extend([
        "",
        "## 4. Which components are real Rust candidates?",
        "",
        "Only a substantial, measured CPU-bound Python section with a stable data boundary is a credible Rust candidate. AST traversal/call extraction and the local embedding provider's Python hashing/vector work merit a prototype only if replay and profiles show they are hot. HybridSearchEngine currently defaults to FastLocalEmbeddingProvider (search.py), which the harness exercises explicitly without credentials or network. Tree-sitter and SQLite already execute native code; storage waits, file I/O, network and model latency do not become Rust candidates solely because they are slow.",
        "",
        "## 5. Amdahl's law: theoretical ceiling for a measured workload",
        "",
    ])
    if py_fraction is not None and py_fraction < 1:
        lines.append(
            f"Using f = {py_fraction:.4f}, the median paired application-Python fraction across the isolated graph-index plus search-index CPU profiles, S = 1 / ((1 - f) + f/k). "
            f"If all attributed application Python became infinitely fast, the ceiling would be {1 / (1 - py_fraction):.3f}x; "
            f"at a 2x Python speedup it would be {1 / ((1 - py_fraction) + py_fraction / 2):.3f}x; "
            f"at 5x it would be {1 / ((1 - py_fraction) + py_fraction / 5):.3f}x."
        )
    else:
        lines.append("A numeric projection is unavailable because the measured component fraction is missing or invalid.")
    lines.extend([
        "This projection is scoped to the combined isolated local graph-index plus local search-index workloads and their instrumented CPU fractions, not the global interactive application. UI startup, external model calls, and configured network/cloud database latency were not benchmarked.",
        "",
        "## 6. Concepts to study",
        "",
        "1. Amdahl's law and critical-path analysis: the unoptimized fraction bounds total speedup.",
        "2. cProfile self versus cumulative CPU time, native-extension visibility, and instrumentation overhead.",
        "3. Tree-sitter concrete syntax trees and the Python/native boundary: parsing is distinct from walking nodes and creating Python objects.",
        "4. SQLite transactions, FTS5, round trips, and why wrapper timing is not pure database-engine CPU time.",
        "5. Warm/cold filesystem cache behavior, process high-water RSS, and the narrower meaning of tracemalloc.",
        "6. Cosine similarity and algorithmic scaling: decoding/scanning every embedding can become expensive as the corpus grows.",
        "",
        "## 7. Recommended first optimization",
        "",
    ])
    if top_python:
        first = top_python[0]
        lines.append(
            f"Start with a measured, reversible Python-only experiment around {first['function']}, "
            f"the largest application-Python self-time entry in the combined local-index profiles ({first['self_cpu_seconds']:.6f} CPU seconds in the representative {first['workload']} profile). "
            "Keep the public behavior fixed, add a correctness comparison, and rerun the uninstrumented benchmark. Do not migrate it to Rust unless a Python-level optimization fails and the measured Amdahl fraction still justifies native code."
        )
    else:
        lines.append("First improve the measurement boundary: the current profile did not identify a reliable dominant Python function, so a code change is not justified by this evidence.")
    lines.extend([
        "",
        "## Correctness, limitations and measurement error",
        "",
        f"- Correctness summary: {json.dumps(results.get('correctness', {}), sort_keys=True)}.",
        "- The corpus digest is computed from sorted relative paths, file byte lengths, and per-file SHA-256 digests; JSON carries the complete manifest.",
        "- Every mutating worker uses a fresh SQLite database inside a temporary directory and checks that its root was removed afterward.",
        "- Parser replay is compared with the full parser output; a representative persisted file is checked against reparsed symbols/edges; search results are repeated and hashed; indexed rows are reconciled with table counts.",
        "- File reads are measured after preload with a warm OS page cache. Cold-disk behavior and privileged cache flushing were deliberately excluded.",
        "- Peak RSS is process high-water RSS and includes interpreter/import baseline. tracemalloc tracks traced Python allocations, not total allocation events or native memory.",
        "- cProfile and SQL wrapper counters perturb execution and are diagnostic only. cProfile may not expose time inside native extension internals; Python-vs-native attribution is therefore approximate.",
        "- SQL wrapper time includes Python wrapper and SQLite call time; statement count is not identical to a user-level query count. Commit calls and actual transaction commits are reported separately.",
        "- The small local corpus and temporary SQLite do not predict larger projects, production disk contention, Turso/replica/network behavior, or remote model latency.",
        "- CPU frequency/thermal changes, scheduler contention, warm-cache state and background activity can affect results; repetitions, median, p95, MAD and IQR make this variability visible but do not eliminate it.",
        "- Raw samples, profile frames, dependency versions, hardware details, configuration and per-file hashes are in results.json.",
        "",
    ])
    return "\n".join(lines)

def _worker_cli() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--case", required=True)
    parser.add_argument("--root", required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--update-file")
    args = parser.parse_args()
    result = _worker(args)
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--case", choices=[
        "main-import", "graph-stages", "graph-index", "graph-profile", "graph-noop",
        "graph-update", "search-index", "search-query", "profile-graph", "allocations",
    ])
    parser.add_argument("--root", default=str(SOURCE_ROOT))
    parser.add_argument("--db", default="")
    parser.add_argument("--update-file", default="")
    parser.add_argument("--repetitions", type=int, default=30)
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--quick", action="store_true", help="Use 3 repetitions and 1 warmup for a smoke run.")
    parser.add_argument("--metadata-only", action="store_true")
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--output-dir", default=str(REPO_ROOT / "artifacts/performance/phase0"))
    args, _unknown = parser.parse_known_args()

    if args.worker:
        return _worker_cli()
    if args.self_check:
        values = [10.0, 20.0, 30.0, 40.0, 50.0]
        summary = summarize(values)
        if summary["median"] != 30.0 or summary["p95"] != 48.0 or summary["mad"] != 10.0:
            raise SystemExit(f"statistics self-check failed: {summary}")
        if not _is_application_python("src/cli_agent/code_graph.py"):
            raise SystemExit("relative application profile path was not classified")
        if not _is_application_python("/tmp/checkout/src/cli_agent/search.py"):
            raise SystemExit("absolute application profile path was not classified")
        if _is_application_python("/tmp/site-packages/another_package/module.py"):
            raise SystemExit("third-party profile path was misclassified")
        return 0

    repetitions = 3 if args.quick else args.repetitions
    warmups = 1 if args.quick else args.warmups
    if repetitions < 2 or warmups < 0:
        parser.error("repetitions must be >= 2 and warmups must be >= 0")
    output_dir = Path(args.output_dir).resolve()
    if output_dir.exists() and not args.metadata_only:
        parser.error(f"output directory already exists; refusing to overwrite: {output_dir}")
    sampling_mode = "quick-smoke" if args.quick else "full"
    metadata = collect_metadata(repetitions, warmups, sampling_mode)
    corpus = corpus_manifest()
    base_results: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "metadata": metadata,
        "corpus": corpus,
        "benchmarks": [],
        "profiling": {},
        "correctness": {},
    }
    if args.metadata_only:
        print(json.dumps({"metadata": metadata, "corpus": corpus}, indent=2, sort_keys=True))
        return 0

    root = Path(args.root).resolve()
    source_paths = _source_files(root)
    if not source_paths:
        parser.error(f"no Python source files found under {root}")
    representative = max(source_paths, key=lambda path: path.stat().st_size)
    cases = [
        "main-import",
        "graph-stages",
        "graph-index",
        "graph-noop",
        "graph-update",
        "graph-persistence",
        "search-index",
        "search-query",
    ]
    for case in cases:
        base_results["benchmarks"].append(
            _benchmark_case(
                case,
                root,
                repetitions,
                warmups,
                update_source=representative if case in {"graph-update", "graph-persistence"} else None,
            )
        )

    # Instrumented runs are deliberately separate from all raw timing samples.
    for case in (
        "graph-phase-profile",
        "graph-profile",
        "graph-persistence-profile",
        "search-index-profile",
        "search-profile",
        "profile-graph",
        "allocations",
    ):
        profile_source = representative if case == "graph-persistence-profile" else None
        base_results["benchmarks"].append(
            _benchmark_case(
                case,
                root,
                max(3, min(5, repetitions)),
                1,
                update_source=profile_source,
            )
        )
    final_corpus = corpus_manifest()
    final_metadata = collect_metadata(repetitions, warmups, sampling_mode)
    initial_git = metadata["git"]
    final_git = final_metadata["git"]
    preexisting_status_lines_preserved = all(
        line in (final_git.get("status_short") or [])
        for line in (initial_git.get("status_short") or [])
    )
    tracked_diff_preserved = (
        initial_git["full_tracked_diff"].get("sha256")
        == final_git["full_tracked_diff"].get("sha256")
    )
    relevant_diff_preserved = (
        initial_git["relevant_diff"].get("sha256")
        == final_git["relevant_diff"].get("sha256")
    )
    commit_branch_preserved = (
        initial_git.get("commit") == final_git.get("commit")
        and initial_git.get("branch") == final_git.get("branch")
    )
    isolation_samples = [
        sample.get("isolation", {})
        for benchmark in base_results["benchmarks"]
        for sample in benchmark.get("raw_samples", [])
        if benchmark.get("case") != "main-import"
    ]
    isolated_storage = bool(isolation_samples) and all(
        checks.get("database_path_inside_temp_root") is True
        and checks.get("database_created") is True
        and checks.get("temporary_root_removed_after_worker") is True
        for checks in isolation_samples
    )
    worker_errors = _validate_results(base_results)
    source_hash_unchanged = final_corpus["sha256"] == corpus["sha256"]
    base_results["metadata"]["git"]["post_run"] = {
        "commit": final_git.get("commit"),
        "branch": final_git.get("branch"),
        "status_short": final_git.get("status_short"),
        "full_tracked_diff": final_git.get("full_tracked_diff"),
        "relevant_diff": final_git.get("relevant_diff"),
    }
    base_results["correctness"] = {
        "corpus_hash_recomputed": source_hash_unchanged,
        "source_hash_unchanged": source_hash_unchanged,
        "tracked_diff_preserved": tracked_diff_preserved,
        "relevant_diff_preserved": relevant_diff_preserved,
        "preexisting_status_lines_preserved": preexisting_status_lines_preserved,
        "commit_and_branch_unchanged": commit_branch_preserved,
        "isolated_storage": isolated_storage,
        "production_source_modified": not (
            source_hash_unchanged and tracked_diff_preserved and relevant_diff_preserved
        ),
        "worker_result_checks": worker_errors,
        "report_regeneration_matches_json": False,
    }
    output_dir.mkdir(parents=True, exist_ok=False)
    json_path = output_dir / "results.json"
    md_path = output_dir / "report.md"
    encoded = json.dumps(base_results, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    _write_exclusive(json_path, encoded)
    _write_exclusive(md_path, _markdown_report(base_results))
    stored_results = json.loads(json_path.read_text(encoding="utf-8"))
    report_matches_json = _markdown_report(stored_results) == md_path.read_text(encoding="utf-8")
    base_results["correctness"]["report_regeneration_matches_json"] = report_matches_json
    errors = _validate_results(base_results)
    if worker_errors:
        errors.extend(worker_errors)
    if not report_matches_json:
        errors.append("Markdown report does not regenerate from serialized JSON")
    if errors:
        base_results["correctness"]["worker_result_checks"] = sorted(set(errors))
    json_path.write_text(
        json.dumps(base_results, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(_markdown_report(base_results), encoding="utf-8", newline="\n")
    stored_results = json.loads(json_path.read_text(encoding="utf-8"))
    final_report_matches = _markdown_report(stored_results) == md_path.read_text(encoding="utf-8")
    if not final_report_matches:
        return 2
    if errors:
        return 2
    print(json.dumps({"json": str(json_path), "markdown": str(md_path),
                      "corpus_sha256": corpus["sha256"], "file_count": corpus["file_count"]},
                     sort_keys=True))
    return 0


if __name__ == "__main__":
    if "--worker" in sys.argv:
        raise SystemExit(_worker_cli())
    raise SystemExit(main())
