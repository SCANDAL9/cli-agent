# Phase 0 Performance Audit

## Scope and reproducibility

- Commit: cec42313b920a080076205cf10a395fe4baa74b7 on feat/wave6-implementation.
- Relevant tracked-diff SHA-256: b7d3200bb8f08ba51fd37cc157d187c8963518fdcd1ed09c4d1a4fdce8d93d9b.
- Relevant modified paths: src/cli_agent/lsp.py, src/cli_agent/main.py.
- Corpus: src/cli_agent, 44 Python files, 719318 raw bytes.
- Canonical corpus SHA-256: f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc.
- OS and hardware: Linux-6.18.57-x86_64-with-glibc2.44; 13th Gen Intel(R) Core(TM) i3-1305U; 6 logical CPUs; 8020750336 bytes RAM.
- Benchmark Python: 3.12.15 (main, Oct 14 2026, 01:05:27) [Clang 23.1.3 ].
- Timing repetitions/warmups: 30/3.
- Storage: explicit temporary SQLite database path; application default singleton/config is bypassed.
- No remote API or cloud database was contacted; no application credentials were read.

## Measurement results

Times are nanoseconds; RSS is bytes. cProfile/tracemalloc/SQL instrumentation cases are explicitly labeled and are not performance timings.

| Case | n | Wall med | p95 | MAD | IQR | CPU med | p95 | MAD | RSS med | p95 | MAD | Instrumented |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| main-import | 30 | 911,706,342 | 1,034,141,076 | 63,075,518 | 124,458,880 | 629,392,654 | 714,541,770 | 56,560,288 | 42,496,000 | 42,734,387 | 108,544 | False |
| graph-stages | 30 | n/a | n/a | n/a | n/a | n/a | n/a | n/a | 61,368,320 | 61,612,851 | 100,352 | False |
| graph-index | 30 | 1,336,868,582 | 1,422,330,741 | 33,388,807 | 66,883,258 | 725,518,548 | 763,166,291 | 18,656,359 | 56,735,744 | 56,984,781 | 90,112 | False |
| graph-noop | 30 | 48,146,162 | 60,961,075 | 7,305,204 | 12,125,935 | 44,473,657 | 51,601,662 | 4,922,784 | 56,768,512 | 56,940,134 | 69,632 | False |
| graph-update | 30 | 117,843,035 | 135,354,105 | 8,378,657 | 16,716,142 | 107,106,834 | 111,150,638 | 3,862,488 | 57,393,152 | 57,676,595 | 180,224 | False |
| graph-persistence | 30 | 36,630,148 | 49,990,603 | 4,562,287 | 10,132,165 | 26,095,106 | 30,452,670 | 1,579,746 | 57,860,096 | 58,143,949 | 126,976 | False |
| search-index | 30 | 1,981,709,393 | 2,256,929,741 | 150,729,608 | 298,359,388 | 1,493,092,520 | 1,644,427,543 | 54,472,432 | 61,175,808 | 61,417,472 | 77,824 | False |
| search-query | 30 | 72,671,065 | 81,493,920 | 7,122,564 | 13,102,244 | 66,157,394 | 72,536,621 | 4,667,522 | 61,202,432 | 61,447,578 | 83,968 | False |
| graph-phase-profile | 5 | 566,817,337 | 607,726,146 | 48,307,706 | 105,918,461 | 526,521,643 | 567,713,547 | 42,553,672 | 57,208,832 | 57,526,682 | 126,976 | True |
| graph-profile | 5 | 1,701,496,685 | 1,782,678,240 | 26,898,111 | 35,551,068 | 1,386,595,608 | 1,421,641,835 | 29,468,026 | 56,971,264 | 57,362,022 | 159,744 | True |
| graph-persistence-profile | 5 | 70,040,042 | 82,549,183 | 14,479,884 | 25,741,322 | 61,026,936 | 67,368,756 | 6,968,891 | 57,671,680 | 57,982,157 | 126,976 | True |
| search-index-profile | 5 | 5,868,721,710 | 6,170,739,531 | 335,527,953 | 876,014,941 | 5,158,816,718 | 5,402,933,510 | 288,291,660 | 61,669,376 | 61,831,578 | 61,440 | True |
| search-profile | 5 | 511,776,084 | 605,295,402 | 30,585,808 | 48,871,298 | 488,812,513 | 523,162,090 | 31,468,606 | 61,431,808 | 61,540,762 | 69,632 | True |
| profile-graph | 5 | 1,262,438,190 | 1,270,847,319 | 5,998,157 | 7,129,421 | 1,248,358,823 | 1,256,771,373 | 10,227,526 | 57,483,264 | 57,627,443 | 49,152 | True |
| allocations | 5 | 2,402,158,804 | 2,665,946,175 | 110,653,416 | 152,586,100 | 2,312,144,310 | 2,555,555,759 | 91,887,200 | 68,034,560 | 68,064,870 | 32,768 | True |

The main-import process launch plus import wall median is 911,706,342 ns; module import alone is 749,604,845 ns (p95 864,592,730 ns, MAD 69,018,892 ns).

## 1. Where time and memory are spent

### Graph parser phase measurements

The phases below use independent loops. Full parse_python_source includes native parsing; parser replay bypasses that parse using the already-built Tree-sitter tree. These rows are not additive.

| Phase over full source corpus | Wall median | p95 | MAD | IQR | Process CPU median |
|---|---:|---:|---:|---:|---:|
| Filesystem read after preload (warm cache) | 7,955,432 | 11,262,917 | 684,034 | 2,227,512 | 7,422,880 |
| UTF-8 encoding | 1,106,858 | 1,255,202 | 86,128 | 187,123 | 1,012,352 |
| Tree-sitter parse (native engine) | 263,561,124 | 299,527,093 | 13,204,060 | 26,263,162 | 250,146,912 |
| Full parse_python_source path | 506,439,042 | 570,211,815 | 22,252,756 | 41,972,894 | 482,621,905 |
| Replay: Python work plus input encoding | 254,691,771 | 282,290,942 | 15,706,433 | 30,656,781 | 238,854,547 |
| Estimated post-parse Python work (replay minus separate encode sample) | 253,612,591 | 281,174,929 | 15,638,812 | 30,474,494 | 237,925,134 |

Estimated post-parse Python process CPU p95: 266,099,473 ns; CPU MAD: 15,005,317 ns.
The post-parse estimate combines AST traversal, calls/relations extraction, symbol and edge allocation, and string conversion. The isolated graph-phase probes below time existing Python method boundaries; symbol and edge construction remains inline in parse_python_source, so its exclusive Python CPU time is the available proxy rather than an independently measured phase.

### Instrumented CPU attribution

| Workload | Application Python self CPU share, median | Native C self CPU share, median | Profile repetitions |
|---|---:|---:|---:|
| graph-profile | 50.98% | 41.26% | 5 |
| profile-graph | 72.53% | 27.03% | 5 |
| graph-persistence-profile | 11.21% | 69.39% | 5 |
| search-index-profile | 51.75% | 45.84% | 5 |
| search-profile | 45.99% | 44.12% | 5 |

### Python graph extraction method probes (instrumented and inclusive; do not sum nested rows)

| Method boundary | Calls (median) | Wall med | p95 | MAD | CPU med | p95 | MAD |
|---|---:|---:|---:|---:|---:|---:|---:|
| Full Python parser method (includes Tree-sitter parse and subcalls) | 44 | 564,375,103 | 604,974,705 | 47,912,421 | 524,340,081 | 565,350,771 | 42,419,161 |
| Call-tree traversal and call-target extraction (relations input) | 492 | 226,866,437 | 241,540,590 | 15,145,470 | 206,380,703 | 235,917,975 | 32,849,429 |
| Docstring extraction | 583 | 7,519,675 | 9,286,070 | 926,464 | 7,550,808 | 8,643,214 | 1,170,210 |
| Tree-sitter source-text conversion | 7,879 | 74,530,925 | 82,497,086 | 8,177,175 | 68,933,522 | 75,297,965 | 6,429,636 |
Symbol and edge objects are constructed inline in parse_python_source; their exclusive Python CPU time is visible in its cProfile self-time, while the method probes above expose inclusive helper costs. Relation edge construction after call extraction is not an independent method boundary.

Tracemalloc parser-work peak: median 6,669,717 bytes, p95 6,669,717, MAD 0; net traced live-byte delta: median 95,533 bytes, p95 95,533, MAD 0.

### Files, data, SQL and commits

| Case | Files | Bytes | Symbols | Edges | Chunks | Search calls | SQL trace statements | SQL wrapper ms | commit() calls | commit wrapper ms | transaction commits |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| graph-stages | 44 | 719,318 | 994 | 5,545 | n/a | n/a | n/a | 0.000 | n/a | 0.000 | n/a |
| graph-phase-profile | 44 | 719,318 | 994 | 5,545 | n/a | n/a | n/a | 0.000 | n/a | 0.000 | n/a |
| graph-profile | 44 | 719,318 | 994 | 5,545 | n/a | n/a | 7,023 | 154.656 | 132 | 190.880 | 44 |
| graph-persistence-profile | 1 | 119,179 | 90 | 1,110 | n/a | n/a | 1,297 | 66.692 | 2 | 3.469 | 1 |
| search-index-profile | 44 | 719,318 | n/a | n/a | 814 | 0 | 3,544 | 177.596 | 88 | 258.814 | 44 |
| search-profile | 44 | 719,318 | n/a | n/a | 814 | 2 | 454 | 6.790 | 6 | 0.055 | 0 |

Effective graph-worker SQLite PRAGMAs: {"backend": "SQLite", "cache_size": -2000, "foreign_keys": 0, "journal_mode": "wal", "mmap_size": 0, "page_size": 4096, "synchronous": 2, "temp_store": 0}.
Effective search-worker SQLite PRAGMAs: {"backend": "SQLite", "cache_size": -2000, "foreign_keys": 0, "journal_mode": "wal", "mmap_size": 0, "page_size": 4096, "synchronous": 2, "temp_store": 0}.

## 2. What percentage of time is Python?

Application Python is a median 50.98% of instrumented graph-index CPU self time and 51.75% of instrumented search-index CPU self time. These are cProfile attributions, not exact wall-time shares; there is no defensible single percentage for the full interactive application because network/model and UI workloads were not run.

## 3. What can be optimized without changing language?

- Compare graph-noop, graph-update and graph-persistence timings with SQL and commit counts to determine whether repeated metadata checks or per-row persistence round trips are material.
- Compare the separately measured warm-read, encoding, native parse and replay phases; avoid optimizing Tree-sitter if Python extraction or filesystem work dominates.
- Search query instrumentation can reveal Python embedding decode/cosine-ranking cost separately from SQLite FTS work.
- Code evidence: code_graph.py:421 parses bytes through Tree-sitter; code_graph.py:402 traverses call nodes; code_graph.py:868-920 coordinates reads, mtime checks, parse and persistence; search.py:147-170 computes the local embedding; search.py:431-458 persists chunks; search.py:484-562 performs hybrid search.
- These are follow-up experiment candidates only; this audit implements no optimization.

Top application-Python self-time entries from local graph/search indexing profiles:
- search-index-profile — src/cli_agent/search.py:147(_hash_embed): 1.005877 process CPU seconds.
- profile-graph — src/cli_agent/code_graph.py:405(traverse): 0.733560 process CPU seconds.
- search-index-profile — src/cli_agent/search.py:247(visit): 0.705405 process CPU seconds.
- graph-profile — src/cli_agent/code_graph.py:405(traverse): 0.591179 process CPU seconds.
- search-index-profile — src/cli_agent/search.py:122(_expand_tokens): 0.570243 process CPU seconds.
- profile-graph — src/cli_agent/code_graph.py:25(_node_text): 0.081370 process CPU seconds.
- search-profile — src/cli_agent/search.py:45(<genexpr>): 0.065618 process CPU seconds.
- profile-graph — src/cli_agent/code_graph.py:421(parse_python_source): 0.062646 process CPU seconds.

## 4. Which components are real Rust candidates?

Only a substantial, measured CPU-bound Python section with a stable data boundary is a credible Rust candidate. AST traversal/call extraction and the local embedding provider's Python hashing/vector work merit a prototype only if replay and profiles show they are hot. HybridSearchEngine currently defaults to FastLocalEmbeddingProvider (search.py), which the harness exercises explicitly without credentials or network. Tree-sitter and SQLite already execute native code; storage waits, file I/O, network and model latency do not become Rust candidates solely because they are slow.

## 5. Amdahl's law: theoretical ceiling for a measured workload

Using f = 0.5172, the median paired application-Python fraction across the isolated graph-index plus search-index CPU profiles, S = 1 / ((1 - f) + f/k). If all attributed application Python became infinitely fast, the ceiling would be 2.071x; at a 2x Python speedup it would be 1.349x; at 5x it would be 1.706x.
This projection is scoped to the combined isolated local graph-index plus local search-index workloads and their instrumented CPU fractions, not the global interactive application. UI startup, external model calls, and configured network/cloud database latency were not benchmarked.

## 6. Concepts to study

1. Amdahl's law and critical-path analysis: the unoptimized fraction bounds total speedup.
2. cProfile self versus cumulative CPU time, native-extension visibility, and instrumentation overhead.
3. Tree-sitter concrete syntax trees and the Python/native boundary: parsing is distinct from walking nodes and creating Python objects.
4. SQLite transactions, FTS5, round trips, and why wrapper timing is not pure database-engine CPU time.
5. Warm/cold filesystem cache behavior, process high-water RSS, and the narrower meaning of tracemalloc.
6. Cosine similarity and algorithmic scaling: decoding/scanning every embedding can become expensive as the corpus grows.

## 7. Recommended first optimization

Start with a measured, reversible Python-only experiment around src/cli_agent/search.py:147(_hash_embed), the largest application-Python self-time entry in the combined local-index profiles (1.005877 CPU seconds in the representative search-index-profile profile). Keep the public behavior fixed, add a correctness comparison, and rerun the uninstrumented benchmark. Do not migrate it to Rust unless a Python-level optimization fails and the measured Amdahl fraction still justifies native code.

## Correctness, limitations and measurement error

- Correctness summary: {"commit_and_branch_unchanged": true, "corpus_hash_recomputed": true, "isolated_storage": true, "preexisting_status_lines_preserved": true, "production_source_modified": false, "relevant_diff_preserved": true, "report_regeneration_matches_json": true, "source_hash_unchanged": true, "tracked_diff_preserved": true, "worker_result_checks": []}.
- The corpus digest is computed from sorted relative paths, file byte lengths, and per-file SHA-256 digests; JSON carries the complete manifest.
- Every mutating worker uses a fresh SQLite database inside a temporary directory and checks that its root was removed afterward.
- Parser replay is compared with the full parser output; a representative persisted file is checked against reparsed symbols/edges; search results are repeated and hashed; indexed rows are reconciled with table counts.
- File reads are measured after preload with a warm OS page cache. Cold-disk behavior and privileged cache flushing were deliberately excluded.
- Peak RSS is process high-water RSS and includes interpreter/import baseline. tracemalloc tracks traced Python allocations, not total allocation events or native memory.
- cProfile and SQL wrapper counters perturb execution and are diagnostic only. cProfile may not expose time inside native extension internals; Python-vs-native attribution is therefore approximate.
- SQL wrapper time includes Python wrapper and SQLite call time; statement count is not identical to a user-level query count. Commit calls and actual transaction commits are reported separately.
- The small local corpus and temporary SQLite do not predict larger projects, production disk contention, Turso/replica/network behavior, or remote model latency.
- CPU frequency/thermal changes, scheduler contention, warm-cache state and background activity can affect results; repetitions, median, p95, MAD and IQR make this variability visible but do not eliminate it.
- Raw samples, profile frames, dependency versions, hardware details, configuration and per-file hashes are in results.json.
