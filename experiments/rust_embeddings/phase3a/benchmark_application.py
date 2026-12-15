#!/usr/bin/env python3
"""Interleaved, isolated application-path benchmark for the Phase 3A modes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

MODES = ("python_original", "python_integrated", "rust", "shadow")
RSS_CAP_KIB = 384 * 1024


def corpus_metadata(root: Path) -> dict[str, Any]:
    files = sorted(root.rglob("*.py"))
    digest = hashlib.sha256()
    total_bytes = 0
    for path in files:
        relative = path.relative_to(root).as_posix().encode("utf-8")
        content = path.read_bytes()
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
        total_bytes += len(content)
    return {
        "python_files": len(files),
        "source_bytes": total_bytes,
        "sha256": digest.hexdigest(),
    }


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise ValueError("cannot summarize an empty sample")
    if len(ordered) == 1:
        return ordered[0]
    index = (len(ordered) - 1) * fraction
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    weight = index - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def summarize(values: list[float]) -> dict[str, float | int]:
    median = statistics.median(values)
    deviations = [abs(value - median) for value in values]
    return {
        "n": len(values),
        "median": median,
        "p95": percentile(values, 0.95),
        "mad": statistics.median(deviations),
        "iqr": percentile(values, 0.75) - percentile(values, 0.25),
    }


async def _child(args: argparse.Namespace) -> int:
    import asyncio
    import importlib
    import json as json_module
    import resource
    import time as time_module
    import tracemalloc

    mode = args.mode
    events: list[dict[str, Any]] = []
    tracemalloc.start()
    if not args.instrument_allocations:
        tracemalloc.stop()
    import_started = time_module.perf_counter()
    importlib.import_module("cli_agent.main")
    from cli_agent.search import FastLocalEmbeddingProvider, HybridSearchEngine

    import_seconds = time_module.perf_counter() - import_started
    if mode == "python_original":
        provider = None
    else:
        from cli_agent.rust_embedding_provider import create_embedding_provider

        provider = create_embedding_provider(
            "python" if mode == "python_integrated" else mode,
            event_sink=events.append,
        )
        if mode == "python_integrated" and not isinstance(provider, FastLocalEmbeddingProvider):
            raise AssertionError("integrated Python mode did not select Python")

    rss_preflight_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if rss_preflight_kib > RSS_CAP_KIB:
        print(
            json.dumps(
                {
                    "status": "safety_stopped_before_workload",
                    "mode": mode,
                    "rss_preflight_kib": rss_preflight_kib,
                    "rss_cap_kib": RSS_CAP_KIB,
                    "phase": "after application imports, before engine or corpus work",
                },
                sort_keys=True,
            )
        )
        return 0

    root = Path(args.source_root).resolve()
    project_root = root.parent
    source_files = sorted(root.rglob("*.py"))
    source_metadata = corpus_metadata(root)
    rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    cpu_before = time_module.process_time()

    with tempfile.TemporaryDirectory(prefix="phase3a-app-") as scratch:
        engine_started = time_module.perf_counter()
        engine = HybridSearchEngine(
            db_path=Path(scratch) / "isolated.db", embedding_provider=provider
        )
        engine_startup_seconds = time_module.perf_counter() - engine_started

        index_done = asyncio.Event()
        loop_delays_ms: list[float] = []
        interval = 0.005

        async def heartbeat() -> None:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + interval
            while not index_done.is_set():
                await asyncio.sleep(max(0.0, deadline - loop.time()))
                actual = loop.time()
                loop_delays_ms.append(max(0.0, actual - deadline) * 1000.0)
                deadline = max(deadline + interval, actual + interval)

        index_task: asyncio.Task[int] | None = None
        query_during: dict[str, Any] = {}

        async def concurrent_query() -> None:
            await asyncio.sleep(0.01)
            query_during["started_while_indexing"] = bool(
                index_task is not None and not index_task.done()
            )
            started = time_module.perf_counter()
            results = await engine.search(
                "embedding provider architecture", project_key="phase3a", limit=5
            )
            query_during["seconds"] = time_module.perf_counter() - started
            query_during["result_count"] = len(results)

        wall_started = time_module.perf_counter()
        cpu_index_started = time_module.process_time()
        heartbeat_task = asyncio.create_task(heartbeat())
        index_task = asyncio.create_task(
            engine.index_directory(project_root, project_key="phase3a")
        )
        concurrent_query_task = asyncio.create_task(concurrent_query())
        try:
            indexed_chunks = await index_task
        finally:
            index_done.set()
        await asyncio.gather(heartbeat_task, concurrent_query_task)
        index_seconds = time_module.perf_counter() - wall_started
        index_cpu_seconds = time_module.process_time() - cpu_index_started

        query_latencies: list[float] = []
        query_result_hash = hashlib.sha256()
        for query in (
            "embedding provider architecture",
            "Tree-sitter syntax tree symbols",
            "SQLite full text search",
            "asyncio event loop worker",
            "Unicode token normalization",
        ):
            started = time_module.perf_counter()
            results = await engine.search(query, project_key="phase3a", limit=5)
            query_latencies.append(time_module.perf_counter() - started)
            query_result_hash.update(
                json_module.dumps(results, sort_keys=True, separators=(",", ":")).encode("utf-8")
            )

        incremental_file = root / "search.py"
        incremental_started = time_module.perf_counter()
        incremental_chunks = await engine.index_file(incremental_file, project_key="phase3a")
        incremental_seconds = time_module.perf_counter() - incremental_started

        stored_hash = hashlib.sha256()
        with engine.storage_engine.connect() as connection:
            cursor = connection.cursor()
            rows = cursor.execute(
                "SELECT project_key, file_path, symbol_name, symbol_type, "
                "start_line, end_line, content, embedding "
                "FROM code_chunks ORDER BY id"
            ).fetchall()
            for row in rows:
                fields = (
                    row["project_key"],
                    row["file_path"],
                    row["symbol_name"],
                    row["symbol_type"],
                    row["start_line"],
                    row["end_line"],
                    row["content"],
                    row["embedding"],
                )
                stored_hash.update(
                    json_module.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode(
                        "utf-8", "surrogatepass"
                    )
                )

        shutdown_started = time_module.perf_counter()
        await engine.aclose()
        shutdown_seconds = time_module.perf_counter() - shutdown_started

    if args.instrument_allocations:
        _, allocation_peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    else:
        allocation_peak_bytes = None

    rss_peak_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    cpu_seconds = time_module.process_time() - cpu_before
    event_counts: dict[str, int] = {}
    event_values: dict[str, list[float]] = {}
    for event in events:
        event_type = str(event.get("event", "unknown"))
        event_counts[event_type] = event_counts.get(event_type, 0) + 1
        for key in ("queue_wait_ns", "worker_execution_ns", "initialization_ns", "shutdown_ns"):
            value = event.get(key)
            if isinstance(value, (int, float)):
                event_values.setdefault(key, []).append(float(value) / 1_000_000)

    print(
        json_module.dumps(
            {
                "mode": mode,
                "instrumented": args.instrument_allocations,
                "python_version": platform.python_version(),
                "python_import_seconds": import_seconds,
                "engine_startup_seconds": engine_startup_seconds,
                "index_seconds": index_seconds,
                "index_cpu_seconds": index_cpu_seconds,
                "indexed_chunks": indexed_chunks,
                "index_throughput_chunks_per_second": indexed_chunks / index_seconds,
                "query_during_index_seconds": query_during.get("seconds"),
                "query_during_index_started_while_indexing": query_during.get(
                    "started_while_indexing", False
                ),
                "query_during_index_result_count": query_during.get("result_count"),
                "query_latencies_seconds": query_latencies,
                "query_result_sha256": query_result_hash.hexdigest(),
                "incremental_index_seconds": incremental_seconds,
                "incremental_chunks": incremental_chunks,
                "stored_rows": len(rows),
                "stored_data_sha256": stored_hash.hexdigest(),
                "heartbeat_samples": len(loop_delays_ms),
                "heartbeat_p95_ms": percentile(loop_delays_ms, 0.95) if loop_delays_ms else None,
                "heartbeat_max_ms": max(loop_delays_ms, default=None),
                "rss_peak_kib": rss_peak_kib,
                "rss_baseline_kib": rss_before,
                "python_allocation_peak_bytes": allocation_peak_bytes,
                "process_cpu_seconds": cpu_seconds,
                "shutdown_seconds": shutdown_seconds,
                "source": source_metadata,
                "source_file_count": len(source_files),
                "provider_event_counts": event_counts,
                "provider_event_ms": event_values,
            },
            sort_keys=True,
        )
    )
    return 0


def _run_child(
    script: Path,
    mode: str,
    source_root: Path,
    native_path: Path,
    instrument_allocations: bool,
    timeout: float,
) -> dict[str, Any]:
    env = os.environ.copy()
    source_path = str(Path("src").resolve())
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (source_path, str(native_path), env.get("PYTHONPATH", "")) if part
    )
    command = [
        sys.executable,
        str(script),
        "--child",
        "--mode",
        mode,
        "--source-root",
        str(source_root),
    ]
    if instrument_allocations:
        command.append("--instrument-allocations")
    process = subprocess.Popen(
        command,
        cwd=Path.cwd(),
        env=env,
        capture_output=True,
        text=True,
    )
    deadline = time.monotonic() + timeout
    max_sampled_rss_kib = 0
    stop_reason: str | None = None
    while process.poll() is None:
        try:
            status = Path(f"/proc/{process.pid}/status").read_text(encoding="ascii")
        except FileNotFoundError:
            if process.poll() is None:
                stop_reason = "cannot read child RSS under the inherited safety policy"
                process.terminate()
            break
        resident_line = next(
            (line for line in status.splitlines() if line.startswith("VmRSS:")), None
        )
        if resident_line is None:
            stop_reason = "child RSS is unavailable; refusing to run without a cap check"
            process.terminate()
            break
        sampled_rss_kib = int(resident_line.split()[1])
        max_sampled_rss_kib = max(max_sampled_rss_kib, sampled_rss_kib)
        if sampled_rss_kib > RSS_CAP_KIB:
            stop_reason = (
                f"sampled child RSS {sampled_rss_kib} KiB exceeded the preserved "
                f"{RSS_CAP_KIB} KiB safety cap"
            )
            process.terminate()
            break
        if time.monotonic() > deadline:
            stop_reason = f"child exceeded the {timeout} second timeout"
            process.terminate()
            break
        time.sleep(0.01)

    try:
        stdout, stderr = process.communicate(timeout=2.0)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate()
    if stop_reason is not None:
        raise RuntimeError(
            f"child stopped before/within workload under safety policy: {stop_reason}; "
            f"max sampled RSS={max_sampled_rss_kib} KiB"
        )
    if process.returncode:
        raise RuntimeError(
            f"child failed ({mode}, instrumented={instrument_allocations}, "
            f"exit={process.returncode}): {stderr[-2000:]}"
        )
    try:
        result = json.loads(stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"child returned invalid JSON: {stdout[-1000:]}") from exc
    if result.get("status") != "complete":
        raise RuntimeError(f"child stopped before workload under safety policy: {result}")
    if result["rss_peak_kib"] > RSS_CAP_KIB:
        raise RuntimeError(
            f"measured process peak {result['rss_peak_kib']} KiB exceeded the preserved "
            f"{RSS_CAP_KIB} KiB safety cap"
        )
    return result


def _aggregate(runs: list[dict[str, Any]], field: str) -> dict[str, float | int] | None:
    values = [run[field] for run in runs if isinstance(run.get(field), (int, float))]
    return summarize([float(value) for value in values]) if values else None


def run(args: argparse.Namespace) -> dict[str, Any]:
    source_root = Path(args.source_root).resolve()
    native_path = Path(args.native_path).resolve()
    script = Path(__file__).resolve()
    corpus = corpus_metadata(source_root)
    rng = random.Random(args.seed)
    runs: list[dict[str, Any]] = []
    order: list[dict[str, Any]] = []

    for repetition in range(args.repetitions):
        block = list(MODES)
        rng.shuffle(block)
        for mode in block:
            order.append({"repetition": repetition + 1, "mode": mode, "instrumented": False})
            result = _run_child(
                script,
                mode,
                source_root,
                native_path,
                instrument_allocations=False,
                timeout=args.timeout,
            )
            if result["indexed_chunks"] != args.expected_chunks:
                raise RuntimeError(
                    f"expected {args.expected_chunks} corpus chunks, observed "
                    f"{result['indexed_chunks']}"
                )
            result["repetition"] = repetition + 1
            runs.append(result)

    instrumented_order = list(MODES)
    rng.shuffle(instrumented_order)
    for mode in instrumented_order:
        order.append({"repetition": None, "mode": mode, "instrumented": True})
        result = _run_child(
            script,
            mode,
            source_root,
            native_path,
            instrument_allocations=True,
            timeout=args.timeout,
        )
        if result["indexed_chunks"] != args.expected_chunks:
            raise RuntimeError(
                f"expected {args.expected_chunks} corpus chunks, observed "
                f"{result['indexed_chunks']}"
            )
        result["repetition"] = None
        runs.append(result)

    summaries: dict[str, Any] = {}
    for mode in MODES:
        timed = [run for run in runs if run["mode"] == mode and not run["instrumented"]]
        memory = [run for run in runs if run["mode"] == mode and run["instrumented"]]
        summaries[mode] = {
            "timed_repetitions": len(timed),
            "instrumented_repetitions": len(memory),
            "index_seconds": _aggregate(timed, "index_seconds"),
            "index_cpu_seconds": _aggregate(timed, "index_cpu_seconds"),
            "index_throughput_chunks_per_second": _aggregate(
                timed, "index_throughput_chunks_per_second"
            ),
            "incremental_index_seconds": _aggregate(timed, "incremental_index_seconds"),
            "query_during_index_seconds": _aggregate(timed, "query_during_index_seconds"),
            "query_median_seconds": _aggregate(
                [
                    {"query_median_seconds": statistics.median(r["query_latencies_seconds"])}
                    for r in timed
                ],
                "query_median_seconds",
            ),
            "heartbeat_p95_ms": _aggregate(timed, "heartbeat_p95_ms"),
            "heartbeat_max_ms": _aggregate(timed, "heartbeat_max_ms"),
            "rss_peak_kib": _aggregate(timed, "rss_peak_kib"),
            "python_allocation_peak_bytes": _aggregate(memory, "python_allocation_peak_bytes"),
            "python_import_seconds": _aggregate(timed, "python_import_seconds"),
            "engine_startup_seconds": _aggregate(timed, "engine_startup_seconds"),
            "shutdown_seconds": _aggregate(timed, "shutdown_seconds"),
            "all_stored_hashes_match_reference": all(
                run["stored_data_sha256"]
                == next(
                    item["stored_data_sha256"]
                    for item in runs
                    if item["mode"] == "python_original" and not item["instrumented"]
                )
                for run in timed
            ),
            "all_search_hashes_match_reference": all(
                run["query_result_sha256"]
                == next(
                    item["query_result_sha256"]
                    for item in runs
                    if item["mode"] == "python_original" and not item["instrumented"]
                )
                for run in timed
            ),
            "provider_event_counts": {
                key: sum(run["provider_event_counts"].get(key, 0) for run in timed)
                for key in sorted(
                    {event for run in timed for event in run["provider_event_counts"]}
                )
            },
        }

    return {
        "schema_version": 1,
        "measurement": "application-path interleaved subprocess experiment",
        "status": "complete",
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "commit": subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip(),
        "dirty_worktree": True,
        "seed": args.seed,
        "repetitions_per_mode": args.repetitions,
        "order": order,
        "runtime": {
            "python": sys.version,
            "platform": platform.platform(),
            "architecture": platform.machine(),
            "rss_cap_kib": RSS_CAP_KIB,
            "child_timeout_seconds": args.timeout,
        },
        "corpus": {**corpus, "expected_chunks": args.expected_chunks},
        "native_extension": {
            "wheel_sha256": args.wheel_sha256,
            "wheel_bytes": args.wheel_bytes,
            "build_profile": "release",
            "abi": "cp312-cp312",
        },
        "summaries": summaries,
        "raw_runs": runs,
        "limitations": [
            "Timed and tracemalloc runs are separate; tracemalloc overhead is excluded from latency runs.",
            "Each child process uses isolated temporary SQLite storage and a fresh interpreter.",
            "The benchmark uses clean tracked HEAD source files; it does not include the historical dirty 814-chunk corpus.",
            "Only the configured representative query workload and one incremental re-index of search.py are measured.",
            "The query-during-index result can be empty if the repository has not persisted rows yet; latency and start overlap are the measured outcomes.",
            "The Python-original mode uses the default provider constructor in the integrated worktree; other search/storage code is byte-identical to the pre-integration baseline except lifecycle/factory seams.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--native-path", type=Path)
    parser.add_argument("--wheel-sha256", default="not-recorded")
    parser.add_argument("--wheel-bytes", type=int, default=0)
    parser.add_argument("--expected-chunks", type=int, default=813)
    parser.add_argument("--seed", type=int, default=20261129)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--instrument-allocations", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.child:
        if args.mode is None or args.source_root is None:
            parser.error("--child requires --mode and --source-root")
        import asyncio

        return asyncio.run(_child(args))
    if args.source_root is None or args.native_path is None or args.output is None:
        parser.error("parent mode requires --source-root, --native-path, and --output")
    result = run(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    print(f"wrote {args.output}")
    print(json.dumps(result["summaries"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
